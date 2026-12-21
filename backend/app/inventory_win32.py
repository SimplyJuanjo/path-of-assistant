"""Click-through GDI layer. Transient local pixel reads, no image files or game hooks."""
from __future__ import annotations

import ctypes
import os
from contextlib import contextmanager

import win32api as api
import win32con as wc
import win32gui as gui

from app.inventory_marks import Grid, Marks, STYLES

KEY = api.RGB(1, 0, 1)
DARK = api.RGB(14, 17, 24)
FLAGS = wc.WS_EX_NOACTIVATE | wc.WS_EX_LAYERED | wc.WS_EX_TRANSPARENT | wc.WS_EX_TOOLWINDOW | wc.WS_EX_TOPMOST


def physical_coordinates() -> None:
    # Applies only to this worker. WebView2 manages its own DPI context.
    change = ctypes.WinDLL("user32").SetThreadDpiAwarenessContext
    change.argtypes = [ctypes.c_void_p]
    change.restype = ctypes.c_void_p
    change(-4)


def client_grid(hwnd: int) -> Grid:
    _, _, w, h = gui.GetClientRect(hwnd)
    return Grid.from_client(*gui.ClientToScreen(hwnd, (0, 0)), w, h)


def backpack_border(grid: Grid, pixel) -> bool:
    """Three calibrated spots on the bronze seam, outside all badges and item icons."""
    hits = 0
    for dy in (38, 148, 315):
        y = grid.y + dy
        edge = pixel(grid.x - 1, y)
        red, green, blue = edge & 255, (edge >> 8) & 255, (edge >> 16) & 255
        if not (42 <= red <= 92 and 5 <= red - green <= 25 and 6 <= green - blue <= 30):
            continue
        dark = pixel(grid.x - 2, y)
        inner = pixel(grid.x, y)
        if max(dark & 255, (dark >> 8) & 255, (dark >> 16) & 255) < 18 and 8 <= red - (inner & 255) <= 35:
            hits += 1
            if hits == 2:
                return True
    return False


@contextmanager
def _pixels(x, y, w, h):
    """One bounded GDI read per region instead of a GPU round trip per pixel."""
    screen = gui.GetDC(0)
    dc = bitmap = old = None
    try:
        dc = gui.CreateCompatibleDC(screen)
        bitmap = gui.CreateCompatibleBitmap(screen, w, h)
        old = gui.SelectObject(dc, bitmap)
        gui.BitBlt(dc, 0, 0, w, h, screen, x, y, wc.SRCCOPY)
        yield lambda px, py: gui.GetPixel(dc, px-x, py-y)
    finally:
        if old:
            gui.SelectObject(dc, old)
        if bitmap:
            gui.DeleteObject(bitmap)
        if dc:
            gui.DeleteDC(dc)
        if screen:
            gui.ReleaseDC(0, screen)


def backpack_visible(grid: Grid) -> bool | None:
    # Other UI scales retain the keyboard controls until calibrated.
    if (grid.width, grid.height) != (842, 351):
        return None
    with _pixels(grid.x-2, grid.y, 3, grid.height) as pixel:
        return backpack_border(grid, pixel)


def stash_grid(pack: Grid) -> Grid | None:
    # Calibrated 3440 x 1440 client. The numbered 12x12 tabs are on the left.
    if (pack.width, pack.height) != (842, 351):
        return None
    return Grid(pack.x - 2575 + 22, pack.y - 787 + 167, 840, 840, 12)


def detect_stash_tab(grid: Grid, pixel) -> int | None:
    """Selected brown tab is lighter just above the gold divider. Fail closed."""
    def bronze(x, y, lo, hi):
        v = pixel(grid.x + x, grid.y + y)
        r, g, b = v & 255, (v >> 8) & 255, (v >> 16) & 255
        return lo <= r <= hi and 5 <= r-g <= 24 and 8 <= g-b <= 34

    # Standard 1–4 after Currency, Essence, Gem, Runa. Ignore tab text and cursor.
    active = []
    inactive = 0
    for tab, x in enumerate((540, 620, 700, 780), 1):
        if bronze(x - 18, -7, 71, 96) and bronze(x + 18, -7, 71, 96):
            active.append(tab)
        elif bronze(x - 18, -7, 26, 55):
            inactive += 1
    if len(active) != 1 or inactive < 2:
        return None
    if not any(bronze(520, dy, 87, 100) and bronze(760, dy, 87, 100)
               for dy in (-3, -2, -4, -1, -5)):
        return None
    return active[0]


def stash_tab(grid: Grid | None) -> int | None:
    if not grid:
        return None
    with _pixels(grid.x+510, grid.y-8, 300, 8) as pixel:
        return detect_stash_tab(grid, pixel)


# Empty slots have a dark, neutral quatrefoil. Use interior points outside
# the painted frame, badge and stack counter. Reject solid black and tooltips.
_EMPTY_TEXTURE = (
    (30, 30, 6, 10), (21, 21, 9, 19), (49, 39, 3, 8),
    (49, 59, 0, 5), (39, 39, 6, 11), (49, 21, 7, 20),
)


def slot_empty(grid: Grid, cell: tuple[int, int], pixel) -> bool:
    if (grid.width, grid.height, grid.rows) not in ((842, 351, 5), (840, 840, 12)):
        return False
    x, y, _, _ = grid.rect(cell)
    for dx, dy, low, high in _EMPTY_TEXTURE:
        color = pixel(grid.x + x + dx, grid.y + y + dy)
        red, green, blue = color & 255, (color >> 8) & 255, (color >> 16) & 255
        margin = 2 if grid.rows == 12 else 0
        if not low-margin <= red <= high+margin or max(red, green, blue) - min(red, green, blue) > 2:
            return False
    return True


def empty_slots(grid: Grid, cells) -> set[tuple[int, int]]:
    if not cells:
        return set()
    coords = [grid.rect(cell) for cell in cells]
    x, y = min(c[0] for c in coords), min(c[1] for c in coords)
    w, h = max(c[2] for c in coords) - x, max(c[3] for c in coords) - y
    with _pixels(grid.x+x, grid.y+y, w, h) as pixel:
        return {cell for cell in cells if slot_empty(grid, cell, pixel)}


def _fill(dc, rect, color, border=0):
    brush = gui.CreateSolidBrush(color)
    try:
        if border:
            x, y, r, b = rect
            for i in range(border):
                gui.FrameRect(dc, (x+i, y+i, r-i, b-i), brush)
        else:
            gui.FillRect(dc, rect, brush)
    finally:
        gui.DeleteObject(brush)


def _color(code):
    rgb = STYLES[code][0]
    return api.RGB(rgb >> 16, (rgb >> 8) & 255, rgb & 255)


def paint(dc, grid: Grid, marks: Marks, height: int) -> None:
    _fill(dc, (0, 0, grid.width, height), KEY)
    if not marks.cells:
        return
    scale = grid.width / 842
    font = gui.LOGFONT()
    font.lfFaceName = "Segoe UI"
    font.lfHeight = -max(12, round(18 * scale))
    font.lfWeight = 700
    font.lfQuality = wc.ANTIALIASED_QUALITY
    handle = gui.CreateFontIndirect(font)
    previous = gui.SelectObject(dc, handle)
    try:
        gui.SetBkMode(dc, wc.TRANSPARENT)
        align = wc.DT_CENTER | wc.DT_VCENTER | wc.DT_SINGLELINE | wc.DT_NOPREFIX
        for cell, advice in marks.cells.items():
            x, y, r, b = grid.rect(cell)
            color = _color(advice.code)
            thick = max(2, round(scale * 3))
            _fill(dc, (x+1, y+1, r-1, b-1), DARK, thick+2)
            _fill(dc, (x+2, y+2, r-2, b-2), color, thick)
            side = max(15, round(22 * scale))
            # Bottom-left leaves the stack count and the centre of the icon readable.
            badge = (x+2, b-side-2, x+side+2, b-2)
            _fill(dc, badge, color)
            gui.SetTextColor(dc, DARK)
            gui.DrawText(dc, advice.code, -1, badge, align)
        col, row = last = marks.hover if marks.hover in marks.cells else next(reversed(marks.cells))
        advice = marks.cells[last]
        prefix = f"Alijo {marks.tab} · " if marks.tab else ""
        msg = f"{prefix}{chr(65+col)}{row+1}   {STYLES[advice.code][1]}"
        if advice.market_label:
            msg += "   ·   " + advice.market_label
        bar = (grid.width // 5, grid.height + 4, grid.width - 6, height - 1)
        _fill(dc, bar, DARK)
        left, top, right, bottom = bar
        mid = (top + bottom) // 2
        gui.SetTextColor(dc, _color(advice.code))
        gui.DrawText(dc, msg, -1, (left, top, right, mid), align | wc.DT_END_ELLIPSIS)
        gui.SetTextColor(dc, api.RGB(241, 243, 249))
        gui.DrawText(dc, advice.reason, -1, (left, mid, right, bottom), align | wc.DT_END_ELLIPSIS)
    finally:
        gui.SelectObject(dc, previous)
        gui.DeleteObject(handle)


class InventoryWindow:
    def __init__(self, marks: Marks):
        self.marks = marks
        self.grid = None
        self.visible = False
        self.instance = api.GetModuleHandle(None)
        self.name = f"POAInventory{os.getpid()}_{id(self)}"
        klass = gui.WNDCLASS()
        klass.hInstance = self.instance
        klass.lpszClassName = self.name
        klass.lpfnWndProc = self._proc
        gui.RegisterClass(klass)
        self.hwnd = gui.CreateWindowEx(FLAGS, self.name, "POA Inventory", wc.WS_POPUP,
                                       0, 0, 1, 1, 0, 0, self.instance, None)
        gui.SetLayeredWindowAttributes(self.hwnd, KEY, 255, wc.LWA_COLORKEY)

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == wc.WM_NCHITTEST:
            return wc.HTTRANSPARENT
        if msg == wc.WM_ERASEBKGND:
            return 1
        if msg == wc.WM_PAINT and self.grid:
            dc, info = gui.BeginPaint(hwnd)
            try:
                paint(dc, self.grid, self.marks, self.height)
            finally:
                gui.EndPaint(hwnd, info)
            return 0
        return gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def update(self, grid: Grid | None, dirty: bool):
        gui.PumpWaitingMessages()
        if not grid or not self.marks.shown or not self.marks.cells:
            if self.visible:
                gui.ShowWindow(self.hwnd, wc.SW_HIDE)
                self.visible = False
            return
        if dirty or grid != self.grid or not self.visible:
            self.grid = grid
            self.height = grid.height + max(40, round(grid.width * 0.069))
            gui.SetWindowPos(self.hwnd, wc.HWND_TOPMOST, grid.x, grid.y, grid.width, self.height,
                             wc.SWP_NOACTIVATE | wc.SWP_SHOWWINDOW)
            gui.InvalidateRect(self.hwnd, None, False)
            gui.UpdateWindow(self.hwnd)
            self.visible = True

    def close(self):
        gui.DestroyWindow(self.hwnd)
        gui.UnregisterClass(self.name, self.instance)


def down(vk: int) -> bool:
    return bool(api.GetAsyncKeyState(vk) & 0x8000)


def commands() -> set[str]:
    """Observe only shortcuts relevant to this layer, while the game is foreground."""
    if down(wc.VK_CONTROL):
        if down(wc.VK_SHIFT):
            return {cmd for key, cmd in (("M", "toggle"), ("X", "clear"), ("Z", "remove"))
                    if down(ord(key))}
        return set()
    if down(wc.VK_ESCAPE) or down(wc.VK_SPACE):
        return {"hide"}
    if down(ord("I")):
        return {"inventory"}
    return set()
