import asyncio

import pytest

from app import inventory_advice as ia
from app.client_log import parse_client_log_line
from app.inventory_marks import Advice, Marks, combine
from app.item_parser import parse_single_item
from app.item_translate import translate_item_offline

TEXT = """Clase de objeto: Anillos
Rareza: Raro
Prueba de anillo
Anillo de rubí
--------
Requiere: Nivel 20
--------
Nivel de objeto: 48
--------
+25% a la resistencia al fuego (implícito)
--------
+63 a la vida máxima
+31% a la resistencia al rayo
+14 a la destreza
+18 a la inteligencia"""
EN = translate_item_offline(TEXT)["text"]
ITEM = parse_single_item(EN)
PROFILE = {"level": 52, "league": "test", "file": "char.xml", "session": "sid",
           "account": "Player-1234", "name": "Witch", "snapshot": "copy.xml"}
BUILD = {"level": "52", "local_file": "char.xml", "pob_xml_path": "copy.xml",
         "variants": [{"items": [{"slot": "leftRing", "name": "A"}, {"slot": "rightRing", "name": "B"}]}]}
BASE = {"Life": 652, "EnergyShield": 512, "Spirit": 223, "FireResist": 73,
        "LightningResist": 54, "ColdResist": 75, "ChaosResist": 43, "MinionDPS": 70}


@pytest.fixture(autouse=True)
def enable_mocks(monkeypatch):
    monkeypatch.setattr(ia.trade_price, "price_check_enabled", lambda: True)
    monkeypatch.setattr(ia, "_read", lambda _: {"inventory_profile": PROFILE})


def calc(*swaps):
    return {"ok": True, "base": BASE, "slots": [
        {"slot": f"Ring {i+1}", "stats": {**BASE, **changes}, "equipped": "AB"[i]}
        for i, changes in enumerate(swaps)]}


def test_best_slot_accounts_for_actual_capped_resists():
    out = ia.assess(TEXT, EN, BUILD, calc({"Life": 706, "ChaosResist": 36},
                                         {"Life": 690, "LightningResist": 70}), PROFILE)
    assert out["code"] == "G" and out["market"]
    assert "Anillo 2" in out["reason"] and "+16 rayo" in out["reason"]


@pytest.mark.parametrize("changes,code", [
    ({"Life": 710, "Spirit": 209}, "?"), ({"Life": 720, "FireResist": 72}, "?"),
    ({"Life": 760, "ReqInt": 86, "Int": 80}, "?"), ({"MinionDPS": 76}, "G"),
    ({"ColdResistTotal": 128}, "?"), ({"Life": 689, "MinionDPS": 62}, "?"),
    ({"Life": 700, "EnergyShield": 360}, "?"),
])
def test_character_impact(changes, code):
    assert ia.assess(TEXT, EN, BUILD, calc(changes), PROFILE)["code"] == code


def test_unknown_data_never_guesses_upgrade():
    good = calc({"Life": 710})
    assert ia.assess(TEXT, EN, BUILD, good, {})["code"] == "?"
    assert ia.assess(TEXT, EN, BUILD, {**good, "unsupported": ["mod"]}, PROFILE)["code"] == "?"
    assert ia.assess(TEXT, EN, BUILD, None, PROFILE)["code"] == "?"
    assert not ia.assess(TEXT, None, BUILD, good, PROFILE)["market"]
    assert not ia.assess(TEXT + "\n--------\nSin identificar", EN, BUILD, good, PROFILE)["market"]
    assert ia.assess(TEXT, EN.replace("Level 20", "Level 67"), BUILD, good, PROFILE)["code"] == "?"


def test_stale_snapshot_blocks_disposal():
    boots = EN.replace("Rings", "Boots").replace("Ruby Ring", "Iron Greaves").replace(
        "+63 to maximum Life", "+10 to maximum Life").replace("+31%", "+3%").replace("+25%", "+3%")
    build = {"level": 52, "variants": [{"items": [{"slot": "boots", "name": "Boots"}]}]}
    result = calc({"Life": 610})
    result["slots"][0]["slot"] = "Boots"
    assert ia.assess(boots, boots, build, result, PROFILE)["code"] == "D"
    result = ia.assess(boots, boots, {**build, "level": 51}, result, PROFILE)
    assert result["code"] == "?" and "51*" in result["reason"]


def test_linked_profile_without_a_private_save_path(monkeypatch):
    linked = {"url": "pob2://linked/character"}
    profile = {"session": "sid", "name": "Witch", "league": "test", "decisive": True}
    monkeypatch.setattr(ia, "_read", lambda _: {"inventory_profile": profile})
    link = {**profile, "identity": "character"}
    def read(**changes):
        return ia.profile_for(linked, {}, session_id="sid", get_link=lambda _: {**link, **changes})
    assert read()["decisive"]
    assert not read(name="Other")
    assert not read(league="Other")
    assert not read(identity="Other")
    assert not ia.profile_for(linked, {}, session_id="other", get_link=lambda _: link)
    assert not ia.can_refresh(profile, linked, "sid")


def test_scope_and_refresh_guards():
    assert ia.profile_for(BUILD, {})["league"] == "test"
    assert not ia.profile_for(BUILD, {"character_name": "Other"})
    assert not ia.profile_for({**BUILD, "local_file": "other.xml"}, {})
    assert ia.can_refresh(PROFILE, BUILD, "sid")
    assert not ia.can_refresh(PROFILE, BUILD, "different")
    assert not ia.can_refresh(PROFILE, {**BUILD, "local_changes": [1]}, "sid")
    assert not ia.can_refresh(PROFILE, {**BUILD, "pob_xml_path": "edited.xml"}, "sid")


def test_spanish_level_up_detects_outdated_import():
    event = parse_client_log_line("2026/12/21 21:09:16 569186578 [INFO Client 7440] : Witch (Infernalista) es ahora nivel 53")
    assert ia.profile_for(BUILD, event)["level"] == 53


def test_resource_instructions_do_not_require_cli():
    raw = "Clase de objeto: Objetos monetarios apilables\nRareza: Objetos monetarios\nOrbe de caos\n--------\nInstrucciones sin traducir"
    assert ia.quick_advice(raw, BUILD, PROFILE)["code"] == "G"
    assert ia.quick_advice(TEXT, BUILD, PROFILE) is None


def test_normal_flask_vs_matching_pob_base(monkeypatch):
    monkeypatch.setattr(ia, "flask_bases", lambda: {
        "Gargantuan Life Flask": ("life", 710, 5, 10, 75),
        "Transcendent Life Flask": ("life", 840, 4, 10, 75),
    })
    raw = """Clase de objeto: Frascos de vida
Rareza: Normal
Frasco de vida gigantesco
--------
Recupera 710 de vida en 5 segundos
Consume 10 de 75 cargas cuando lo usas
Actualmente tiene 0 cargas
--------
Requiere: Nivel 40
--------
Nivel de objeto: 49
--------
Haz clic derecho para beber. Solo puede mantener sus cargas mientras está en el cinturón. Se rellena a medida que matas monstruos."""
    build = {"level": "52", "variants": [{"items": [
        {"slot": "flask2", "name": "Hearty Transcendent Life Flask of the Practitioner",
         "modifiers": ["54% increased Recovery rate", "19% reduced Charges per use"]}]}]}
    verdict = ia.quick_advice(raw, build, PROFILE)
    assert verdict["code"] == "V" and verdict["slot"] == "flask2"
    assert "710" in verdict["reason"] and "840" in verdict["reason"]
    assert ia.quick_advice(raw + "\nCalidad: +5%", build, PROFILE)["code"] == "?"
    assert ia.quick_advice(raw, build, {**PROFILE, "level": 53})["code"] == "?"
    assert ia.quick_advice(raw.replace("Normal", "Mágico"), build, PROFILE) is None


def test_minimal_market_queries():
    spec = ia.trade_spec(ITEM, "test")
    assert spec["league"] == "test" and spec["base_type"] == "Ruby Ring"
    assert "name" not in spec and "item_name" not in spec
    assert "+31% to Lightning Resistance" in spec["stats"]
    assert len(spec["stats"]) == 3 and not any("implicit" in m for m in spec["stats"])
    assert not ia.trade_spec(ITEM, "")
    assert not ia.trade_spec({**ITEM, "mods": ["+4 to Intelligence"]}, "test")
    unique = {**ITEM, "rarity": "Unique", "name": "Example"}
    assert ia.trade_spec(unique, "test")["item_name"] == "Example"


@pytest.mark.parametrize("currency,median,change,code", [
    ("exalted", 5, {}, "P"), ("exalted", 4, {}, "D"), ("divine", 1, {}, "P"),
    ("regal", 1, {}, "?"),
    ("chaos", 8, {"warnings": ["ambiguous"]}, "?"), ("unknown", 80, {}, "?"),
    ("chaos", 9, {"league": "other"}, "?"), ("chaos", 4, {"error": "rate_limited"}, "?"),
    ("exalted", 3, {"reliability": {"partial": True}}, "?"),
])
def test_market_can_protect_but_not_overrule_upgrade(monkeypatch, currency, median, change, code):
    async def price(spec):
        return {"league": spec["league"], "price": {"currency": currency, "median": median, "listings": 10},
                "reliability": {"partial": False, "mixed_currency": False, "low_confidence": False}, **change}
    monkeypatch.setattr(ia.trade_price, "price_check", price)
    quote = asyncio.run(ia.quote(ITEM, "test"))
    if currency == "regal":
        assert "1 regio" in quote["label"] and "valuable" not in quote
    assert combine(Advice("D", "no upgrade"), quote).code == code
    assert combine(Advice("G", "upgrade"), quote).code == "G"


def test_late_replies_do_not_restore_or_replace_marks():
    m = Marks()
    first, second = Advice("?", "pending"), Advice("?", "pending")
    m.put((1, 1), first)
    m.put((1, 1), second)
    assert not m.resolve((1, 1), first, Advice("P", "old"))
    m.command("hide")
    assert m.resolve((1, 1), second, first) and not m.shown
    m.command("clear")
    assert not m.resolve((1, 1), first, second)
    assert not m.cells


def test_clear_loss_on_jewellery_is_not_a_pending_or_disposal_mark():
    result = ia.assess(TEXT, EN, BUILD, calc({"Life": 600}), PROFILE)
    assert result["code"] == "M"
    advice = Advice(result["code"], result["reason"])
    final = combine(advice, {"label": "≈1 ex · 19 ofertas", "valuable": False})
    assert final.code == "M" and final.market_label == "≈1 ex · 19 ofertas"
    assert "-52 vida" in final.reason
    assert combine(advice, {"valuable": True}).code == "P"
    assert ia.assess(TEXT, EN, BUILD, calc({"Life": 600}), {**PROFILE, "level": 54})["code"] == "?"


DIRECT = {**PROFILE, "decisive": True}


@pytest.mark.parametrize("swaps,expected", [
    ({"Life": 1052, "FireResist": 72}, "G"),
    ({"Life": 1052, "FireResist": 59}, "D"),
    ({"Life": 710, "Spirit": 193}, "D"),
    ({"Life": 780, "ReqDex": 89, "Dex": 80}, "D"),
    ({"Life": 652}, "D"),
    ({"Life": 620, "LightningResist": 75}, "G"),
])
def test_direct_profile_decides_tradeoffs(swaps, expected):
    result = ia.assess(TEXT, EN, BUILD, calc(swaps), DIRECT)
    assert result["code"] == expected
    mark = Advice(expected, result["reason"], decisive=result["decisive"])
    assert combine(mark, {"label": "sin ofertas fiables"}).code == expected
    assert combine(mark, {"valuable": True}).code == ("P" if expected == "D" else "G")


def test_direct_partial_translation_and_unidentified():
    raw = ("Clase de objeto: Dagas\nRareza: Mágico\nDaga de quite\n--------\n"
           "Calidad: +8% (augmented)\n--------\nNivel de objeto: 54\n--------\nTexto desconocido")
    result = ia.assess(raw, None, BUILD, None, DIRECT)
    assert result["code"] == "?" and not result["market"]
    assert ia.assess(raw.replace("+8%", "+0%"), None, BUILD, None, DIRECT)["code"] == "?"
    assert ia.assess(raw.replace("Mágico", "Único"), None, BUILD, None, DIRECT)["code"] == "?"
    assert ia.assess(raw + "\n--------\nSin identificar", None, BUILD, None, DIRECT)["code"] == "?"
    assert ia.assess(raw, None, BUILD, None, PROFILE)["code"] == "?"
    assert ia.assess("unknown", None, BUILD, None, DIRECT)["code"] == "?"


def test_direct_price_disabled_still_chooses_action(monkeypatch):
    monkeypatch.setattr(ia.trade_price, "price_check_enabled", lambda: False)
    result = ia.assess(TEXT, EN, BUILD, calc({"Life": 600}), DIRECT)
    assert result["decisive"] and result["code"] == "D" and not result["market"]
    result = ia.assess(TEXT, EN, BUILD, calc({"Life": 600}, {"Life": 720}), DIRECT)
    assert result["code"] == "G" and result["slot"] == "rightRing"


def test_direct_charms_and_flasks(monkeypatch):
    raw = "Item Class: Charms\nRarity: Magic\nGrounding Charm\n--------\nItem Level: 35"
    assert ia.quick_advice(raw, BUILD, DIRECT)["code"] == "V"
    assert ia.quick_advice(raw + "\nQuality: +10%", BUILD, DIRECT)["code"] == "R"
    assert ia.quick_advice(raw.replace("Magic", "Unique"), BUILD, DIRECT) is None
    monkeypatch.setattr(ia, "flask_bases", lambda: {"A Life Flask": ("life", 250, 4, 10, 75),
                                                  "B Life Flask": ("life", 350, 4, 10, 75)})
    build = {"level": "52", "variants": [{"items": [{"slot": "flask1", "name": "A Life Flask"}]}]}
    text = "Item Class: Life Flasks\nRarity: Magic\nB Life Flask of Test\n--------\nItem Level: 35"
    assert ia.quick_advice(text, build, DIRECT)["code"] == "G"


def test_rapid_copies_publish_one_card_but_price_each_cell(monkeypatch):
    import overlay_app as oa
    c = oa.OverlayController(1)
    c._marks_enabled = True
    c._mode = "drawer"
    c._session_id = "sid"
    marks, grid = Marks(), oa.Grid(0, 0, 842, 351)
    for x in (10, 90):
        assert c._copied_item(TEXT, grid, (x, 20), marks)
    assert all(v.code == "…" for v in marks.cells.values())
    requests = []

    def post(url, payload, timeout):
        assert payload["session_id"] == "sid"
        requests.append(payload)
        if len(requests) in (2, 4):
            c._stop_event.set()
        if url.endswith("/inventory-price"):
            return {"valuable": True, "label": "6 ex"}
        return {"session_id": "sid", "advice": {"code": "?", "market": True, "reason": "PoB"}}

    monkeypatch.setattr(oa, "_http_post_json", post)
    c._clipboard_compare_loop()
    assert [r["background"] for r in requests] == [True, False]
    while not c._mark_results.empty():
        assert marks.resolve(*c._mark_results.get())
    assert all(v.code == "…" and v.market_label == "Buscando precio" for v in marks.cells.values())
    c._stop_event.clear()
    c._price_loop()
    while not c._mark_results.empty():
        assert marks.resolve(*c._mark_results.get())
    assert [a.code for a in marks.cells.values()] == ["P", "P"]
