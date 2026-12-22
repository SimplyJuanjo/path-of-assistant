from types import SimpleNamespace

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


def test_short_taps_need_new_game_owned_data():
    gate = CopyGate(10)
    assert gate.poll(10, False, 1, None, owned=lambda: True) is None
    assert gate.poll(11, False, 1.1, None, owned=lambda: False) is None
    assert gate.poll(12, False, 1.2, lambda: (12, 42), owned=lambda: True) == (12, 42)
    assert gate.poll(12, False, 1.3, None, owned=lambda: True) is None


def test_empty_clipboard_retries_for_same_cell_and_expires():
    gate = CopyGate(10)
    point = gate.poll(11, True, 1, lambda: (10, 20))
    gate.retry(point, 1)
    assert gate.poll(11, False, 1.01, None) is None
    assert gate.poll(11, False, 1.05, None) == (10, 20)
    gate.retry(point, 1.05)
    assert gate.poll(12, False, 1.06, None) == (10, 20)
    gate.retry(point, 1.06)
    assert gate.poll(12, False, 1.5, None) is None


def test_compare_still_works_outside_grid_or_with_marks_disabled():
    c = oa.OverlayController(1)
    g = Grid(0, 0, 842, 351)
    marks = Marks()
    assert not c._copied_item("chat", g, (1, 1), marks)
    assert not c._copied_item(BOOTS, g, (-1, 1), marks)
    c._marks_enabled = False
    assert not c._copied_item(SPANISH, g, (1, 1), marks)
    assert not marks.cells
    assert c._clip_compare_queue.qsize() == 2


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
    monkeypatch.setattr(oa, "_user32", SimpleNamespace(GetForegroundWindow=lambda: frames[idx][0]))
    monkeypatch.setattr(oa, "_foreground_window_info", lambda: (
        "", "PathOfExileSteam.exe" if frames[idx][0] == 1 else "other.exe", 1))
    monkeypatch.setattr(oa, "_get_clipboard_seq", lambda: frames[idx][1])
    monkeypatch.setattr(oa, "_read_clipboard_text", lambda: reads.append(idx) or SPANISH)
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
