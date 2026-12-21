"""Synthetic Path of Building responses only. No account, game or network access."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from app import pob_snapshot as snapshots
from app.pob_snapshot import SnapshotError, character_identity, parse_snapshot, read_snapshot


@pytest.fixture
def payload():
    return {
        "account": {"name": "private account"},
        "character": {
            "id": "private character id", "name": "Example", "class": "Ranger",
            "league": "Example League", "realm": "poe2", "level": 45, "experience": 500,
            "zone": "Village", "metadata": {"version": "private metadata"},
            "equipment": [{
                "inventoryId": "Weapon", "typeLine": "Bow", "id": "private item id",
                "explicitMods": [{"description": "+10 to Dexterity", "note": "private note"}],
                "mods": {"explicit": [{"id": "DexMod", "stats": {"dex": 10}}]},
                "socketedItems": [{"baseType": "Rune", "socket": 0}],
            }],
            "skills": [{
                "typeLine": "Spark", "properties": [{"name": "Level", "values": [["8", 0]]}],
                "socketedItems": [{"typeLine": "Arcane Tempo", "support": True, "icon": "private url"}],
            }],
            "jewels": [{"typeLine": "Ruby", "inventoryId": "PassiveJewels", "x": 1}],
            "passives": {
                "hashes": [11, 12], "specialisations": {"set1": [42], "set2": []},
                "skill_overrides": {"11": {"name": "Strength"}}, "quest_stats": ["reward"],
            },
        },
    }


def test_disk_and_memory_return_same_minimal_detached_character(tmp_path, payload):
    path = tmp_path / "response.json"
    path.write_text(json.dumps(payload), encoding="utf-8-sig")
    snapshot = read_snapshot(path)
    assert snapshot == parse_snapshot(payload, path.stat().st_mtime)
    assert snapshot.name == "Example" and snapshot.league == "Example League"
    assert set(snapshot.character) == {"class", "level", "equipment", "skills", "passives", "jewels"}
    assert "private" not in json.dumps(snapshot.character)
    assert "private" not in repr(snapshot) and "Example" not in repr(snapshot)
    assert snapshot.character["equipment"][0]["mods"]["explicit"][0]["id"] == "DexMod"
    assert snapshot.character["skills"][0]["properties"][0]["values"] == [["8", 0]]
    payload["character"]["skills"].clear()
    assert snapshot.character["skills"]


def test_support_swap_changes_fingerprint_at_same_level_zone_and_timestamp(payload):
    previous = parse_snapshot(payload, 123)
    payload["character"]["skills"][0]["socketedItems"][0]["typeLine"] = "Acceleration"
    updated = parse_snapshot(payload, 123)
    assert previous.identity == updated.identity
    assert previous.fingerprint != updated.fingerprint


@pytest.mark.parametrize("change", [
    lambda c: c.update(level=46),
    lambda c: c["equipment"][0]["mods"]["explicit"][0]["stats"].update(dex=11),
    lambda c: c["equipment"][0]["socketedItems"].clear(),
    lambda c: c["skills"][0]["properties"][0].update(values=[["9", 0]]),
    lambda c: c["jewels"][0].update(x=2),
    lambda c: c["passives"]["hashes"].append(13),
    lambda c: c["passives"]["specialisations"].update(set1=[], set2=[42]),
    lambda c: c["passives"]["skill_overrides"]["11"].update(name="Dexterity"),
    lambda c: c["passives"]["quest_stats"].append("another reward"),
])
def test_semantic_build_changes_are_detected(payload, change):
    first = parse_snapshot(payload, 1)
    change(payload["character"])
    assert first.fingerprint != parse_snapshot(payload, 1).fingerprint


def test_progress_response_order_and_api_metadata_do_not_trigger_import(payload):
    char = payload["character"]
    char["equipment"].append({"inventoryId": "Helm", "typeLine": "Helmet"})
    char["passives"]["specialisations"]["set1"].append(43)
    first = parse_snapshot(payload, 1)
    char.update(name="Renamed", zone="Town", experience=999)
    char["equipment"][0].update(id="another item id", icon="changed")
    char["equipment"].reverse()
    char["passives"]["hashes"].reverse()
    char["passives"]["specialisations"]["set1"].reverse()
    next_snapshot = parse_snapshot(json.loads(json.dumps(payload, sort_keys=True)), 99)
    assert next_snapshot.identity == first.identity and next_snapshot.fingerprint == first.fingerprint
    entry = {k: char[k] for k in ("realm", "league", "id")}
    assert character_identity(entry) == first.identity
    for key in entry:
        assert character_identity({**entry, key: "other"}) != first.identity


@pytest.mark.parametrize("contents,code", [
    ("", "partial"), ('{"character":', "partial"), ('{"character":{"name":"private', "partial"),
    ('{"character":{"name":"private"}}', "partial"), ("[]", "list"), ('{"characters":[]}', "list"),
    ('{"error":"private"}', "invalid"), ("not JSON", "invalid"), ("null", "invalid"),
])
def test_list_truncated_and_unrelated_responses_are_rejected(tmp_path, contents, code):
    path = tmp_path / "private-response.json"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(SnapshotError) as error:
        read_snapshot(path)
    assert error.value.code == code
    assert "private" not in repr(error.value)


def test_missing_or_malformed_build_parts(payload):
    for key in ("equipment", "skills", "passives", "jewels", "id", "level"):
        partial = deepcopy(payload)
        del partial["character"][key]
        with pytest.raises(SnapshotError, match="partial"):
            parse_snapshot(partial, 1)
    for bad in ({"level": True}, {"skills": [1]}, {"passives": {"hashes": ["oops"]}}):
        with pytest.raises(SnapshotError, match="invalid"):
            parse_snapshot({"character": {**payload["character"], **bad}}, 1)


def test_rewrite_during_read_rejected_then_next_stable_read_succeeds(tmp_path, payload, monkeypatch):
    path = tmp_path / "response.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    original = Path.lstat
    calls = 0

    def rewrite_before_second_stat(self):
        nonlocal calls
        if self == path:
            calls += 1
            if calls == 2:
                payload["character"].update(level=46)
                path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return original(self)

    monkeypatch.setattr(Path, "lstat", rewrite_before_second_stat)
    with pytest.raises(SnapshotError, match="unstable"):
        read_snapshot(path)
    assert read_snapshot(path).character["level"] == 46


def test_missing_directory_and_oversized_file(tmp_path, monkeypatch):
    path = tmp_path / "response.json"
    with pytest.raises(SnapshotError, match="missing"):
        read_snapshot(path)
    with pytest.raises(SnapshotError, match="invalid"):
        read_snapshot(tmp_path)
    monkeypatch.setattr(snapshots, "_MAX_BYTES", 3)
    path.write_bytes(b"1234")
    with pytest.raises(SnapshotError, match="too_large"):
        read_snapshot(path)
