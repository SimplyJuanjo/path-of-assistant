"""One manual, fixed PoE2 filter command for the native WebView2 overlay."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import secrets
import threading
import time
from typing import Any, Callable


_GAME_TITLE = "Path of Exile 2"
_GAME_CLASS = "POEWindowClass"
_GAME_EXES = {
    "pathofexile.exe", "pathofexile_x64.exe", "pathofexilesteam.exe",
    "pathofexilesteam_x64.exe", "pathofexile_x64steam.exe",
    "pathofexile2.exe", "pathofexile2_x64.exe", "pathofexile2steam.exe",
}

# Capture the physical click before React handles it. An injected call, a timer,
# a synthetic .click(), or clicking another part of the HUD cannot arm the bridge.
_INSTALL_GESTURE = """
(() => {
    if (window !== window.top || location.href !== EXPECTED_URL) return false;
    let clickedAt = null;
    window.addEventListener("click", event => {
        const button = event.target.closest?.("button#poa-reload-loot-filter");
        clickedAt = event.isTrusted && event.button === 0 && event.detail === 1 &&
            button && !button.disabled && button === document.getElementById(button.id)
            ? performance.now() : null;
    }, true);
    Object.defineProperty(window, "__poaTakeFilterClick", {value: () => {
        const at = clickedAt;
        clickedAt = null;
        return at !== null && performance.now() - at < 1000 &&
            location.href === EXPECTED_URL && navigator.userActivation.isActive ? TOKEN : "";
    }});
    return true;
})()
"""


def _failure(message: str) -> dict[str, Any]:
    return {"ok": False, "message": message}


class FilterReload:
    """Keep navigation, click consumption and the independent double-click guard together."""

    def __init__(self) -> None:
        self._window = None
        self._url = ""
        self._pinned = False
        self._token = ""
        self._lock = threading.Lock()
        self._next_click = 0.0

    def attach(self, window: Any, port: int) -> None:
        self._window = window
        self._url = f"http://127.0.0.1:{port}/overlay?native=1"
        window.events.before_show += self._pin_navigation
        window.events.loaded += self._install

    def _pin_navigation(self) -> None:
        # pywebview runs before_show on the WinForms thread, before the first
        # navigation. If WebView2 is unavailable the command stays disabled.
        webview = self._window.native.browser.webview
        webview.NavigationStarting += self._navigating
        self._pinned = True

    def _navigating(self, _sender: Any, args: Any) -> None:
        if str(args.Uri) != self._url:
            args.Cancel = True
        else:
            self._token = ""

    def _install(self) -> None:
        # A cancelled WebView2 navigation fires loaded again on the same
        # document. Only an accepted navigation resets the gesture token.
        if self._token or not self._pinned or self._window.get_current_url() != self._url:
            return
        token = secrets.token_hex(16)
        script = _INSTALL_GESTURE.replace("EXPECTED_URL", json.dumps(self._url)).replace("TOKEN", json.dumps(token))
        if self._window.evaluate_js(script) is True:
            self._token = token

    def invoke(self, send: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        duplicate = _failure("Espera un momento antes de volver a recargar.")
        if not self._lock.acquire(blocking=False):
            return duplicate
        try:
            if not self._token or self._window.get_current_url() != self._url:
                return _failure("Usa el botón del overlay local de Windows.")
            token = self._window.evaluate_js("window.__poaTakeFilterClick?.()")
            if not token or token != self._token:
                return _failure("Pulsa el botón de recarga del filtro.")
            if time.monotonic() < self._next_click:
                return duplicate
            self._next_click = time.monotonic() + 1.5
            return send()
        except Exception:
            return _failure("No se pudo enviar el comando. Comprueba el juego y el overlay.")
        finally:
            self._lock.release()


def reload_in_game(
    user32: Any, overlay: int, window_info: Callable[[int], tuple[str, str, int]]
) -> dict[str, Any]:
    """Target only a validated HWND. Never fall back to global keyboard input."""
    game = user32.FindWindowW(_GAME_CLASS, _GAME_TITLE)
    if not game:
        return _failure("Abre Path of Exile 2 en este equipo.")
    title, exe, pid = window_info(game)
    if not pid or title != _GAME_TITLE or exe.lower() not in _GAME_EXES:
        return _failure("No se pudo verificar la ventana de Path of Exile 2.")
    if not user32.IsWindowVisible(game) or user32.IsIconic(game):
        return _failure("Vuelve a mostrar la ventana de PoE2 antes de recargar.")
    # A click can give the WebView focus. Return it to the game only from
    # this overlay, never from another application the user switched to.
    foreground = user32.GetForegroundWindow()
    if foreground != game:
        if not overlay or foreground != overlay or window_info(overlay)[2] != os.getpid():
            return _failure("Abre el overlay desde PoE2 y vuelve a pulsar el botón.")
        if not user32.SetForegroundWindow(game):
            return _failure("No se pudo dar el foco a PoE2.")

    # Enter opens an empty chat. The player must have closed any existing
    # draft first. WM_CHAR types only literal text, without key bindings or
    # a shared clipboard. Each send waits for the same window to handle it.
    enter = ((0x0100, 13, 0x001C0001), (0x0101, 13, 0xC01C0001))
    command = tuple((0x0102, ord(char), 1) for char in "/reloaditemfilter")
    owner = wt.DWORD()
    result = ctypes.c_size_t()
    for msg, key, flags in (*enter, *command, *enter):
        if any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
            return _failure("Suelta Mayús, Ctrl, Alt y Windows. Revisa el chat del juego.")
        if (user32.GetForegroundWindow() != game
                or not user32.GetWindowThreadProcessId(game, ctypes.byref(owner))
                or owner.value != pid or user32.IsIconic(game)):
            return _failure("PoE2 perdió el foco. Revisa el chat antes de reintentar.")
        if not user32.SendMessageTimeoutW(game, msg, key, flags, 0x0023, 150, ctypes.byref(result)):
            return _failure("PoE2 no recibió todo el comando. Revisa el chat del juego.")
    return {"ok": True, "message": "Comando enviado a PoE2. Comprueba el filtro en el juego."}
