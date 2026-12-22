"""Path of Assistant — Windows In-Game Overlay Runner (WebView2).

Overlay boundaries:
- Never modifies Path of Exile 2 game files
- Never reads game process memory or injects DLLs
- A manual filter reload click sends one fixed /reloaditemfilter command
- Uses standard Windows Borderless-Windowed always-on-top WebView2, standard
  RegisterHotKey desktop shortcuts, a click-through GDI layer, clipboard text parsing on Ctrl+C, and
  read-only tailing of PoE 2's logs/Client.txt.

Run directly:
    python backend/overlay_app.py
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    import ctypes.wintypes as wt
else:
    wt = None  # type: ignore[assignment]

# Ensure `app.*` imports resolve when executed from repo root or backend/
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.item_parser import is_poe_item_text  # noqa: E402
from overlay_loot import FilterReload, reload_in_game  # noqa: E402
from app.inventory_marks import Advice, CopyGate, Grid, Marks, STYLES, combine  # noqa: E402

LOG_PATH = BACKEND_DIR / "data" / "overlay.log"
POSITIONS_PATH = BACKEND_DIR / "data" / "overlay_positions.json"
SETTINGS_PATH = BACKEND_DIR / "data" / "overlay_settings.json"

logger = logging.getLogger("poe2.overlay")


def _configure_logging() -> None:
    """Set up file + stderr logging. Called from main() only, so importing this module never truncates the log."""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [overlay] %(levelname)s: %(message)s",
        handlers=[
            *([logging.StreamHandler(sys.stderr)] if sys.stderr else []),
            RotatingFileHandler(str(LOG_PATH), encoding="utf-8", maxBytes=1_000_000, backupCount=2),
        ],
    )

IS_WINDOWS = sys.platform == "win32"

_inventory_win32 = None
if IS_WINDOWS:
    try:
        from app import inventory_win32 as _inventory_win32
    except (ImportError, OSError):
        # Older installations may not have pywin32. Auto-Compare only needs ctypes.
        logger.warning("Inventory marks unavailable. Auto-Compare is still supported.")

# Win32 constants
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
LWA_ALPHA = 0x00000002

HWND_TOPMOST = wt.HWND(-1) if wt is not None else -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_FRAMECHANGED = 0x0020

SW_SHOWNOACTIVATE = 4

WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000

VK_OEM_3 = 0xC0  # " key on Turkish Q keyboard (` / ~ key on US keyboard, left of 1)

HOTKEY_TOGGLE_DRAWER = 1  # the drawer toggle — the overlay's only global hotkey

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
HOTKEY_MOD_MASK = MOD_ALT | MOD_CONTROL | MOD_SHIFT

# A hotkey is (virtual-key code, MOD_* flags, label shown in the UI). Default: the " key left of 1.
Hotkey = tuple[int, int, str]
DEFAULT_HOTKEY: Hotkey = (VK_OEM_3, 0, '"')

# Keys that can't be the toggle: mouse buttons, bare modifiers / Windows keys, and Esc (the HUD's "back to mini").
_FORBIDDEN_HOTKEY_VKS = frozenset({0x01, 0x02, 0x04, 0x05, 0x06, 0x10, 0x11, 0x12, 0x14, 0x1B, 0x5B, 0x5C, 0x5D,
                                   0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5})
VK_C = 0x43

CF_UNICODETEXT = 13

OVERLAY_TITLE = "Path of Assistant Overlay"

MODE_GEOMETRY: dict[str, tuple[int, int]] = {
    "mini": (340, 38),
    "compare": (430, 460),
    "drawer": (450, 660),
}

# The hotkey is only held while the game or the overlay itself is in front, so the key types normally elsewhere.
# The game is recognised by its program (PathOfExile.exe, PathOfExileSteam.exe, PathOfExile_x64*.exe, ...), not by
# window title: a browser tab or video called "Path of Exile 2 ..." must not count as the game.
GAME_EXE_PREFIX = "pathofexile"
GAME_WINDOW_TITLE = "path of exile 2"
OWN_PID = os.getpid()

# PoE can write the clipboard more than once for a single Ctrl+C; ignore the same text inside this window.
CLIP_DEBOUNCE_SECONDS = 1.5

MONITOR_DEFAULTTONULL = 0


Anchor = tuple[int, int, str]  # (edge x, top y, "left" | "right")


def _anchor_from_rect(rect: tuple[int, int, int, int], work: tuple[int, int, int, int] | None) -> Anchor:
    """One shared anchor for every mode: the window's top edge plus whichever side edge faces the screen edge.

    On the right half of the monitor the right edge is kept, so a wider drawer grows leftwards under the
    Mini HUD instead of jumping elsewhere; on the left half the left edge is kept.
    """
    left, top, right, _bottom = rect
    if work is not None:
        mid = (work[0] + work[2]) // 2
        if (left + right) // 2 > mid:
            return (right, top, "right")
    return (left, top, "left")


def _origin_from_anchor(anchor: Anchor, size: tuple[int, int]) -> tuple[int, int]:
    x, y, side = anchor
    return (x - size[0], y) if side == "right" else (x, y)


def _resolve_position(
    saved: tuple[int, int] | None,
    size: tuple[int, int],
    work_rect: tuple[int, int, int, int] | None,
    default: tuple[int, int],
) -> tuple[int, int]:
    """Place the window at the user's saved point, kept inside the work area of the monitor it was saved on."""
    if saved is None or work_rect is None:
        return default
    left, top, right, bottom = work_rect
    w, h = size
    x = max(left, min(saved[0], right - w))
    y = max(top, min(saved[1], bottom - h))
    return (x, y)


def _load_anchor(path: Path) -> Anchor | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        x, y, side = raw["anchor"]
        if side not in ("left", "right"):
            return None
        return (int(x), int(y), side)
    except Exception:
        return None


def _save_anchor(path: Path, anchor: Anchor) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"anchor": list(anchor)}), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not save overlay position: %s", exc)


def _validate_hotkey(vk: Any, mods: Any, label: Any) -> Hotkey:
    """Normalise a hotkey chosen in the overlay settings; raises ValueError with a message the UI can show."""
    try:
        vk_i, mods_i = int(vk), int(mods)
    except (TypeError, ValueError):
        raise ValueError("Unrecognised key.") from None
    if not 0x01 <= vk_i <= 0xFE or vk_i in _FORBIDDEN_HOTKEY_VKS:
        raise ValueError("That key can't be used. Pick another one.")
    if mods_i & ~HOTKEY_MOD_MASK:
        raise ValueError("Only Ctrl, Alt and Shift can be combined with the key.")
    if vk_i == VK_C and mods_i == MOD_CONTROL:
        raise ValueError("Ctrl+C is how PoE 2 copies items. Pick another key.")
    text = str(label or "").strip()[:24] or f"Key {vk_i}"
    return (vk_i, mods_i, text)


def _load_hotkey(path: Path) -> Hotkey:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))["hotkey"]
        return _validate_hotkey(raw["vk"], raw.get("mods", 0), raw.get("label"))
    except Exception:
        return DEFAULT_HOTKEY


def _save_hotkey(path: Path, hotkey: Hotkey) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        vk, mods, label = hotkey
        data["hotkey"] = {"vk": vk, "mods": mods, "label": label}
        path.write_text(json.dumps(data), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not save overlay hotkey: %s", exc)


def _hotkey_payload(hotkey: Hotkey) -> dict[str, Any]:
    vk, mods, label = hotkey
    return {"vk": vk, "mods": mods, "label": label}


def _is_game_window(title: str, exe: str) -> bool:
    """True when a window with this title and program is Path of Exile 2 itself."""
    if exe:
        return exe.lower().startswith(GAME_EXE_PREFIX)
    # Program name unavailable (rare): fall back to the game's exact window title, never a substring.
    return title.strip().lower() == GAME_WINDOW_TITLE


def _hotkey_allowed(title: str, exe: str, pid: int, own_pid: int = OWN_PID) -> bool:
    """True when the foreground window is PoE 2 or this overlay (the only places the drawer key may be swallowed)."""
    if pid and pid == own_pid:
        return True
    return _is_game_window(title, exe)


def _clipboard_read_allowed(title: str, exe: str) -> bool:
    """The automatic watcher reads the clipboard text only for a copy made in the game window.

    A copy made in any other program (a browser, a chat, a password manager) is never read; to compare
    an item copied elsewhere the player uses the manual "Compare clipboard item" button or pastes it.
    """
    return _is_game_window(title, exe)


def _is_new_clip(text: str, now: float, last_text: str, last_at: float) -> bool:
    return text != last_text or (now - last_at) >= CLIP_DEBOUNCE_SECONDS

# Properly typed 64-bit Win32 prototypes (critical: untyped ctypes truncates 64-bit HWND & HWND_TOPMOST!)
if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    _user32.FindWindowW.restype = wt.HWND

    _user32.IsWindow.argtypes = [wt.HWND]
    _user32.IsWindow.restype = wt.BOOL

    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL

    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL

    _user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = wt.LONG

    _user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _user32.GetWindowRect.restype = wt.BOOL

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", wt.RECT),
            ("rcWork", wt.RECT),
            ("dwFlags", wt.DWORD),
        ]

    _user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    _user32.MonitorFromPoint.restype = wt.HMONITOR

    _user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wt.BOOL

    _user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, wt.LONG]
    _user32.SetWindowLongW.restype = wt.LONG

    _user32.SetWindowPos.argtypes = [
        wt.HWND,
        wt.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.UINT,
    ]
    _user32.SetWindowPos.restype = wt.BOOL

    _user32.SetLayeredWindowAttributes.argtypes = [
        wt.HWND,
        wt.COLORREF,
        wt.BYTE,
        wt.DWORD,
    ]
    _user32.SetLayeredWindowAttributes.restype = wt.BOOL

    _user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wt.BOOL

    _user32.SetForegroundWindow.argtypes = [wt.HWND]
    _user32.SetForegroundWindow.restype = wt.BOOL

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wt.HWND

    _user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int

    _user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wt.DWORD

    _user32.SendMessageTimeoutW.argtypes = [
        wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]
    _user32.SendMessageTimeoutW.restype = wt.LPARAM

    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = wt.SHORT

    _kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _kernel32.OpenProcess.restype = wt.HANDLE

    _kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wt.BOOL

    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.CloseHandle.restype = wt.BOOL

    _user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
    _user32.SystemParametersInfoW.restype = wt.BOOL

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int

    if hasattr(_user32, "GetDpiForWindow"):
        _user32.GetDpiForWindow.argtypes = [wt.HWND]
        _user32.GetDpiForWindow.restype = wt.UINT

    _user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    _user32.RegisterHotKey.restype = wt.BOOL

    _user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wt.BOOL

    _user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wt.MSG),
        wt.HWND,
        wt.UINT,
        wt.UINT,
        wt.UINT,
    ]
    _user32.PeekMessageW.restype = wt.BOOL

    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wt.DWORD

    _user32.GetClipboardOwner.argtypes = []
    _user32.GetClipboardOwner.restype = wt.HWND

    _user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
    _user32.IsClipboardFormatAvailable.restype = wt.BOOL

    _user32.OpenClipboard.argtypes = [wt.HWND]
    _user32.OpenClipboard.restype = wt.BOOL

    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wt.BOOL

    _user32.GetClipboardData.argtypes = [wt.UINT]
    _user32.GetClipboardData.restype = wt.HANDLE

    _kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p

    _kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wt.BOOL


def _http_get_json(url: str, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any] | None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        logger.debug("POST %s failed: %s", url, exc)
        return None


def _resolve_server_port(explicit_port: int | None = None) -> int:
    """Find a running Path of Assistant server (saved port or 8765..8775), else first free port."""
    import socket

    if explicit_port is not None:
        return explicit_port
    env_port = os.environ.get("PORT", "").strip()
    if env_port.isdigit():
        return int(env_port)

    port_file = BACKEND_DIR / "data" / "server_port.txt"
    candidates: list[int] = []
    try:
        saved = port_file.read_text(encoding="utf-8").strip()
        if saved.isdigit():
            candidates.append(int(saved))
    except OSError:
        pass
    for p in range(8765, 8776):
        if p not in candidates:
            candidates.append(p)

    for p in candidates:
        if _http_get_json(f"http://127.0.0.1:{p}/api/overlay/state", timeout=0.8):
            return p

    for p in range(8765, 8776):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            sock.close()
    return 8765


def _ensure_backend_running(port: int) -> subprocess.Popen[bytes] | None:
    """Start local FastAPI server if not already listening on 127.0.0.1:<port> with overlay support."""
    overlay_state_url = f"http://127.0.0.1:{port}/api/overlay/state"
    if _http_get_json(overlay_state_url, timeout=1.5):
        logger.info("Reusing existing Path of Assistant server on port %d.", port)
        return None

    logger.info("Starting local Path of Assistant server on port %d...", port)
    try:
        port_file = BACKEND_DIR / "data" / "server_port.txt"
        port_file.parent.mkdir(parents=True, exist_ok=True)
        port_file.write_text(str(port), encoding="utf-8")
    except OSError:
        pass
    creation_flags = 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW
    python_exe = sys.executable
    if IS_WINDOWS and python_exe.lower().endswith("pythonw.exe"):
        candidate = Path(python_exe).with_name("python.exe")
        if candidate.is_file():
            python_exe = str(candidate)

    proc = subprocess.Popen(
        [python_exe, str(BACKEND_DIR / "overlay_server.py"), str(port)],
        cwd=str(BACKEND_DIR),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )

    for _ in range(40):
        time.sleep(0.35)
        if _http_get_json(overlay_state_url, timeout=1.0):
            logger.info("Backend server ready on http://127.0.0.1:%d", port)
            return proc
        if proc.poll() is not None:
            raise RuntimeError(f"Backend server exited early with code {proc.returncode}.")

    _stop_owned_backend(proc)
    raise RuntimeError("Timed out waiting for local FastAPI server to start.")


def _stop_owned_backend(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:  # A pre-existing server belongs to another client.
        return
    # EOF reaches the actual interpreter even when a Windows venv launcher is
    # between us and uvicorn. Let FastAPI shut down Codex and PoB2 normally.
    if proc.stdin:
        proc.stdin.close()
    try:
        proc.wait(timeout=12)
    except subprocess.TimeoutExpired:
        logger.warning("The overlay backend is still shutting down.")


def _get_screen_work_area() -> tuple[int, int, int, int]:
    """Return primary monitor work area (left, top, right, bottom) on Windows."""
    if not IS_WINDOWS:
        return (0, 0, 1920, 1080)
    rect = wt.RECT()
    SPI_GETWORKAREA = 0x0030
    if _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return (rect.left, rect.top, rect.right, rect.bottom)
    w = _user32.GetSystemMetrics(0)
    h = _user32.GetSystemMetrics(1)
    return (0, 0, w or 1920, h or 1080)


def _monitor_work_area_at(x: int, y: int) -> tuple[int, int, int, int] | None:
    """Work area of the monitor containing (x, y), or None if that point is on no monitor (e.g. unplugged)."""
    if not IS_WINDOWS:
        return None
    hmon = _user32.MonitorFromPoint(wt.POINT(x, y), MONITOR_DEFAULTTONULL)
    if not hmon:
        return None
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return None
    r = info.rcWork
    return (r.left, r.top, r.right, r.bottom)


def _find_window_hwnd(title: str) -> int:
    if not IS_WINDOWS:
        return 0
    return int(_user32.FindWindowW(None, title) or 0)


def _window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _window_info(hwnd: int) -> tuple[str, str, int]:
    """(title, program file name, pid) for one HWND; empty values when unknown."""
    if not hwnd:
        return ("", "", 0)
    title = _window_title(hwnd)
    pid = wt.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    if pid.value:
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wt.DWORD(len(buf))
                if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    exe = Path(buf.value).name
            finally:
                _kernel32.CloseHandle(handle)
    return (title, exe, int(pid.value))


def _foreground_window_info() -> tuple[str, str, int]:
    if not IS_WINDOWS:
        return ("", "", 0)
    return _window_info(_user32.GetForegroundWindow())


def _foreground_is_game_or_overlay() -> bool:
    return _hotkey_allowed(*_foreground_window_info())


def _game_clipboard_matches(hwnd: int, seq: int) -> bool:
    title, exe, pid = _window_info(hwnd)
    if not _clipboard_read_allowed(title, exe) or _get_clipboard_seq() != seq:
        return False
    owner = _user32.GetClipboardOwner()
    if owner and owner != hwnd and (not pid or _window_info(owner)[2] != pid):
        return False
    return _user32.GetForegroundWindow() == hwnd


def _read_clipboard_text(*, game_hwnd: int | None = None, expected_seq: int = 0) -> str:
    """Safely read Unicode text from the Windows clipboard without extra dependencies."""
    if not IS_WINDOWS:
        return ""
    if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return ""

    for _ in range(3):
        if _user32.OpenClipboard(None):
            try:
                # The foreground window may have changed while waiting for OpenClipboard.
                # Validate the original HWND again with the clipboard locked, before reading.
                if game_hwnd is not None and not _game_clipboard_matches(game_hwnd, expected_seq):
                    return ""
                handle = _user32.GetClipboardData(CF_UNICODETEXT)
                if not handle:
                    return ""
                ptr = _kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    _kernel32.GlobalUnlock(handle)
            finally:
                _user32.CloseClipboard()
        time.sleep(0.02)
    return ""


def _get_clipboard_seq() -> int:
    if not IS_WINDOWS:
        return 0
    return int(_user32.GetClipboardSequenceNumber())


def _copy_pressed() -> bool:
    return all(_user32.GetAsyncKeyState(key) & 0x8000 for key in (0x11, VK_C))


def _poll_game_copy(hwnd: int, gate: CopyGate, now: float, cursor) -> tuple[str, tuple[int, int]] | None:
    seq = _get_clipboard_seq()
    pressed = _copy_pressed()
    if pressed and not gate.held:
        logger.info("Inventory Ctrl+C detected")
    point = gate.poll(seq, pressed, now, cursor,
                      ready=lambda: _user32.IsClipboardFormatAvailable(CF_UNICODETEXT))
    if point is None or _user32.GetForegroundWindow() != hwnd:
        return None
    text = _read_clipboard_text(game_hwnd=hwnd, expected_seq=seq).strip()
    if _user32.GetForegroundWindow() != hwnd or _get_clipboard_seq() != seq:
        return None
    if not is_poe_item_text(text):
        logger.info("Inventory copy ignored: no item header")
        return None
    return text, point


class OverlayController:
    """Coordinates the native WebView2 window, Win32 styles, global hotkeys, and clipboard watcher."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self.window: Any = None
        self._hwnd: int = 0
        self._mode: str = "mini"
        self._visible: bool = True
        self._hidden_by_focus: bool = False
        self._click_through: bool = False
        self._opacity: float = 0.94
        self._auto_compare_clipboard: bool = True
        self._auto_hide_outside_poe2: bool = False
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._mark_commands: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._marks_enabled = False  # Opt in for this overlay process only.
        self._inventory_epoch = 0
        self._last_clip_text = ""
        self._last_clip_at = 0.0
        # Items waiting for the compare request, sent by their own thread so a slow backend never
        # stalls the clipboard / focus / topmost poll loop.
        self._session_id: str | None = None
        self._clip_compare_queue = queue.Queue()
        self._price_queue = queue.Queue()
        self._mark_results = queue.SimpleQueue()
        # Geometry changes come from the JS bridge, hotkey and clipboard threads: serialise them.
        self._geom_lock = threading.RLock()
        # One remembered anchor shared by mini, compare and drawer, persisted so a restart reopens in the same spot.
        self._anchor: Anchor | None = _load_anchor(POSITIONS_PATH)
        # Where we last put the window; if it is somewhere else now, the user dragged it.
        self._last_applied: tuple[int, int] | None = None
        # The drawer toggle; the hotkey thread re-registers whenever this changes.
        self._hotkey: Hotkey = _load_hotkey(SETTINGS_PATH)
        # While the settings panel is listening for a new key, release the old one so it can be picked again.
        self._hotkey_paused = False

    def attach_window(self, window: Any) -> None:
        self.window = window

    def _ensure_hwnd(self) -> int:
        if not IS_WINDOWS:
            return 0
        if self._hwnd and _user32.IsWindow(self._hwnd):
            return self._hwnd
        self._hwnd = _find_window_hwnd(OVERLAY_TITLE)
        return self._hwnd

    def _apply_win32_styles(self, *, ensure_visible: bool = False) -> None:
        if not IS_WINDOWS:
            return
        hwnd = self._ensure_hwnd()
        if not hwnd:
            return
        ex_style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ex_style |= WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
        if self._click_through and self._mode == "mini":
            ex_style |= WS_EX_TRANSPARENT
        else:
            ex_style &= ~WS_EX_TRANSPARENT
        _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)
        alpha = max(90, min(255, int(round(self._opacity * 255))))
        _user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)

        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED
        if ensure_visible:
            flags |= SWP_SHOWWINDOW
        ok = _user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
        if not ok:
            logger.warning("SetWindowPos(HWND_TOPMOST) returned False (err=%s)", ctypes.get_last_error())

    def _get_dpi_scale(self) -> float:
        if not IS_WINDOWS:
            return 1.0
        hwnd = self._ensure_hwnd()
        if hwnd and hasattr(_user32, "GetDpiForWindow"):
            try:
                dpi = int(_user32.GetDpiForWindow(hwnd))
                if 72 <= dpi <= 384:
                    return dpi / 96.0
            except Exception:
                pass
        return 1.0

    def _anchor_geometry(self, mode: str, *, physical: bool = False) -> tuple[int, int, int, int]:
        left, top, right, bottom = _get_screen_work_area()
        base_w, base_h = MODE_GEOMETRY.get(mode, MODE_GEOMETRY["mini"])
        scale = self._get_dpi_scale() if physical else 1.0
        w = int(round(base_w * scale))
        h = int(round(base_h * scale))
        margin = int(round(12 * scale))
        avail_w = max(320, right - left)
        avail_h = max(200, bottom - top)
        w = min(w, avail_w - margin * 2)
        h = min(h, avail_h - margin * 2)
        if mode == "mini":
            # Default Mini HUD spot is top-center so it never covers PoE 2's top-right minimap
            x = left + (avail_w - w) // 2
            y = top + int(round(8 * scale))
        else:
            x = right - w - margin
            y = top + margin
        return (x, y, w, h)

    def _dispatch_ui_command(self, command: str, payload: dict[str, Any] | None = None) -> None:
        """Push overlay mode/tab commands directly to WebView2 JS (0ms) + SSE fallback."""
        data = payload or {}
        if self.window is not None:
            try:
                js = (
                    "window.__poaOverlayCommand && "
                    f"window.__poaOverlayCommand({json.dumps(command)}, {json.dumps(data)})"
                )
                self.window.evaluate_js(js)
            except Exception as exc:
                logger.debug("evaluate_js command(%s) failed: %s", command, exc)
        _http_post_json(
            f"{self.base_url}/api/overlay/command",
            {"command": command, "payload": data},
        )

    def _get_current_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if not IS_WINDOWS or not hwnd:
            return None
        r = wt.RECT()
        if _user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return (r.left, r.top, r.right, r.bottom)
        return None

    def _remember_user_position(self) -> None:
        """If the user dragged the window since we last placed it, make that spot the anchor for every mode."""
        with self._geom_lock:
            if self._last_applied is None or not self._visible or self._hidden_by_focus:
                return
            hwnd = self._ensure_hwnd()
            # A minimized window sits at (-32000, -32000): that is not a spot the user chose
            if not hwnd or _user32.IsIconic(hwnd) or not _user32.IsWindowVisible(hwnd):
                return
            cur = self._get_current_rect(hwnd)
            if cur is None or _monitor_work_area_at((cur[0] + cur[2]) // 2, cur[1] + 8) is None:
                return
            if abs(cur[0] - self._last_applied[0]) <= 2 and abs(cur[1] - self._last_applied[1]) <= 2:
                return
            work = _monitor_work_area_at((cur[0] + cur[2]) // 2, cur[1] + 8)
            self._anchor = _anchor_from_rect(cur, work)
            self._last_applied = (cur[0], cur[1])
            _save_anchor(POSITIONS_PATH, self._anchor)
            logger.info("Remembered overlay anchor %s (dragged in %s mode)", self._anchor, self._mode)

    def _apply_win32_geometry(self, mode: str, *, activate: bool = False) -> None:
        if not IS_WINDOWS:
            return
        hwnd = self._ensure_hwnd()
        if not hwnd:
            return
        with self._geom_lock:
            dx, dy, w, h = self._anchor_geometry(mode, physical=True)
            saved = _origin_from_anchor(self._anchor, (w, h)) if self._anchor else None
            work = _monitor_work_area_at(saved[0] + w // 2, saved[1] + 8) if saved else None
            x, y = _resolve_position(saved, (w, h), work, (dx, dy))
            flags = SWP_SHOWWINDOW | SWP_FRAMECHANGED
            if not activate:
                flags |= SWP_NOACTIVATE
            ok = _user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, flags)
            if not ok:
                logger.warning("SetWindowPos geometry failed (err=%s)", ctypes.get_last_error())
            self._last_applied = (x, y)
        if activate:
            _user32.SetForegroundWindow(hwnd)

    def set_mode(self, mode: str, *, activate: bool = False) -> dict[str, Any]:
        if mode not in MODE_GEOMETRY:
            mode = "mini"
        # Save where the user left the current mode before it is resized/moved for the next one
        self._remember_user_position()
        unlocked = False
        with self._lock:
            self._mode = mode
            # Automatically unlock click-through whenever expanding into compare or drawer
            if mode != "mini" and self._click_through:
                self._click_through = False
                unlocked = True
        if unlocked:
            # Otherwise the HUD keeps showing the lock badge after the drawer key unlocked the window
            self._publish_click_through(False)
        if self.window is not None:
            try:
                if not self._visible or self._hidden_by_focus:
                    self._visible = True
                    self._hidden_by_focus = False
                    self.window.show()
                if IS_WINDOWS and self._ensure_hwnd():
                    self._apply_win32_styles(ensure_visible=True)
                    self._apply_win32_geometry(mode, activate=activate)
                else:
                    x, y, w, h = self._anchor_geometry(mode, physical=False)
                    self.window.resize(w, h)
                    self.window.move(x, y)
            except Exception as exc:
                logger.warning("set_mode(%s) failed: %s", mode, exc)
        return {"mode": self._mode, "click_through": self._click_through}

    def set_opacity(self, opacity: float) -> dict[str, Any]:
        with self._lock:
            self._opacity = max(0.35, min(1.0, float(opacity)))
        # Only update layered alpha directly — never trigger SWP_FRAMECHANGED (prevents vertical jitter!)
        if IS_WINDOWS:
            hwnd = self._ensure_hwnd()
            if hwnd:
                alpha = max(90, min(255, int(round(self._opacity * 255))))
                _user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)
        return {"opacity": self._opacity}

    def set_click_through(self, enabled: bool) -> dict[str, Any]:
        self._remember_user_position()
        with self._lock:
            self._click_through = bool(enabled)
            if self._click_through and self._mode != "mini":
                self._mode = "mini"
        if self._click_through and self.window is not None:
            try:
                if IS_WINDOWS and self._ensure_hwnd():
                    self._apply_win32_geometry("mini", activate=False)
                else:
                    x, y, w, h = self._anchor_geometry("mini", physical=False)
                    self.window.resize(w, h)
                    self.window.move(x, y)
            except Exception:
                pass
        self._apply_win32_styles(ensure_visible=True)
        return {"click_through": self._click_through, "mode": self._mode}

    def set_auto_compare(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            if self._auto_compare_clipboard and not enabled:
                self._cancel_inventory()
            self._auto_compare_clipboard = bool(enabled)
        return {"auto_compare_clipboard": self._auto_compare_clipboard}

    def set_inventory_marks(self, enabled: bool) -> bool:
        with self._lock:
            enabled = enabled and _inventory_win32 is not None
            if self._marks_enabled and not enabled:
                self._cancel_inventory()
            self._marks_enabled = enabled
            return enabled

    def _cancel_inventory(self) -> None:
        """Invalidate in-flight replies, discard queued copies and clear the worker's marks."""
        self._inventory_epoch += 1
        self._last_clip_text = ""
        for pending in (self._clip_compare_queue, self._price_queue):
            try:
                while True:
                    pending.get_nowait()
            except queue.Empty:
                pass
        self._mark_commands.put("clear")

    def set_auto_hide(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._auto_hide_outside_poe2 = bool(enabled)
            if not self._auto_hide_outside_poe2 and self._hidden_by_focus:
                self._hidden_by_focus = False
                if self.window is not None and self._visible:
                    self.window.show()
                    self._apply_win32_styles(ensure_visible=True)
        return {"auto_hide_outside_poe2": self._auto_hide_outside_poe2}

    def compare_clipboard_now(self, source: str = "hotkey") -> dict[str, Any]:
        text = _read_clipboard_text().strip()
        if not text or not is_poe_item_text(text):
            return {"ok": False, "reason": "Clipboard does not contain a PoE 2 Ctrl+C item."}
        resp = _http_post_json(
            f"{self.base_url}/api/overlay/compare-item",
            {"raw_text": text, "source": source, "session_id": self._session_id},
            timeout=5.0,
        )
        if not resp:
            return {"ok": False, "reason": "Backend comparison request failed."}
        if self._mode == "mini":
            self.set_mode("compare", activate=False)
        return {"ok": True, "result": resp}

    def toggle_visible(self) -> dict[str, Any]:
        self._remember_user_position()
        with self._lock:
            self._visible = not self._visible
            self._hidden_by_focus = False
        if self.window is not None:
            try:
                if self._visible:
                    self.window.show()
                    self._apply_win32_styles(ensure_visible=True)
                else:
                    self.window.hide()
            except Exception as exc:
                logger.warning("toggle_visible failed: %s", exc)
        return {"visible": self._visible}

    def open_full_workspace(self) -> dict[str, Any]:
        webbrowser.open(self.base_url)
        return {"ok": True}

    def open_support_url(self) -> dict[str, Any]:
        webbrowser.open("https://buymeacoffee.com/ariftahab")
        return {"ok": True}

    def close_overlay(self) -> dict[str, Any]:
        logger.info("Overlay exit requested from UI or quit command")
        self._remember_user_position()
        self._stop_event.set()
        if self.window is not None:
            def _destroy_later() -> None:
                try:
                    self.window.destroy()
                except Exception:
                    pass
            threading.Timer(0.05, _destroy_later).start()
        return {"ok": True}

    def get_hotkey(self) -> dict[str, Any]:
        return {"ok": True, "hotkey": _hotkey_payload(self._hotkey)}

    def set_hotkey(self, vk: Any, mods: Any, label: Any) -> dict[str, Any]:
        try:
            hotkey = _validate_hotkey(vk, mods, label)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc), "hotkey": _hotkey_payload(self._hotkey)}
        self._hotkey = hotkey
        self._hotkey_paused = False
        _save_hotkey(SETTINGS_PATH, hotkey)
        logger.info("Drawer hotkey set to %s (vk=0x%02X mods=%d)", hotkey[2], hotkey[0], hotkey[1])
        return {"ok": True, "hotkey": _hotkey_payload(hotkey)}

    def reset_hotkey(self) -> dict[str, Any]:
        return self.set_hotkey(*DEFAULT_HOTKEY)

    def pause_hotkey(self, paused: bool) -> dict[str, Any]:
        self._hotkey_paused = bool(paused)
        return {"ok": True}

    def _sync_preferences_from_server(self) -> None:
        """Adopt the saved HUD preferences so the native window matches what the settings panel shows.

        Click-through always starts unlocked: a fresh overlay must be clickable, so the server is told too.
        """
        state = _http_get_json(f"{self.base_url}/api/overlay/state", timeout=3.0) or {}
        prefs = state.get("preferences") or {}
        if not prefs:
            return
        if "auto_compare_clipboard" in prefs:
            self.set_auto_compare(bool(prefs["auto_compare_clipboard"]))
        if "auto_hide_outside_poe2" in prefs:
            self.set_auto_hide(bool(prefs["auto_hide_outside_poe2"]))
        if isinstance(prefs.get("opacity"), (int, float)):
            self.set_opacity(float(prefs["opacity"]))
        if prefs.get("click_through"):
            self._publish_click_through(False)
        logger.info("Applied saved overlay preferences: %s", {k: prefs.get(k) for k in sorted(prefs)})

    def _publish_click_through(self, enabled: bool) -> None:
        """Tell the server (and through it the HUD) about a click-through change made on the native side."""
        threading.Thread(
            target=_http_post_json,
            args=(f"{self.base_url}/api/overlay/config", {"click_through": bool(enabled)}),
            daemon=True,
        ).start()

    def start_background_services(self) -> None:
        threading.Thread(target=self._init_styles_delayed, daemon=True).start()
        if IS_WINDOWS:
            threading.Thread(target=self._hotkey_loop, daemon=True).start()
            threading.Thread(target=self._focus_loop, daemon=True).start()
            threading.Thread(target=self._inventory_loop, daemon=True).start()
            threading.Thread(target=self._clipboard_compare_loop, daemon=True).start()
            threading.Thread(target=self._price_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()

    def _init_styles_delayed(self) -> None:
        for _ in range(30):
            if self._stop_event.is_set():
                return
            hwnd = self._ensure_hwnd()
            if hwnd:
                self._apply_win32_styles(ensure_visible=True)
                self._apply_win32_geometry(self._mode, activate=False)
                logger.info("Overlay HWND ready: %s (mode=%s, dpi_scale=%.2f)", hwnd, self._mode, self._get_dpi_scale())
                self._sync_preferences_from_server()
                return
            time.sleep(0.15)

    def _hotkey_loop(self) -> None:
        """Own the single drawer-toggle hotkey (default `"`, rebindable in the overlay settings).

        RegisterHotKey swallows the key system-wide, so it is held only while PoE 2 or the overlay is in front;
        in every other app (Discord, a browser, an editor) the key types normally. A new binding from the
        settings panel is picked up here within ~0.2 s.
        """
        registered: Hotkey | None = None
        warned: Hotkey | None = None

        def _release() -> None:
            nonlocal registered
            if registered is not None:
                _user32.UnregisterHotKey(None, HOTKEY_TOGGLE_DRAWER)
                registered = None

        def _sync_registration() -> None:
            nonlocal registered, warned
            hotkey = self._hotkey
            want = not self._hotkey_paused and _foreground_is_game_or_overlay()
            if registered is not None and (not want or registered != hotkey):
                _release()
            if want and registered is None:
                vk, mods, label = hotkey
                if _user32.RegisterHotKey(None, HOTKEY_TOGGLE_DRAWER, mods | MOD_NOREPEAT, vk):
                    registered = hotkey
                    warned = None
                    logger.info("Registered drawer hotkey %s while PoE 2 / overlay is focused", label)
                elif warned != hotkey:
                    warned = hotkey
                    logger.warning("Could not register drawer hotkey %s (already in use by another app).", label)

        msg = wt.MSG()
        PM_REMOVE = 0x0001
        tick = 0
        try:
            while not self._stop_event.is_set():
                if tick % 4 == 0:
                    _sync_registration()
                tick += 1
                if _user32.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
                    hk_id = int(msg.wParam)
                    logger.info("Hotkey pressed: id=%d (current mode=%s)", hk_id, self._mode)
                    if hk_id == HOTKEY_TOGGLE_DRAWER:
                        next_mode = "mini" if self._mode == "drawer" else "drawer"
                        self.set_mode(next_mode, activate=(next_mode == "drawer"))
                        self._dispatch_ui_command("toggle_drawer", {"mode": next_mode})
                else:
                    time.sleep(0.05)
        finally:
            _release()

    def _clipboard_compare_loop(self) -> None:
        """Only publish the latest card, but compute every copied backpack cell."""
        while not self._stop_event.is_set():
            try:
                text, session_id, *job = self._clip_compare_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            epoch = self._inventory_epoch
            background = not self._clip_compare_queue.empty()
            if not self._auto_compare_clipboard or session_id != self._session_id or (background and not job):
                continue
            if job:
                marks, cell, pending = job
                if not self._marks_enabled or marks.cells.get(cell) is not pending:
                    continue
            try:
                resp = _http_post_json(
                    f"{self.base_url}/api/overlay/compare-item",
                    {"raw_text": text, "source": "clipboard", "session_id": session_id,
                     "inventory": bool(job), "background": background},
                    timeout=15.0,
                )
                if session_id != self._session_id or epoch != self._inventory_epoch:
                    continue
                if job:
                    info = (resp or {}).get("advice") or {}
                    advice = (Advice(info["code"], info["reason"], decisive=info.get("decisive") is True)
                              if info.get("code") in STYLES else Advice("?", "Sin cálculo"))
                    if info.get("market") and resp.get("session_id"):
                        interim = Advice("…", advice.reason, "Buscando precio")
                        self._mark_results.put((cell, pending, interim))
                        self._price_queue.put((text, resp["session_id"], session_id, marks, cell, pending, interim, advice))
                    else:
                        if info.get("needs_price"):
                            advice = combine(advice, {"label": "sin precio"})
                        self._mark_results.put((cell, pending, advice))
                if resp and not background and self._mode == "mini":
                    self.set_mode("compare", activate=False)
            except Exception as exc:
                if job and epoch == self._inventory_epoch:
                    self._mark_results.put((cell, pending, Advice("?", "Sin respuesta de PoB")))
                logger.debug("Clipboard compare failed: %s", exc)

    def _price_loop(self):
        while not self._stop_event.is_set():
            try:
                text, sid, session, marks, cell, pending, interim, advice = self._price_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            epoch = self._inventory_epoch
            current = marks.cells.get(cell)
            if (session != self._session_id or not self._marks_enabled or not self._auto_compare_clipboard
                    or (current is not pending and current is not interim)):
                continue
            try:
                price = _http_post_json(f"{self.base_url}/api/overlay/inventory-price",
                                        {"raw_text": text, "session_id": sid, "source": "clipboard"}, timeout=20) or {}
            except Exception:
                price = {}
            if epoch == self._inventory_epoch:
                self._mark_results.put((cell, interim, combine(advice, price)))

    def _copied_item(self, text: str, grid: Grid | None, point: tuple[int, int], marks: Marks) -> bool:
        if not self._auto_compare_clipboard or not is_poe_item_text(text):
            return False
        cell = grid.cell(*point) if grid else None
        if cell is not None and self._marks_enabled:
            pending = Advice("…", "Comparando con PoB…")
            marks.put(cell, pending)
            self._clip_compare_queue.put((text, self._session_id, marks, cell, pending))
            return True
        now = time.monotonic()
        if _is_new_clip(text, now, self._last_clip_text, self._last_clip_at):
            self._last_clip_text, self._last_clip_at = text, now
            self._clip_compare_queue.put((text, self._session_id))
        return False

    def _inventory_loop(self) -> None:
        """One thread owns the click-through window, cursor coordinates and marks."""
        win = _inventory_win32

        def read_pixels(reader, *args):
            # A switch-off waits for a capture already in progress. No later capture
            # can start, even if the switch changed midway through this iteration.
            with self._lock:
                if (self._marks_enabled and self._auto_compare_clipboard and self._visible
                        and _user32.GetForegroundWindow() == hwnd):
                    return reader(*args)
            return None

        marks = Marks()
        pages = {n: Marks(tab=n) for n in range(1, 5)}
        all_marks = (marks, *pages.values())
        stash_layer = None
        tab = None
        next_tab_check = next_stash_cleanup = 0.0
        layer = None
        active = None
        game = False
        previous = set()
        gate = CopyGate(_get_clipboard_seq())
        session = self._session_id
        last_game = None
        next_panel_check = 0.0
        try:
            while not self._stop_event.is_set():
                try:
                    hwnd = _user32.GetForegroundWindow()
                    epoch = self._inventory_epoch
                    state = (hwnd, self._auto_compare_clipboard, epoch, self._session_id)
                    if active != state:
                        for page in all_marks:
                            page.empty_once.clear()
                        tab = None
                        next_tab_check = 0.0
                        active = state
                        title, exe, _ = _window_info(hwnd)
                        game = bool(hwnd and _clipboard_read_allowed(title, exe))
                        gate = CopyGate(_get_clipboard_seq())
                        gate.held = game and self._auto_compare_clipboard and _copy_pressed()
                        previous.clear()
                    dirty = False
                    if session != self._session_id or (game and last_game != hwnd):
                        for page in all_marks:
                            page.command("clear")
                        session = self._session_id
                        if game:
                            last_game = hwnd
                        dirty = True
                    while not self._mark_commands.empty():
                        action = self._mark_commands.get_nowait()
                        for page in all_marks:
                            if action == "clear" or page is marks or page.tab == tab:
                                page.command(action)
                        dirty = True
                    while not self._mark_results.empty():
                        cell, expected, advice = self._mark_results.get_nowait()
                        # The unique pending object, not the current tab, owns a late result.
                        owner = next((p for p in all_marks if p.resolve(cell, expected, advice)), None)
                        if owner:
                            dirty = True
                            logger.info("%s mark %s%d [%s] %s | %s",
                                        f"Stash {owner.tab}" if owner.tab else "Inventory", chr(65 + cell[0]), 1 + cell[1],
                                        advice.code, advice.reason, advice.market_label)
                    grid = None
                    stash_area = None
                    enabled = False
                    if game and self._auto_compare_clipboard:
                        now = time.monotonic()
                        enabled = self._marks_enabled and self._visible and win is not None
                        if enabled and layer is None:
                            try:
                                win.physical_coordinates()
                                layer = win.InventoryWindow(marks)
                                logger.info("Inventory marks ready (backpack, stash 1-4, craft, empty slot cleanup)")
                            except Exception:
                                logger.exception("Could not open inventory layer; keeping comparisons enabled")
                                self.set_inventory_marks(False)
                                enabled = False
                        copied = None
                        with self._lock:
                            if self._auto_compare_clipboard and epoch == self._inventory_epoch:
                                cursor = win.api.GetCursorPos if enabled else lambda: (0, 0)
                                copied = _poll_game_copy(hwnd, gate, now, cursor)
                        if copied and not enabled:
                            self._copied_item(copied[0], None, copied[1], marks)
                    if enabled and _user32.GetForegroundWindow() == hwnd:
                        grid = win.client_grid(hwnd)
                        left = win.stash_grid(grid)
                        held = win.commands()
                        changed = held - previous
                        if left and (changed or now >= next_tab_check) and any(p.cells for p in pages.values()):
                            current = read_pixels(win.stash_tab, left)
                            if current != tab:
                                if tab:
                                    pages[tab].empty_once.clear()
                                tab = current
                                dirty = True
                            next_tab_check = now + 0.14
                        for action in changed:
                            cursor = win.api.GetCursorPos()
                            if tab and left and left.cell(*cursor) is not None and action in ("toggle", "remove", "clear"):
                                pages[tab].command(action, left.cell(*cursor))
                            else:
                                marks.command(action, grid.cell(*cursor))
                            dirty = True
                        previous = held
                        if copied:
                            text, point = copied
                            if left and left.cell(*point) is not None:
                                tab = read_pixels(win.stash_tab, left)
                                dirty = True
                                logger.info("Left panel copy (stash tab=%s)", tab)
                            if tab and left and left.cell(*point) is not None:
                                dirty |= self._copied_item(text, left, point, pages[tab])
                            else:
                                dirty |= self._copied_item(text, grid, point, marks)
                        if marks.cells and now >= next_panel_check:
                            next_panel_check = now + 0.22
                            visible = read_pixels(win.backpack_visible, grid)
                            if marks.observe_panel(visible):
                                dirty = True
                                logger.info("Backpack panel: marks %s", "shown" if marks.shown else "hidden")
                            empty = set()
                            if (visible and marks.shown and not win.down(0x01)
                                    and _user32.GetForegroundWindow() == hwnd):
                                empty = read_pixels(win.empty_slots, grid, marks.cells) or set()
                                if _user32.GetForegroundWindow() != hwnd or win.down(0x01):
                                    empty.clear()
                            for col, row in marks.observe_empty(empty):
                                dirty = True
                                logger.info("Empty backpack slot %s%d: mark removed", chr(65 + col), row + 1)
                        if marks.shown:
                            hover = grid.cell(*win.api.GetCursorPos())
                            hover = hover if hover in marks.cells else None
                            dirty |= hover != marks.hover
                            marks.hover = hover
                        if not self._visible or not self._marks_enabled or _user32.GetForegroundWindow() != hwnd:
                            marks.empty_once.clear()
                            if tab:
                                pages[tab].empty_once.clear()
                            tab = None
                            grid = None
                        if grid and tab and left and pages[tab].cells and pages[tab].shown:
                            page = pages[tab]
                            if stash_layer is None:
                                stash_layer = win.InventoryWindow(page)
                            stash_layer.marks = page
                            stash_area = left
                            if now >= next_stash_cleanup:
                                next_stash_cleanup = now + 0.24
                                empty = set() if win.down(0x01) else read_pixels(win.empty_slots, left, page.cells) or set()
                                if empty and (win.down(0x01) or _user32.GetForegroundWindow() != hwnd
                                              or read_pixels(win.stash_tab, left) != tab):
                                    empty.clear()
                                    stash_area = None
                                for col, row in page.observe_empty(empty):
                                    dirty = True
                                    logger.info("Empty stash %s slot %s%d: mark removed", tab, chr(65+col), row+1)
                            hover = left.cell(*win.api.GetCursorPos())
                            hover = hover if hover in page.cells else None
                            dirty |= hover != page.hover
                            page.hover = hover
                    if layer:
                        layer.update(grid, dirty)
                    if stash_layer:
                        stash_layer.update(stash_area, dirty)
                    self._stop_event.wait(0.012 if game else 0.06)
                except Exception:
                    logger.exception("Inventory watcher error")
                    active = None
                    self._stop_event.wait(0.5)
        finally:
            if stash_layer:
                stash_layer.close()
            if layer:
                layer.close()

    def _focus_loop(self) -> None:
        """Keep the HUD on top of a borderless game and handle optional auto-hide."""
        tick = 0
        while not self._stop_event.is_set():
            try:
                tick += 1
                # Optional auto-hide when Path of Exile 2 is not focused
                if self._auto_hide_outside_poe2 and self._visible and self.window is not None:
                    is_poe_or_self = _foreground_is_game_or_overlay()
                    if is_poe_or_self and self._hidden_by_focus:
                        self._hidden_by_focus = False
                        self.window.show()
                        self._apply_win32_styles(ensure_visible=True)
                    elif not is_poe_or_self and not self._hidden_by_focus:
                        self._hidden_by_focus = True
                        self.window.hide()

                # Periodically re-assert HWND_TOPMOST so borderless PoE 2 focus doesn't cover HUD
                if tick % 8 == 0 and self._visible and not self._hidden_by_focus:
                    # Also catch drags that end without a mode change, so a restart reopens in the same spot
                    self._remember_user_position()
                    hwnd = self._ensure_hwnd()
                    if hwnd:
                        _user32.SetWindowPos(
                            hwnd,
                            HWND_TOPMOST,
                            0,
                            0,
                            0,
                            0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                        )
            except Exception as exc:
                logger.debug("Background poll error: %s", exc)

            time.sleep(0.25)


class OverlayBridge:
    """JS-accessible API injected into the WebView2 page via `window.pywebview.api`."""

    def __init__(self, controller: OverlayController) -> None:
        self._c = controller
        self._filter_reload = FilterReload()

    def reload_loot_filter(self) -> dict[str, Any]:
        if not IS_WINDOWS or self._c._stop_event.is_set():
            return {"ok": False, "message": "Usa el overlay nativo de Windows."}
        return self._filter_reload.invoke(
            lambda: reload_in_game(_user32, self._c._ensure_hwnd(), _window_info)
        )

    def set_session_id(self, id: str) -> None:
        self._c._session_id = id or None

    def inventory_marks(self, action: str) -> bool:
        if action in ("enable", "disable"):
            return self._c.set_inventory_marks(action == "enable")
        elif action in ("clear", "toggle"):
            self._c._mark_commands.put(action)
        return self._c._marks_enabled

    def set_mode(self, mode: str) -> dict[str, Any]:
        return self._c.set_mode(mode, activate=(mode == "drawer"))

    def set_opacity(self, opacity: float) -> dict[str, Any]:
        return self._c.set_opacity(opacity)

    def set_click_through(self, enabled: bool) -> dict[str, Any]:
        return self._c.set_click_through(enabled)

    def set_auto_compare(self, enabled: bool) -> dict[str, Any]:
        return self._c.set_auto_compare(enabled)

    def set_auto_hide(self, enabled: bool) -> dict[str, Any]:
        return self._c.set_auto_hide(enabled)

    def compare_clipboard_now(self) -> dict[str, Any]:
        return self._c.compare_clipboard_now(source="hotkey")

    def open_full_workspace(self) -> dict[str, Any]:
        return self._c.open_full_workspace()

    def open_support_url(self) -> dict[str, Any]:
        return self._c.open_support_url()

    def get_hotkey(self) -> dict[str, Any]:
        return self._c.get_hotkey()

    def set_hotkey(self, vk: int, mods: int, label: str) -> dict[str, Any]:
        return self._c.set_hotkey(vk, mods, label)

    def reset_hotkey(self) -> dict[str, Any]:
        return self._c.reset_hotkey()

    def pause_hotkey(self, paused: bool) -> dict[str, Any]:
        return self._c.pause_hotkey(paused)

    def hide_overlay(self) -> dict[str, Any]:
        return self._c.toggle_visible()

    def close_overlay(self) -> dict[str, Any]:
        return self._c.close_overlay()


def main() -> None:
    parser = argparse.ArgumentParser(description="Path of Assistant — PoE 2 In-Game Overlay")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--mode", choices=tuple(MODE_GEOMETRY.keys()), default="mini")
    parser.add_argument("--debug", action="store_true", help="Enable WebView2 developer tools")
    args = parser.parse_args()
    _configure_logging()
    logger.info("Overlay starting pid=%d", os.getpid())

    try:
        import webview  # type: ignore
    except ImportError:
        logger.error("pywebview is not installed. Run: pip install pywebview")
        sys.exit(1)

    port = _resolve_server_port(args.port)
    server_proc = _ensure_backend_running(port)
    try:
        _run_window(port, args, webview)
        logger.info("Overlay window closed normally")
    except Exception:
        logger.exception("Overlay window failed")
        raise
    finally:
        _stop_owned_backend(server_proc)


def _run_window(port: int, args: argparse.Namespace, webview: Any) -> None:
    controller = OverlayController(port=port)
    bridge = OverlayBridge(controller)

    x, y, w, h = controller._anchor_geometry(args.mode)
    overlay_url = f"http://127.0.0.1:{port}/overlay?native=1"

    # Avoid taking focus from a live game on a mini-HUD launch or recovery.
    passive_start = IS_WINDOWS and args.mode == "mini" and _clipboard_read_allowed(*_foreground_window_info()[:2])
    window = webview.create_window(
        title=OVERLAY_TITLE,
        url=overlay_url,
        js_api=bridge,
        x=x,
        y=y,
        width=w,
        height=h,
        min_size=(220, 34),
        frameless=True,
        on_top=True,
        easy_drag=False,
        focus=not passive_start,
        background_color="#090607",
    )
    controller.attach_window(window)
    if IS_WINDOWS:
        bridge._filter_reload.attach(window, port)

    def _on_started() -> None:
        controller._mode = args.mode
        if passive_start:
            # pywebview applies WS_EX_NOACTIVATE for focus=False. Restore normal click-to-focus
            # once shown so the drawer can still accept chat and settings input.
            window.focus = True
            hwnd = controller._ensure_hwnd()
            if hwnd:
                style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style & ~0x08000000)
        controller.start_background_services()

    try:
        gui_backend = "edgechromium" if IS_WINDOWS else None
        webview.start(_on_started, gui=gui_backend, debug=args.debug)
    finally:
        controller.stop()


if __name__ == "__main__":
    main()
