from types import SimpleNamespace

import pytest

import overlay_app as oa
from app.inventory_craft import options, suggest
from app.inventory_marks import Advice, Grid, Marks, combine


@pytest.mark.skipif(not oa.IS_WINDOWS, reason="Windows GDI")
def test_stash_geometry_and_active_tab():
    from app.inventory_win32 import api, detect_stash_tab, stash_grid, slot_empty
    g = stash_grid(Grid.from_client(0, 0, 3440, 1440))
    assert g.cell(22, 167) == (0, 0)
    assert g.cell(861, 1006) == (11, 11)
    assert g.cell(862, 1006) is None
    assert g.rect((11, 11)) == (770, 770, 840, 840)
    assert stash_grid(Grid.from_client(0, 0, 1920, 1080)) is None
    assert stash_grid(Grid.from_client(0, 0, 2560, 1440)) is None
    assert stash_grid(Grid.from_client(0, 0, 3840, 1440)) is None
    assert stash_grid(Grid.from_client(-3440, 80, 3440, 1440)).cell(-3418, 247) == (0, 0)
    for selected in (1, 2, 3, 4, None):
        def pixel(x, y):
            if y == g.y - 3:
                return api.RGB(92, 76, 47)
            n = round((x-g.x-540)/80)+1
            return api.RGB(81, 67, 41) if n == selected else api.RGB(41, 31, 16)
        assert detect_stash_tab(g, pixel) == selected
    assert detect_stash_tab(g, lambda x, y: api.RGB(81, 67, 41)) is None
    levels = iter((8, 9, 7, 0, 9, 13))
    assert slot_empty(g, (5, 10), lambda x, y: next(levels)*0x10101)
    assert not slot_empty(g, (5, 10), lambda x, y: api.RGB(2, 2, 28))


def test_same_coordinate_in_pack_and_tabs_separates_late_results():
    controller = oa.OverlayController(1)
    controller._marks_enabled = True
    pages = [Marks(tab=n) for n in range(5)]
    for page in pages:
        grid = Grid(0, 0, 840, 840, 12) if page.tab else Grid(0, 0, 842, 351)
        assert controller._copied_item(MAGIC, grid, (33, 25), page)
    pending = pages[3].cells[0, 0]
    price = combine(Advice("C", "Simulación"), {"valuable": True, "label": "6 ex"})
    assert price.code == "C" and price.market_label == "6 ex"
    assert next(p for p in pages if p.resolve((0, 0), pending, price)) is pages[3]
    assert [p.cells[0, 0].code for p in pages] == ["…", "…", "…", "C", "…"]
    pages[3].observe_empty({(0, 0)})
    pages[3].observe_empty({(0, 0)})
    assert not pages[3].cells and pages[4].cells


@pytest.mark.skipif(not oa.IS_WINDOWS, reason="Native inventory worker")
def test_stash_copy_switch_and_return_while_price_is_pending(monkeypatch):
    from app import inventory_win32 as win
    c = oa.OverlayController(1)
    c._visible = c._marks_enabled = c._auto_compare_clipboard = True
    # Selected tab, copy, sequence. None represents a closed or special tab.
    frames = [(1, False, 0), (1, True, 1), (2, False, 1), (2, True, 2),
              (None, False, 2), (1, False, 2), (2, False, 2)]
    i = 0
    seen = []

    class Layer:
        def __init__(self, marks):
            self.marks = marks

        def update(self, area, dirty):
            if self.marks.tab:
                seen.append((self.marks.tab, self.marks.cells[0, 0].code) if area else None)

        def close(self):
            pass

    def wait(delay):
        nonlocal i
        if i == 3:
            _, _, marks, cell, pending = c._clip_compare_queue.get_nowait()
            assert marks.tab == 1
            c._mark_results.put((cell, pending, Advice("C", "craft")))
        i += 1
        if delay >= 0.1 or i == len(frames):
            c._stop_event.set()

    monkeypatch.setattr(c._stop_event, "wait", wait)
    monkeypatch.setattr(oa, "time", SimpleNamespace(monotonic=lambda: 1+i))
    monkeypatch.setattr(oa, "_user32", SimpleNamespace(
        GetForegroundWindow=lambda: 1, GetAsyncKeyState=lambda vk: 0x8000 if frames[i][1] else 0,
        IsClipboardFormatAvailable=lambda fmt: True))
    monkeypatch.setattr(oa, "_window_info", lambda hwnd: ("", "PathOfExileSteam.exe", 1))
    monkeypatch.setattr(oa, "_get_clipboard_seq", lambda: frames[i][2])
    monkeypatch.setattr(oa, "_read_clipboard_text", lambda **kw: MAGIC)
    monkeypatch.setattr(win, "InventoryWindow", Layer)
    monkeypatch.setattr(win, "physical_coordinates", lambda: None)
    monkeypatch.setattr(win, "client_grid", lambda hwnd: Grid.from_client(0, 0, 3440, 1440))
    monkeypatch.setattr(win, "stash_tab", lambda grid: frames[i][0])
    monkeypatch.setattr(win, "empty_slots", lambda grid, cells: set())
    monkeypatch.setattr(win, "api", SimpleNamespace(GetCursorPos=lambda: (45, 205)))
    monkeypatch.setattr(win, "down", lambda vk: frames[i][1] and vk in (0x11, ord("C")))
    c._inventory_loop()
    assert seen == [(1, "…"), None, (2, "…"), None, (1, "C"), (2, "…")]


MAGIC = """Item Class: Rings
Rarity: Magic
Stout Amethyst Ring
--------
Item Level: 55
--------
+12% to Chaos Resistance (implicit)
--------
+63 to maximum Life"""


def affix(group, kind, line, sample, level=30):
    return dict(group=group, type=kind, lines=[line], sample=sample, level=level)


LIFE = affix("life", "Prefix", "+(60-79) to maximum Life", "+70 to maximum Life")
INT = affix("int", "Suffix", "+(24-28) to Intelligence", "+26 to Intelligence")
RES = affix("light", "Suffix", "+(26-30)% to Lightning Resistance", "+28% to Lightning Resistance")
ES = affix("es", "Prefix", "+(30-40) to maximum Energy Shield", "+35 to maximum Energy Shield")
POOL = dict(base="Amethyst Ring", level=55, explicits=["+63 to maximum Life"], mods=[LIFE, INT, RES, ES])


def test_affix_limits_level_and_promotion():
    rolls = list(options(POOL, "Magic", 55, 55))
    assert len(rolls) == 2 and all(r["orb"] == "de aumento" and r["affix"] == "sufijo" for r in rolls)
    dual = dict(POOL, explicits=POOL["explicits"]+[INT["sample"]])
    assert {r["orb"] for r in options(dual, "Magic", 55, 55)} == {"regio"}
    assert {r["line"] for r in options(dual, "Rare", 55, 55)} == {RES["sample"], ES["sample"]}
    assert not list(options(dict(POOL, explicits=["+9 to Unknown"]), "Rare", 55, 55))
    assert not list(options(dict(POOL, mods=[LIFE, dict(INT, level=65)]), "Magic", 55, 55))
    assert not list(options(dict(POOL, mods=[LIFE, dict(INT, level=80)]), "Magic", 55, 81))
    assert not list(options(dict(POOL, mods=[LIFE, INT, dict(LIFE, group="ambiguous")]), "Magic", 55, 55))


def test_only_mark_when_the_new_affix_would_improve_the_actual_build():
    base = dict(Life=700, EnergyShield=600, Spirit=223, FireResist=75, ColdResist=75,
                LightningResist=75, ChaosResist=43, TotalEHP=4000)
    def calc(ehp):
        return dict(ok=True, base=base, slots=[dict(slot="Ring 1", equipped="Old",
                    stats=dict(base, TotalEHP=ehp))])
    engine = SimpleNamespace(
        craft_pool=lambda xml, txt: POOL if txt == MAGIC else dict(POOL, explicits=POOL["explicits"]+[txt.splitlines()[-1]]),
        compare_item=lambda xml, txt: calc(4400 if txt.endswith(INT["sample"]) else 4000))
    build = dict(level=55, variants=[dict(items=[dict(slot="leftRing", name="Old")])])
    profile = dict(level=55, decisive=True)
    def run(txt=MAGIC):
        return suggest(engine, "xml", txt, build, calc(3600), profile, dict(code="V", slot="leftRing"))
    assert run()["ehp"] == 10 and run()["target"] == "+26 inteligencia"
    for flag in ("Corrupted", "Mirrored", "Unidentified", "Sanctified"):
        assert not run(MAGIC+"\n--------\n"+flag)
    engine.compare_item = lambda xml, txt: calc(3900)
    assert not run()
