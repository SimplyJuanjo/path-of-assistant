"""Isolated character -> filter tests. No real game folder, network or input events."""

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app import loot_filter as loot, main
from app.pob_auto import CharacterSync
from app.sessions import SessionStore
from app.updater import is_protected_path


def build(amulet=False, level=9):
    items = [
        {"slot": "mainHand", "base_type": "Changeling Talisman"},
        {"slot": "leftRing"}, {"slot": "rightRing"}, {"slot": "boots"},
    ]
    if amulet:
        items.append({"slot": "amulet"})
    return {
        "level": str(level), "url": "pob2://linked/fixture", "class_name": "Huntress",
        "variants": [{"weapon_set": 1, "items": items, "swap_items": [
            {"slot": "mainHandSwap", "base_type": "Smouldering Shortbow of Skill"},
            {"slot": "offHandSwap", "base_type": "Broadhead Quiver"},
        ]}],
    }


def snapshot(stamp, fingerprint="a"):
    return SimpleNamespace(identity="fixture", league="L", name="PrivateTestName",
                           fingerprint=fingerprint, mtime=stamp)


@pytest.fixture
def env(tmp_path, monkeypatch):
    folder = tmp_path / "My Games" / "Path of Exile 2"
    folder.mkdir(parents=True)
    (folder / "Custom.filter").write_bytes(b"untouched")
    store = SessionStore(tmp_path / "test.db")
    sid = store.create_session(title="Solo")["id"]
    assert store.link_character(sid, "fixture", "PrivateTestName", "L")
    clock = SimpleNamespace(now=10000)
    monkeypatch.setattr(loot, "time", SimpleNamespace(time=lambda: clock.now))
    store.save_character_snapshot(sid, snapshot(clock.now), "pob_auto", build(), {})
    service = loot.LootFilter(store, tmp_path / "data", lambda: folder)
    monkeypatch.setattr(main, "loot_filter", service)
    yield service, sid, folder / loot.FILENAME, clock
    assert (folder / "Custom.filter").read_bytes() == b"untouched"


def test_preview_is_read_only_and_both_sets_are_considered(env):
    svc, sid, dst, clock = env
    before = svc.request(sid)
    assert before["preview"] == {"bow": True, "missing": ["amulet"], "level_band": 0}
    assert not dst.exists() and not svc.data.exists()
    gear = build()
    variant = gear["variants"][0]
    variant["weapon_set"] = 2
    assert loot.profile_for(gear) == before["preview"]
    variant["items"].pop(1)
    variant["swap_items"][0]["base_type"] = "Alloy Crossbow"
    assert loot.profile_for(gear) == {"bow": False, "level_band": 0, "missing": ["amulet", "bow", "ring"]}
    del variant["swap_items"]
    assert loot.profile_for(gear) is None
    clock.now += 361
    assert not svc.request(sid)["can_enable"]
    with pytest.raises(loot.FilterError):
        svc.request(sid, "enable")
    assert not dst.exists()
    assert is_protected_path("backend/data/loot_filter/state.json")


def test_persistence_hysteresis_backup_restore_and_pause(env):
    svc, sid, dst, clock = env
    state = svc.request(sid, "enable")
    assert state["installed"] and state["enabled"] and not state["can_restore"]
    original = dst.read_bytes()
    assert b"PrivateTestName" not in original and b"PrivateTestName" not in svc.state_path.read_bytes()
    assert not svc.observe(sid)
    svc = loot.LootFilter(svc.store, svc.data, svc.folder)
    for count in range(1, 4):
        clock.now += 120
        svc.store.save_character_snapshot(sid, snapshot(clock.now, "b"), "pob_auto", build(True), {})
        assert svc.observe(sid) == (count == 3)
        assert not svc.observe(sid)  # repeating a file poll is not another download
        assert svc.request(sid)["pending"] == (count < 3)
        assert (dst.read_bytes() == original) == (count < 3)
    current = svc.request(sid)
    assert current["can_restore"] and current["profile"]["missing"] == []
    restored = svc.request(sid, "restore")
    assert restored["revision"] == state["revision"] and not restored["enabled"]
    assert dst.read_bytes() == original
    clock.now += 120
    assert not svc.observe(sid)
    assert not svc.request(sid)["enabled"]
    assert svc.request(sid, "enable")["revision"] == current["revision"]


def test_preexisting_user_filter_and_external_edits_are_never_overwritten(env):
    svc, sid, dst, clock = env
    dst.write_bytes(b"my rules")
    assert svc.request(sid)["conflict"]
    with pytest.raises(loot.FilterError):
        svc.request(sid, "enable")
    assert dst.read_bytes() == b"my rules"
    dst.rename(dst.with_name("mine.filter"))
    svc.request(sid, "enable")
    dst.write_bytes(b"my edits")
    for _ in range(3):
        clock.now += 120
        svc.store.save_character_snapshot(sid, snapshot(clock.now, "b"), "pob_auto", build(True), {})
        assert not svc.observe(sid)
    assert svc.request(sid)["conflict"]
    assert not svc.request(sid, "disable")["enabled"]
    assert dst.read_bytes() == b"my edits"
    assert dst.with_name("mine.filter").read_bytes() == b"my rules"


def test_single_writer_and_invalidated_link(env):
    svc, sid, dst, clock = env
    svc.request(sid, "enable")
    original = dst.read_bytes()
    other = svc.store.create_session(title="Coop")["id"]
    assert svc.store.link_character(other, "fixture", "Other", "L")
    svc.store.save_character_snapshot(other, snapshot(clock.now), "pob_auto", build(True), {})
    assert not svc.request(other)["can_enable"]
    with pytest.raises(loot.FilterError):
        svc.request(other, "enable")
    svc.store.unlink_character(sid)
    assert not svc.observe(sid)
    assert not svc.request(sid)["installed"]
    assert svc.request(other, "enable")["enabled"]
    assert not svc.request(other)["can_restore"]
    assert dst.read_bytes() != original


def test_missing_folder_and_deleted_file(env):
    svc, sid, dst, _ = env
    assert not loot.LootFilter(svc.store, svc.data, lambda: None).request(sid)["can_enable"]
    svc.request(sid, "enable")
    dst.unlink()
    assert not svc.observe(sid) and not svc.request(sid)["installed"]
    svc.request(sid, "disable")
    assert svc.request(sid, "enable")["installed"]


def test_short_swap_old_data_and_gap_do_not_accumulate(env):
    svc, sid, dst, clock = env
    svc.request(sid, "enable")
    original = dst.read_bytes()

    def update(elapsed, new, fingerprint):
        clock.now += elapsed
        svc.store.save_character_snapshot(sid, snapshot(clock.now, fingerprint), "pob_auto", new, {})
        assert not svc.observe(sid)
        assert dst.read_bytes() == original

    no_bow = build()
    no_bow["variants"][0]["swap_items"] = []
    update(120, no_bow, "b")
    update(2, no_bow, "b")
    update(120, build(), "a")
    assert not svc.request(sid)["pending"]
    update(120, build(level=10), "c")
    update(400, build(level=10), "c")
    assert svc.request(sid)["pending"]
    clock.now += 500
    svc.store.save_character_snapshot(sid, snapshot(clock.now - 370, "c"), "pob_auto", build(level=10), {})
    assert not svc.observe(sid)
    assert dst.read_bytes() == original


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_real_snapshot_and_unchanged_confirmation_while_simulating(env, monkeypatch):
    svc, sid, dst, clock = env
    svc.request(sid, "enable")
    original = dst.read_bytes()
    simulated = copy.deepcopy(build(True))
    simulated["local_changes"] = [{"slot": "amulet"}]
    svc.store.update_session(sid, loaded_build=simulated)
    publish = Mock()
    monkeypatch.setattr(main.overlay_hub, "publish", publish)
    sync = CharacterSync(svc.store, asyncio.Lock(), lambda b: {}, Mock(),
                         convert=lambda snap: build(False, 10), on_snapshot=main._on_snapshot)
    for step in (1, 2):
        clock.now += 120
        await sync._apply(svc.store.pob_link(sid), snapshot(clock.now, "new"), "pob_auto")
        assert sync.states[sid] == "simulation"
        assert (dst.read_bytes() == original) == (step == 1)
    assert svc.request(sid)["profile"] == {"level_band": 10, "missing": ["amulet"], "bow": True}
    assert svc.store.get_session(sid, False, True)["loaded_build"] == simulated
    publish.assert_called_once_with("loot_filter_updated", {"session_id": sid})
    wrong = snapshot(clock.now + 120)
    wrong.league = "other"
    await sync._apply(svc.store.pob_link(sid), wrong, "pob_auto")
    assert sync.states[sid] == "other_character"
    assert not svc.request(sid)["pending"]
    svc.state_path.write_text("invalid")
    clock.now += 120
    await sync._apply(svc.store.pob_link(sid), snapshot(clock.now, "new"), "pob_auto")
    assert sync.states[sid] == "simulation"
    assert svc.store.pob_link(sid)["snapshot_at"] == clock.now


@pytest.mark.anyio
async def test_api_is_local_and_never_takes_paths_or_game_commands(env):
    svc, sid, dst, _ = env
    path = "/api/overlay/loot-filter/" + sid
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url="http://127.0.0.1:8765") as client:
        assert (await client.get(path)).json()["can_enable"]
        assert (await client.post(path, headers={"Origin": "https://example.org"},
                                  json={"action": "enable"})).status_code == 403
        assert (await client.post(path, json={"action": "reload"})).status_code == 422
        assert not dst.exists()
        assert (await client.post(path, json={"action": "enable"})).json()["installed"]
        assert (await client.post(path, json={"action": "restore"})).status_code == 409
        assert not (await client.post(path, json={"action": "disable"})).json()["enabled"]
