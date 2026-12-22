"""Comparison cards use only PoB2 results for the selected slot and damage source."""

import pytest

from app.item_compare import SlotOverrideError, character_impact_from_pob, compare_item_against_build


RING = """Item Class: Rings
Rarity: Rare
Test Band
Ruby Ring
--------
Item Level: 35
--------
+78 to maximum Life
+12% to Cold Resistance
"""


@pytest.fixture
def build():
    return {"variants": [{"items": [{"slot": "leftRing", "name": "Worn Ring", "modifiers": []}]}]}


@pytest.fixture
def calc():
    return {
        "ok": True,
        "base": {"CombinedDPS": 100, "Life": 400},
        "slots": [
            {"slot": "Ring 1", "equipped": "Worn Ring", "stats": {"CombinedDPS": 80, "Life": 400}},
            # The Lua worker omits 'equipped' for a compatible empty slot.
            {"slot": "Ring 2", "stats": {"CombinedDPS": 125, "Life": 450}},
        ],
    }


@pytest.mark.parametrize("override", ["rightRing", "Ring 2"])
def test_empty_ring_can_be_selected_without_inventing_an_equipped_item(build, calc, override):
    card = compare_item_against_build(RING, build, slot_override=override, pob_calc=calc)
    assert [s["slot"] for s in card["available_slots"]] == ["leftRing", "rightRing"]
    assert card["matched_slot"] == "rightRing" and card["equipped"] is None
    assert set(card["deltas"]) == {"character"}
    impact = card["deltas"]["character"]
    assert impact["pob_slot"] == "Ring 2"
    assert impact["dps_pct"] == 25 and impact["life_delta"] == 50
    assert card["verdict"] == "upgrade"
    assert "Worn Ring" not in card["summary"] and "+78" not in card["summary"]


def test_empty_slot_not_offered_without_confirmation_or_if_engine_failed(build, calc):
    calc["ok"] = False
    for engine in (None, calc):
        card = compare_item_against_build(RING, build, slot_override="rightRing", pob_calc=engine)
        assert [s["slot"] for s in card["available_slots"]] == ["leftRing"]
        assert card["matched_slot"] == "leftRing"
        assert "character" not in card["deltas"]


def test_default_prefers_equipped_slot_and_rejects_unrelated_engine_slots(build, calc):
    build["variants"][0]["items"][0]["slot"] = "rightRing"
    calc["slots"].append({"slot": "Helmet", "stats": {"CombinedDPS": 999}})
    card = compare_item_against_build(RING, build, pob_calc=calc)
    assert card["matched_slot"] == "rightRing"
    assert {s["slot"] for s in card["available_slots"]} == {"leftRing", "rightRing"}
    with pytest.raises(SlotOverrideError):
        compare_item_against_build(RING, build, slot_override="helmet", pob_calc=calc)


def test_no_equipment_or_calculation_still_inspects_without_deltas():
    card = compare_item_against_build(RING)
    assert card["equipped"] is None and not card["available_slots"]
    assert card["verdict"] == "inspect" and card["deltas"] == {}


def test_engine_slot_without_after_stats_never_uses_another_slots_numbers(build, calc):
    calc["slots"][1]["stats"] = {}
    card = compare_item_against_build(RING, build, "rightRing", calc)
    assert card["matched_slot"] == "rightRing" and card["verdict"] == "inspect"
    impact = card["deltas"]["character"]
    assert impact["dps_pct"] is None and impact["dps_after"] is None
    assert "life_delta" not in impact and "Life" not in card["summary"]


def test_minion_comparison_uses_minion_values_even_when_player_dps_goes_down(build, calc):
    calc["dps_stat"] = "MinionDPS"
    calc["base"].update(MinionDPS=200, TotalDPS=500)
    calc["slots"][1]["stats"].update(MinionDPS=240, TotalDPS=100)
    card = compare_item_against_build(RING, build, "rightRing", calc)
    impact = card["deltas"]["character"]
    assert impact["dps_label"] == "Minion DPS"
    assert impact["dps_pct"] == 20 and "Minion DPS" in card["summary"]


@pytest.mark.parametrize("before,after", [(None, None), (120, None), (None, 150)])
def test_missing_minion_values_never_use_player_dps(calc, before, after):
    calc["dps_stat"] = "MinionDPS"
    calc["base"].update(MinionDPS=before, TotalDPS=600)
    calc["slots"][1]["stats"].update(MinionDPS=after, TotalDPS=300)
    impact = character_impact_from_pob(calc, "rightRing")
    assert (impact["dps_before"], impact["dps_after"], impact["dps_pct"]) == (before, after, None)
    assert impact["life_delta"] == 50


def test_player_dps_retains_existing_fallback(calc):
    calc["dps_stat"] = "FullDPS"
    calc["base"]["TotalDPS"] = 100
    calc["slots"][1]["stats"]["TotalDPS"] = 125
    impact = character_impact_from_pob(calc, "rightRing")
    assert impact["dps_label"] == "Full DPS" and impact["dps_pct"] == 25
