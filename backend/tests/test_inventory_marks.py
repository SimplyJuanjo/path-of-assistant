import ctypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import overlay_app as oa
from app.inventory_marks import CopyGate, Grid, Marks, recommend

SPANISH = """Clase de objeto: Cascos
Rareza: Raro
Corona de prueba
Diadema dorada
--------
Nivel de objeto: 48
--------
+2 al nivel de todas las habilidades de esbirros"""

BOOTS = """Item Class: Boots
Rarity: Normal
Iron Greaves
--------
Item Level: 35"""


@pytest.mark.parametrize("item,code", [
    (SPANISH, "G"),
    (SPANISH.replace("+2 al nivel de todas las habilidades de esbirros", "+5 a la destreza"), "D"),
    (SPANISH + "\r\n--------\r\nSin identificar", "?"),
    (SPANISH.replace("Raro", "Único"), "P"),
    (SPANISH.replace("Cascos", "Botas").replace("Diadema dorada", "Grebas de hierro")
     .replace("+2 al nivel de todas las habilidades de esbirros", "Atributo desconocido"), "?"),
    (BOOTS, "V"),
    (BOOTS + "\n--------\nQuality: +10%", "R"),
    (BOOTS + "\n--------\nSockets: S", "R"),
    (BOOTS.replace("35", "77") + "\n--------\nSockets: S", "?"),
    (BOOTS.replace("Normal", "Magic") + "\n--------\n+5 to Dexterity", "D"),
    (BOOTS.replace("Normal", "Magic") + "\n--------\n25% increased Movement Speed", "G"),
    (BOOTS.replace("Normal", "Rare") + "\n--------\n+65 to maximum Life\n+25% to Cold Resistance", "G"),
    ("Item Class: Currency\nRarity: Currency\nExalted Orb\n--------\nStack Size: 1/20", "G"),
])
def test_suggestions(item, code):
    assert oa.is_poe_item_text(item)
    assert recommend(item).code == code


def test_grid_edges_and_scaling():
    grid = Grid.from_client(0, 0, 3440, 1440)
    assert grid == Grid(2575, 787, 842, 351)
    assert grid.cell(2574, 787) is None
    assert grid.cell(2575, 787) == (0, 0)
    assert grid.cell(3416, 1137) == (11, 4)
    assert grid.cell(3417, 1137) is None
    assert grid.cell(3416, 1138) is None
    for g in (grid, Grid.from_client(-1920, 80, 1920, 1080)):
        for row in range(5):
            for col in range(12):
                x, y, r, b = g.rect((col, row))
                assert g.cell(g.x + x, g.y + y) == (col, row)
                assert g.cell(g.x + r - 1, g.y + b - 1) == (col, row)
                assert g.cell(g.x + (x+r)//2, g.y + (y+b)//2) == (col, row)


def test_shop_reopens_marks_after_escape_and_respects_manual_hide():
    m = Marks()
    m.put((1, 4), recommend(BOOTS))
    m.observe_panel(True)
    m.command("hide")
    for _ in range(3):
        m.observe_panel(False)
    assert m.observe_panel(True) and m.shown
    m.command("toggle")
    assert not m.observe_panel(True) and not m.shown
    for _ in range(3):
        m.observe_panel(False)
    assert m.observe_panel(True) and m.shown
    assert not m.observe_panel(False) and m.shown
    m.observe_panel(False)
    assert m.observe_panel(False) and not m.shown
    m.command("clear")
    assert not m.observe_panel(True) and not m.cells


@pytest.mark.skipif(not oa.IS_WINDOWS, reason="Native inventory worker")
def test_inventory_border_in_two_captures():
    from app.inventory_win32 import backpack_border, api
    grid = Grid(2575, 787, 842, 351)
    for middle in ([(3,2,1), (63,49,33), (43,34,24)], [(3,2,1), (66,53,33), (46,36,24)]):
        rows = {38: [(7,6,3), (73,56,38), (51,38,27)], 148: middle, 315: [(0,0,0)]*3}
        assert backpack_border(grid, lambda x, y: api.RGB(*rows[y-grid.y][x-grid.x+2]))
    assert not backpack_border(grid, lambda x, y: api.RGB(65,49,33))


def test_empty_slots_require_two_reads_and_do_not_resurrect_pending_marks():
    m = Marks()
    a, b = (1, 3), (4, 3)
    old = recommend(BOOTS)
    m.put(a, old)
    m.put(b, recommend(SPANISH))
    m.hover = a
    assert not m.observe_empty({a, b})
    assert not m.observe_empty(set())  # lost focus, hidden panel or occupied again
    assert not m.observe_empty({a})
    assert m.observe_empty({a}) == {a}
    assert list(m.cells) == [b] and m.shown and m.hover is None
    assert not m.resolve(a, old, recommend(SPANISH))
    assert not m.observe_empty({b})
    m.put(b, old)
    assert not m.observe_empty({b})
    m.command("hide")
    m.observe_panel(True)
    assert not m.observe_empty({b})
    assert m.observe_empty({b}) == {b}
    assert not m.shown and not m.cells and not m.empty_once


@pytest.mark.skipif(not oa.IS_WINDOWS, reason="Native inventory worker")
def test_slot_texture_and_marker_positions():
    from app.inventory_win32 import api, slot_empty
    grid = Grid.from_client(0, 0, 3440, 1440)
    points = [(30, 30), (21, 21), (49, 39), (49, 59), (39, 39), (49, 21)]
    for cell, levels in [((4, 0), [8, 16, 5, 1, 9, 11]), ((7, 4), [8, 12, 5, 0, 9, 14])]:
        x, y, _, _ = grid.rect(cell)
        colors = {(grid.x+x+dx, grid.y+y+dy): api.RGB(v, v, v)
                  for (dx, dy), v in zip(points, levels)}
        read = lambda x, y: colors[x, y]
        assert slot_empty(grid, cell, read)
        colors[grid.x+x+49, grid.y+y+59] = api.RGB(3, 3, 29)
        assert not slot_empty(grid, cell, read)
    for color in [0, -1, api.RGB(8, 8, 8), api.RGB(3, 3, 29), api.RGB(66, 4, 3)]:
        assert not slot_empty(grid, cell, lambda x, y: color)
    assert not slot_empty(Grid.from_client(0, 0, 1920, 1080), (0, 0), None)


def test_one_change_per_copy_at_initial_cursor():
    gate = CopyGate(5)
    assert gate.poll(6, False, 0, None) is None
    assert gate.poll(6, True, 1, lambda: (5, 6)) is None
    assert gate.poll(7, False, 1.1, lambda: (7, 8)) == (5, 6)
    assert gate.poll(8, False, 1.2, None) is None
    assert gate.poll(8, True, 2, lambda: (5, 6)) is None
    assert gate.poll(9, False, 2.5, None) is None
    assert gate.poll(10, True, 3, lambda: (2, 4)) == (2, 4)
    assert gate.poll(11, True, 3.1, None) is None


def test_clipboard_updates_cannot_authorize_reads_without_a_manual_copy():
    gate = CopyGate(10)
    for seq in range(10, 14):
        assert gate.poll(seq, False, 1, None, ready=lambda: True) is None


def test_gate_waits_for_format_metadata_and_consumes_press_once():
    gate = CopyGate(10)
    assert gate.poll(11, True, 1, lambda: (10, 20), ready=lambda: False) is None
    assert gate.poll(11, False, 1.01, None, ready=lambda: False) is None
    assert gate.poll(11, False, 1.05, None, ready=lambda: True) == (10, 20)
    assert gate.poll(12, False, 1.06, None, ready=lambda: True) is None
    assert gate.poll(13, True, 2, lambda: (20, 40), ready=lambda: False) is None
    assert gate.poll(13, False, 2.5, None, ready=lambda: True) is None


def test_compare_still_works_outside_grid_or_with_marks_disabled():
    c = oa.OverlayController(1)
    assert oa.OverlayBridge(c).inventory_marks("status") is False
    g = Grid(0, 0, 842, 351)
    marks = Marks()
    assert not c._copied_item("chat", g, (1, 1), marks)
    assert not c._copied_item(BOOTS, g, (-1, 1), marks)
    assert not c._copied_item(SPANISH, g, (1, 1), marks)
    assert not marks.cells
    assert c._clip_compare_queue.qsize() == 2


@pytest.mark.parametrize("has_pywin32", [False, True])
def test_auto_compare_without_marks_reads_once_per_press_and_never_uses_gdi(monkeypatch, has_pywin32):
    win = Mock() if has_pywin32 else None
    monkeypatch.setattr(oa, "_inventory_win32", win)
    monkeypatch.setattr(oa, "IS_WINDOWS", True)
    controller = oa.OverlayController(1)
    bridge = oa.OverlayBridge(controller)
    assert not bridge.inventory_marks("status")
    if not has_pywin32:
        assert not bridge.inventory_marks("enable")

    # Ctrl+C, sequence number, Unicode format available. The first GetClipboardData
    # returns no data. Subsequent changes must wait for another physical press.
    frames = [(False, 1, True), (False, 2, True), (True, 3, False), (True, 3, True),
              (True, 4, True), (False, 5, True), (True, 6, True), (False, 7, True)]
    index = 0
    calls = []
    item = ctypes.create_unicode_buffer(BOOTS)

    def read(fmt):
        calls.append(index)
        return 0 if index == 3 else 123

    def advance(delay):
        nonlocal index
        assert delay < 0.1
        index += 1
        if index == len(frames):
            controller.stop()

    monkeypatch.setattr(controller._stop_event, "wait", advance)
    monkeypatch.setattr(oa, "time", SimpleNamespace(monotonic=lambda: 1 + index / 50))
    monkeypatch.setattr(oa, "_window_info", lambda hwnd: ("", "PathOfExileSteam.exe", 99))
    monkeypatch.setattr(oa, "_user32", SimpleNamespace(
        GetForegroundWindow=lambda: 7, GetClipboardOwner=lambda: 7,
        GetAsyncKeyState=lambda vk: 0x8000 if frames[index][0] else 0,
        GetClipboardSequenceNumber=lambda: frames[index][1],
        IsClipboardFormatAvailable=lambda fmt: frames[index][2],
        OpenClipboard=lambda hwnd: True, CloseClipboard=lambda: None, GetClipboardData=read,
    ), raising=False)
    monkeypatch.setattr(oa, "_kernel32", SimpleNamespace(
        GlobalLock=lambda handle: ctypes.addressof(item), GlobalUnlock=lambda handle: None,
    ), raising=False)
    controller._inventory_loop()
    assert calls == [3, 6]
    assert controller._clip_compare_queue.get_nowait() == (BOOTS, None)
    assert controller._clip_compare_queue.empty()
    if win:
        assert not win.mock_calls


@pytest.mark.parametrize("change", ["foreground", "sequence", "process", "owner"])
def test_copy_revalidates_game_after_opening_clipboard(monkeypatch, change):
    monkeypatch.setattr(oa, "IS_WINDOWS", True)
    api = Mock()
    api.GetForegroundWindow.side_effect = [1, 2 if change == "foreground" else 1, 1]
    api.GetClipboardSequenceNumber.side_effect = [7, 8 if change == "sequence" else 7, 7]
    api.GetAsyncKeyState.return_value = 0x8000
    api.GetClipboardOwner.return_value = 2 if change == "owner" else 1
    api.GetClipboardData.return_value = 0
    monkeypatch.setattr(oa, "_user32", api, raising=False)
    monkeypatch.setattr(oa, "_window_info", lambda hwnd: (
        "", "other.exe" if change == "process" or hwnd != 1 else "PathOfExile.exe", hwnd))
    assert oa._poll_game_copy(1, CopyGate(6), 1.0, lambda: (1, 1)) is None
    api.OpenClipboard.assert_called_once()
    api.GetClipboardData.assert_not_called()
    api.CloseClipboard.assert_called_once()


@pytest.mark.parametrize("disable", ["marks", "auto_compare"])
def test_switch_off_drops_queued_and_inflight_mark_work(monkeypatch, disable):
    monkeypatch.setattr(oa, "_inventory_win32", Mock())
    controller = oa.OverlayController(1)
    bridge = oa.OverlayBridge(controller)
    assert bridge.inventory_marks("enable")
    marks, grid = Marks(), Grid(0, 0, 842, 351)
    for x in (10, 90):
        assert controller._copied_item(BOOTS, grid, (x, 20), marks)
    controller._price_queue.put(("pending price",))

    def post(url, payload, timeout):
        if disable == "marks":
            bridge.inventory_marks("disable")
            bridge.inventory_marks("enable")
        else:
            controller.set_auto_compare(False)
            controller.set_auto_compare(True)
        controller.stop()
        return {"session_id": "session", "advice": {"code": "G", "reason": "PoB", "market": True}}

    monkeypatch.setattr(oa, "_http_post_json", post)
    controller._clipboard_compare_loop()
    assert controller._mark_commands.get_nowait() == "clear"
    assert controller._clip_compare_queue.empty()
    assert controller._price_queue.empty()
    assert controller._mark_results.empty()
    assert not oa.OverlayBridge(oa.OverlayController(1)).inventory_marks("status")


@pytest.mark.parametrize("disable", ["marks", "auto_compare"])
def test_switch_off_clears_marks_and_stops_pixel_reads_until_opt_in(monkeypatch, disable):
    win = Mock()
    win.client_grid.return_value = Grid(0, 0, 842, 351)
    win.stash_grid.return_value = None
    win.commands.return_value = set()
    win.api.GetCursorPos.return_value = (30, 30)
    win.backpack_visible.return_value = False
    monkeypatch.setattr(oa, "_inventory_win32", win)
    controller = oa.OverlayController(1)
    bridge = oa.OverlayBridge(controller)
    assert bridge.inventory_marks("enable")
    index = 0
    snapshots = []

    def advance(delay):
        nonlocal index
        assert delay < 0.1
        marks = win.InventoryWindow.call_args.args[0]
        snapshots.append((bool(marks.cells), win.backpack_visible.call_count))
        if index in (1, 3):
            if disable == "marks":
                bridge.inventory_marks("disable" if index == 1 else "enable")
            else:
                controller.set_auto_compare(index == 3)
        index += 1
        if index == 5:
            controller.stop()

    monkeypatch.setattr(controller._stop_event, "wait", advance)
    monkeypatch.setattr(oa, "time", SimpleNamespace(monotonic=lambda: 1 + index))
    monkeypatch.setattr(oa, "_window_info", lambda hwnd: ("", "PathOfExileSteam.exe", 99))
    monkeypatch.setattr(oa, "_user32", SimpleNamespace(
        GetForegroundWindow=lambda: 1, GetAsyncKeyState=lambda vk: 0x8000 if index == 1 else 0,
        IsClipboardFormatAvailable=lambda fmt: True,
    ), raising=False)
    monkeypatch.setattr(oa, "_get_clipboard_seq", lambda: index)
    monkeypatch.setattr(oa, "_read_clipboard_text", lambda **kw: BOOTS)
    controller._inventory_loop()
    assert snapshots == [(False, 0), (True, 1), (False, 1), (False, 1), (False, 1)]
    win.InventoryWindow.return_value.close.assert_called_once()


@pytest.mark.skipif(not oa.IS_WINDOWS, reason="Native inventory worker")
def test_worker_actions_and_focus(monkeypatch):
    from app import inventory_win32 as win

    # Window, sequence, keys, cursor x. Never use real clipboard or game input.
    frames = [
        (1, 0, "", 30), (1, 1, "C", 30), (1, 1, "", 90), (1, 2, "C", 90),
        (2, 3, "C", 180), (1, 3, "", 180), (1, 3, "I", 30), (1, 3, "I", 30),
        (1, 3, "", 30), (1, 3, "M", 30), (1, 3, "Z", 30), (1, 3, "X", 30),
    ]
    snapshots, reads = [], []
    grid = Grid(0, 0, 842, 351)
    c = oa.OverlayController(1)
    assert oa.OverlayBridge(c).inventory_marks("enable")
    idx = 0

    class Layer:
        def __init__(self, marks):
            self.marks = marks

        def update(self, area, dirty):
            snapshots.append((bool(area and self.marks.shown), list(self.marks.cells)))

        def close(self):
            pass

    def wait(seconds):
        nonlocal idx
        idx += 1
        if seconds > 0.1 or idx >= len(frames):
            c._stop_event.set()

    def down(key):
        keys = frames[idx][2]
        return ((key == 0x11 and keys in ("C", "M", "X", "Z")) or
                (key == 0x10 and keys in ("M", "X", "Z")) or key == ord(keys or "\0"))

    monkeypatch.setattr(c._stop_event, "wait", wait)
    monkeypatch.setattr(oa, "_user32", SimpleNamespace(
        GetForegroundWindow=lambda: frames[idx][0], GetAsyncKeyState=lambda vk: 0x8000 if down(vk) else 0,
        IsClipboardFormatAvailable=lambda fmt: True))
    monkeypatch.setattr(oa, "_window_info", lambda hwnd: (
        "", "PathOfExileSteam.exe" if hwnd == 1 else "other.exe", 1))
    monkeypatch.setattr(oa, "_get_clipboard_seq", lambda: frames[idx][1])
    monkeypatch.setattr(oa, "_read_clipboard_text", lambda **kw: reads.append(idx) or SPANISH)
    monkeypatch.setattr(win, "InventoryWindow", Layer)
    monkeypatch.setattr(win, "physical_coordinates", lambda: None)
    monkeypatch.setattr(win, "client_grid", lambda hwnd: grid)
    monkeypatch.setattr(win, "backpack_visible", lambda grid: None)
    monkeypatch.setattr(win, "api", SimpleNamespace(GetCursorPos=lambda: (frames[idx][3], 30)))
    monkeypatch.setattr(win, "down", down)
    c._inventory_loop()
    assert reads == [1, 3]
    assert snapshots[3] == (True, [(0, 0), (1, 0)])
    assert [s[0] for s in snapshots[4:10]] == [False, True, False, False, False, True]
    assert snapshots[-2] == (True, [(1, 0)])
    assert snapshots[-1] == (False, [])
