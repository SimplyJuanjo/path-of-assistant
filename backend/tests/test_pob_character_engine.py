"""PoB2 character conversion with synthetic input only, never a user's saved build."""

import xml.etree.ElementTree as ET

import pytest

from app.pob_engine import EngineUnavailable, PobEngine, PobEngineError


def _character():
    return {
        "id": "test-private-id",
        "name": "test-private-name",
        "league": "test-private-league",
        "class": "Ranger",
        "level": 4,
        "passives": {"hashes": []},
        "equipment": [],
        "skills": [],
        "jewels": [],
    }


def test_missing_engine_and_partial_characters_are_explicit(monkeypatch):
    engine = PobEngine()
    monkeypatch.setattr(engine, "available", lambda: False)
    with pytest.raises(EngineUnavailable):
        engine.import_character(_character())
    for bad in ({"level": True}, {"passives": {}}, {"skills": None}, {"class": ""}):
        with pytest.raises(PobEngineError, match="incomplete"):
            engine.import_character({**_character(), **bad})


@pytest.mark.parametrize("succeeds", [True, False])
def test_import_excludes_identity_and_invalidates_loaded_build(monkeypatch, succeeds):
    engine = PobEngine()
    engine._loaded_key = "previous"
    monkeypatch.setattr(engine, "available", lambda: True)
    monkeypatch.setattr(engine, "_ensure_started", lambda: None)
    xml = "<PathOfBuilding2><Build/></PathOfBuilding2>"

    def request(payload, timeout):
        assert engine._loaded_key is None
        assert payload["op"] == "import_character"
        assert set(payload["character"]) == {"class", "level", "passives", "equipment", "skills", "jewels"}
        if succeeds:
            return {"ok": True, "xml": xml}
        return {"ok": False, "error": "test-private-name"}

    monkeypatch.setattr(engine, "_request", request)
    if succeeds:
        assert engine.import_character(_character()) == xml
    else:
        with pytest.raises(PobEngineError) as error:
            engine.import_character(_character())
        assert "test-private-name" not in str(error.value)
    assert engine._loaded_key is None


def test_real_import_keeps_both_rings_and_support_then_starts_clean():
    engine = PobEngine()
    if not engine.available():
        pytest.skip("Path of Building 2 with LuaJIT is not installed")
    character = _character()
    character["equipment"] = [
        {"name": "", "typeLine": "Iron Ring", "frameType": 0, "ilvl": 2, "inventoryId": slot}
        for slot in ("Ring", "Ring2")
    ]
    level = [{"name": "Level", "values": [["1", 0]]}]
    character["skills"] = [{
        "typeLine": "Lightning Arrow",
        "properties": level,
        "socketedItems": [{"typeLine": "Rapid Attacks I", "support": True, "properties": level}],
    }]
    try:
        xml = engine.import_character(character)
        assert "test-private" not in xml
        assert "Unique ID:" not in xml
        root = ET.fromstring(xml)
        assert root.find("Build").get("level") == "4"
        assert root.find("Build/PlayerStat") is not None
        assert len(root.findall("Items/Item")) == 2
        equipped = {slot.get("name"): slot.get("itemId") for slot in root.findall(".//Slot")}
        assert equipped["Ring 1"] != equipped["Ring 2"]
        group = root.find(".//Skill")
        assert [gem.get("nameSpec") for gem in group.findall("Gem")] == ["Lightning Arrow", "Rapid Attacks I"]
        character["skills"][0]["socketedItems"][0]["typeLine"] = "test-private-unknown-gem"
        with pytest.raises(PobEngineError, match="could not import") as error:
            engine.import_character(character)
        assert "test-private" not in str(error.value)
        clean = ET.fromstring(engine.import_character(_character()))
        assert clean.find("Items/Item") is None
        assert clean.find(".//Gem") is None
    finally:
        engine.shutdown()
