"""A changing response, not a zone transition or an XML save, drives the refresh."""
import asyncio
import copy
import json
import os
import time
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

import app.main as main
from app import pob_auto as auto
from app.agent import _format_compact_build
from app.config import Settings
from app.pob_engine import PobEngine
from app.pob_parser import cache_build_xml
from app.poe_character_api import CharacterAPIError
from app.sessions import SessionStore
from app.tools.overlay_context import _build

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _payload(support="Rapid Attacks I", **changes):
    level = [{"name": "Level", "values": [["1", 0]]}]
    return {"character": {
        "id": "test-character", "class": "Ranger", "name": "Test", "level": 4,
        "league": "Fixture", "realm": "poe2", "equipment": [], "jewels": [],
        "passives": {"hashes": []}, "skills": [{
            "typeLine": "Lightning Arrow", "properties": level,
            "socketedItems": [{"typeLine": support, "support": True, "properties": level}],
        }], **changes,
    }}


def _write(path, payload):
    old = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(json.dumps(payload), encoding="utf-8")
    stamp = max(old + 1000000, time.time_ns())
    os.utime(path, ns=(stamp, stamp))


def _fake_build(snap):
    return {
        "url": "pob2://linked/" + snap.identity, "level": str(snap.character["level"]),
        "class_name": "Ranger", "variants": [{"items": [], "skills": [
            {"name": s["typeLine"], "supports": [{"name": g["typeLine"]} for g in s["socketedItems"]]}
            for s in snap.character["skills"]
        ]}],
    }


@pytest.fixture
def sync(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.db")
    path = tmp_path / "poe_api_response.json"
    _write(path, _payload())
    api = Mock(configured=False, authorized=False, last_error=None, close=AsyncMock(), fetch=AsyncMock())
    api.authorize = AsyncMock()
    service = auto.CharacterSync(store, asyncio.Lock(), main._character_memory_from_build, Mock(),
                                 convert=Mock(side_effect=_fake_build), path=lambda: path, api=api)
    monkeypatch.setattr(main, "character_sync", service)
    monkeypatch.setattr(main, "session_store", store)
    return service


async def _link(sync):
    sid = sync.store.create_session(title="Solo", character_memory={"notes": "keep"})["id"]
    await sync.link(sid, (await sync.status(sid))["candidate"]["identity"])
    await sync.tick()
    return sid


@pytest.fixture
def local_responses(sync, tmp_path, monkeypatch):
    standard = sync.path()
    extra = tmp_path / "second PoB2" / "src"
    extra.mkdir(parents=True)
    monkeypatch.setenv("POB2_AUTO_RESPONSE_DIR", str(extra))
    settings = Settings(_env_file=None)
    monkeypatch.setattr(auto, "get_settings", lambda: settings)
    monkeypatch.setattr(auto, "find_pob2_install", lambda: standard.parent)
    sync.path = auto.response_path
    return standard, extra / "poe_character_snapshot.json"


def test_optional_response_requires_config_and_prefers_standard_on_tie(local_responses, monkeypatch):
    standard, snapshot = local_responses
    assert auto.response_path() == standard
    _write(snapshot, _payload(level=5))
    os.utime(standard, (100, 100))
    os.utime(snapshot, (100, 100))
    assert auto.response_path() == standard
    os.utime(snapshot, (200, 200))
    assert auto.response_path() == snapshot
    with monkeypatch.context() as disabled:
        disabled.setattr(auto.get_settings(), "pob2_auto_response_dir", "")
        disabled.chdir(snapshot.parent)
        assert auto.response_path() == standard
    standard.unlink()
    assert auto.response_path() == snapshot
    monkeypatch.setattr(auto, "find_pob2_install", lambda: None)
    assert auto.response_path() == snapshot


async def test_optional_response_switches_during_poll_and_keeps_identity(sync, local_responses):
    standard, snapshot = local_responses
    os.utime(standard, (100, 100))
    sid = await _link(sync)
    _write(snapshot, _payload(level=5))
    os.utime(snapshot, (200, 200))
    await sync.tick()
    await sync.tick()
    assert sync.publish.call_count == 2
    assert sync.store.pob_link(sid)["snapshot_at"] == 200
    status = await sync.status(sid)
    assert status["source"] == "pob_auto" and "Auto-refresh" in status["message"]
    assert sync.store.pob_link(sid)["build"]["level"] == "5"
    _write(standard, _payload(level=6))
    os.utime(standard, (300, 300))
    await sync.tick()
    assert sync.publish.call_count == 3
    assert sync.store.pob_link(sid)["build"]["level"] == "6"
    assert (await sync.status(sid))["source"] == "local"
    _write(snapshot, _payload(id="another"))
    os.utime(snapshot, (400, 400))
    await sync.tick()
    assert (await sync.status(sid))["state"] == "other_character"
    assert sync.store.pob_link(sid)["snapshot_at"] == 300
    snapshot.unlink()
    await sync.tick()
    assert (await sync.status(sid))["state"] == "ready"
    assert sync.publish.call_count == sync.convert.call_count == 3


async def test_same_zone_support_switch_uses_real_pob_and_chat(sync, monkeypatch, tmp_path):
    engine = PobEngine()
    if not engine.available():
        pytest.skip("Needs PoB2 with LuaJIT")
    monkeypatch.setattr(auto, "pob_engine", engine)
    monkeypatch.setattr(auto, "cache_build_xml", lambda xml: cache_build_xml(xml, tmp_path / "cache"))
    monkeypatch.setattr(main.overlay_hub, "poll_client_log", lambda: {"zone": "Clearfell", "character_level": 4})
    monkeypatch.setattr(main.overlay_hub, "publish", Mock())
    sync.publish = main._character_changed
    sync.convert = auto._convert
    watcher = None
    try:
        sid = await _link(sync)
        first = await main.overlay_state_endpoint(sid)
        assert _build(first["build"])["skills"][0]["supports"] == ["Rapid Attacks I"]
        stale = sync.store.get_session(sid, False, True)["loaded_build"]
        # No client log change, explicit refresh, tab selection or XML save.
        monkeypatch.setattr(auto, "POLL_INTERVAL", .05)
        watcher = asyncio.create_task(sync.run())
        await asyncio.sleep(.1)
        _write(sync.path(), _payload("Rapid Attacks II"))
        async with asyncio.timeout(60):
            while main.overlay_hub.publish.call_count < 2:
                await asyncio.sleep(.1)
        second = await main.overlay_state_endpoint(sid)
        assert first["client_log"] == second["client_log"]
        assert first["build"]["level"] == second["build"]["level"] == "4"
        assert _build(second["build"])["skills"][0]["supports"] == ["Rapid Attacks II"]
        assert main.overlay_hub.publish.call_count == 2
        assert main.overlay_hub.publish.call_args.args[0] == "build_updated"
        captured = {}

        async def answer(**kwargs):
            captured.update(kwargs)
            yield {"type": "done"}

        monkeypatch.setattr(main, "stream_poe2_chat", answer)
        async with _client() as client:
            res = await client.post("/api/chat", json={"session_id": sid, "loaded_build": stale,
                "messages": [{"role": "user", "content": "¿Qué soporte llevo?"}]})
        assert res.status_code == 200 and captured["game_state"]["character_sync"]["source"] == "local"
        assert captured["loaded_build"]["variants"][0]["skills"][0]["supports"][0]["name"] == "Rapid Attacks II"
        assert "Rapid Attacks II" in _format_compact_build(captured["loaded_build"])
        bow = {"name": "", "typeLine": "Composite Bow", "frameType": 0, "ilvl": 4, "inventoryId": "Weapon"}
        # Projectile Damage, adjacent to the Ranger start.
        _write(sync.path(), _payload("Rapid Attacks II", equipment=[bow], passives={"hashes": [56651]}))
        async with asyncio.timeout(60):
            while main.overlay_hub.publish.call_count < 3:
                await asyncio.sleep(.1)
        changed = _build((await main.overlay_state_endpoint(sid))["build"])
        assert "56651" in map(str, changed["selected_ids"])
        assert "Composite Bow" in str(changed["items"])
    finally:
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        engine.shutdown()


async def test_partial_wrong_character_duplicate_and_manual_session_are_safe(sync):
    sid = await _link(sync)
    initial = sync.store.get_session(sid, False, True)
    assert initial["character_memory"]["notes"] == "keep"
    assert initial["title"] == "Solo"
    for data in ({"characters": []}, {"character": {}}, _payload(id="other"),
                 _payload(league="other"), _payload(experience=212)):
        _write(sync.path(), data)
        await sync.tick()
        assert sync.store.get_session(sid, False, True) == initial
    assert sync.convert.call_count == sync.publish.call_count == 1
    assert len(sync.store.list_sessions()) == 1
    sync.store.update_session(sid, loaded_build={"url": "other"})
    _write(sync.path(), _payload("Rapid Attacks II"))
    await sync.tick()
    assert (await sync.status(sid))["state"] == "manual_build"
    assert sync.store.get_session(sid, False, True)["loaded_build"] == {"url": "other"}
    await sync.unlink(sid)
    assert (await sync.status(sid))["candidate"] is None


async def test_local_simulation_remains_separate_even_when_conversion_races_equip(sync, tmp_path, monkeypatch):
    sid = await _link(sync)
    simulation = sync.store.get_session(sid, False, True)["loaded_build"]
    simulation["local_changes"] = [{"slot": "ring"}]
    original = copy.deepcopy(simulation)

    def equip_while_importing(snap):
        sync.store.update_session(sid, loaded_build=simulation)
        path = tmp_path / "latest.xml"
        path.write_text("<PathOfBuilding/>", encoding="utf-8")
        return {**_fake_build(snap), "pob_xml_path": str(path)}

    sync.convert = equip_while_importing
    _write(sync.path(), _payload("Rapid Attacks II"))
    await sync.tick()
    assert sync.store.get_session(sid, False, True)["loaded_build"] == original
    view = await main.overlay_state_endpoint(sid)
    assert view["character_sync"]["state"] == "simulation"
    assert _build(view["actual_character"])["skills"][0]["supports"] == ["Rapid Attacks II"]
    assert _build(view["build"])["skills"][0]["supports"] == ["Rapid Attacks I"]
    monkeypatch.setattr(main, "_refresh_comparison_card", AsyncMock(return_value=None))
    monkeypatch.setattr(main, "_publish_build_updated", Mock())
    assert (await main._undo_local_changes(sid))["undone"] == 1
    restored = await main.overlay_state_endpoint(sid)
    assert restored["actual_character"] is None
    assert _build(restored["build"])["skills"][0]["supports"] == ["Rapid Attacks II"]
    assert sync.store.get_session(sid, False, True)["character_memory"]["notes"] == "keep"


async def test_authenticated_fetch_same_level_limits_errors_and_expiry(sync):
    sid = await _link(sync)
    await sync.tick()
    sync.api.fetch.assert_not_awaited()
    sync.api.configured = sync.api.authorized = True
    await sync.authorize(sid)
    sync.api.fetch.side_effect = [
        CharacterAPIError("rate_limited", 420), CharacterAPIError("unavailable", 60),
        _payload("Rapid Attacks II"), CharacterAPIError("not_authorized"),
    ]
    await sync.tick()
    assert sync.next_request - time.monotonic() > 419
    await sync.tick()
    assert sync.api.fetch.await_count == 1
    for state in ("unavailable", "ready", "authorization"):
        sync.next_request = 0
        await sync.tick()
        assert (await sync.status(sid))["state"] == state
    await sync.tick()
    assert sync.api.fetch.await_count == 4 and sync.api_session is None
    assert sync.store.pob_link(sid)["source"] == "api"
    assert sync.publish.call_count == 2
    assert sync.store.get_session(sid, False, True)["loaded_build"]["variants"][0]["skills"][0]["supports"] == [
        {"name": "Rapid Attacks II"}]


def _client():
    transport = httpx.ASGITransport(app=main.app, client=("127.0.0.1", 5555))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765")


async def test_link_requires_local_request_and_exact_identity_and_no_simulation(sync):
    sid = sync.store.create_session()["id"]
    url = f"/api/pob/auto/{sid}"
    async with _client() as client:
        response = await client.get(url, headers={"Origin": "https://foreign.example"})
        assert response.status_code == 403
        candidate = (await client.get(url)).json()["candidate"]
        assert "test-character" not in str(candidate)
        body = {"action": "link", "identity": candidate["identity"]}
        _write(sync.path(), _payload(league="another"))
        assert (await client.post(url, json=body)).status_code == 409
        _write(sync.path(), _payload())
        assert (await client.post(url, json=body)).json()["enabled"]
        await sync.tick()
        assert (await client.post(url, json={"action": "unlink"})).json()["enabled"] is False
    assert sync.store.pob_links() == []
    assert sync.store.get_session(sid, False, True)["loaded_build"]


async def test_stale_file_and_engine_failure_preserve_last_good_build(sync):
    sid = await _link(sync)
    good = sync.store.get_session(sid, False, True)
    _write(sync.path(), _payload("Rapid Attacks II"))
    os.utime(sync.path(), (100, 100))
    await sync.tick()
    assert (await sync.status(sid))["state"] == "stale"
    _write(sync.path(), _payload("Rapid Attacks II"))
    sync.convert = Mock(side_effect=RuntimeError("test"))
    await sync.tick()
    assert (await sync.status(sid))["state"] == "error"
    assert sync.store.get_session(sid, False, True) == good
    sync.store.delete_session(sid)
    assert not sync.store.pob_links()

async def test_auto_link_only_matching_remote_profile(sync, local_responses, monkeypatch):
    _, snapshot = local_responses
    remote = {"url": "public", "local_file": "witch.xml", "level": "4", "inventory_remote": True}
    sid = sync.store.create_session(loaded_build=remote)["id"]
    profile = {"session": sid, "auto_link_after": 1, "name": "Test", "league": "Fixture", "file": "witch.xml"}
    monkeypatch.setattr(auto, "_read", lambda _: {"inventory_profile": profile})
    def convert(snap):
        new = _fake_build(snap)
        new["variants"][0]["items"] = [{"name": "Test Bow"}]
        return new
    sync.convert = convert
    gear = [{"name": "Test Bow", "inventoryId": "Weapon"}]
    for fields in ({"name": "Another"}, {"league": "Other"}, {"level": 3}, {"skills": []}):
        _write(snapshot, _payload(equipment=gear, **fields))
        await sync.tick()
        assert sync.store.pob_link(sid) is None
    _write(snapshot, _payload(equipment=gear))
    sync.store.update_session(sid, loaded_build={**remote, "local_changes": ["simulation"]})
    await sync.tick()
    assert sync.store.pob_link(sid) is None
    sync.store.update_session(sid, loaded_build=remote)
    await sync.tick()
    assert sync.store.pob_link(sid)["source"] == "pob_auto"
    _write(snapshot, _payload(equipment=gear, level=5))
    await sync.tick()
    saved = sync.store.get_session(sid, False, True)["loaded_build"]
    assert saved["level"] == "5" and saved["local_file"] == "witch.xml"
    assert not saved.get("inventory_remote")
    await sync.unlink(sid)
    _write(snapshot, _payload(equipment=gear, level=6))
    await sync.tick()
    assert not sync.store.pob_link(sid)
