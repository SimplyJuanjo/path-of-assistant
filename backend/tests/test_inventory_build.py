"""Build-aware recommendations and the per-character profile API."""
import time
from types import SimpleNamespace

import httpx
import pytest

from app import inventory_advice as advice, inventory_build as ib, main
from app.pob_parser import parse_pob_xml
from app.sessions import SessionStore


BOW = """Item Class: Bows
Rarity: Magic
Fine Shortbow
--------
Item Level: 9
--------
20% increased Physical Damage"""
RING = """Item Class: Rings
Rarity: Rare
Test
Lazuli Ring
--------
Item Level: 9
--------
+20 to maximum Life
+10 to Dexterity"""
BASE = dict(Life=250, EnergyShield=10, Spirit=0, FireResist=5, LightningResist=5,
            ColdResist=5, ChaosResist=0, CombinedDPS=100)
DIRECT = {"level": 9, "focus": "auto", "decisive": True}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def huntress(monkeypatch):
    monkeypatch.setattr(ib, "_catalog", lambda: {
        "poisonburst arrow": {"types": ["Attack", "Bow", "Projectile", "Chaos"]},
        "skeletal sniper": {"types": ["Minion"]}, "spark": {"types": ["Spell", "Lightning"]},
    })
    monkeypatch.setattr(advice.trade_price, "price_check_enabled", lambda: False)
    monkeypatch.setattr(advice, "_read", lambda _: {})
    return {"level": "9", "class_name": "Huntress", "variants": [{
        "items": [{"slot": "mainHand", "name": "Talisman"}, {"slot": "leftRing", "name": "Test ring"}],
        "swap_items": [{"slot": "mainHandSwap", "base_type": "Smouldering Shortbow of Skill"}],
        "weapon_set": 2, "skills": [{"name": "Poisonburst Arrow", "main": True,
                                    "supports": [{"name": "Escalating Poison"}]}],
    }]}


def weapon(**stats):
    return {"ok": True, "base": BASE, "dps_stat": "CombinedDPS",
            "slots": [{"slot": "Weapon 1 Swap", "equipped": "Shortbow", "stats": {**BASE, **stats}}]}


def test_traits_follow_weapon_set_and_supports_not_class(huntress):
    variant = huntress["variants"][0]
    assert ib.build_traits(huntress, {}) == {"attack", "bow", "projectile", "chaos", "poison"}
    variant["skills"] = [{"name": "Spark", "supports": [{"name": "Escalating Poison"}]}]
    assert {"bow", "spell", "poison"} <= ib.build_traits(huntress, {})
    variant.update(weapon_set=1, skills=[{"name": "Spark"}])
    assert ib.build_traits(huntress, {}) == {"spell", "lightning"}


def test_pob_main_group_keeps_original_index_and_ignores_auxiliary_minions(huntress):
    build = parse_pob_xml("""<PathOfBuilding2>
      <Build level="9" mainSocketGroup="3" className="Huntress"/>
      <Skills>
        <Skill enabled="false"><Gem nameSpec="Spark"/></Skill>
        <Skill><Gem nameSpec="Skeletal Sniper"/></Skill>
        <Skill><Gem nameSpec="Poisonburst Arrow"/></Skill>
      </Skills></PathOfBuilding2>""")
    assert [s["name"] for s in build["variants"][0]["skills"] if s.get("main")] == ["Poisonburst Arrow"]
    assert "minion" not in ib.build_traits(build, {})
    assert "minion" in ib.build_traits(build, {"focus": "minion"})


def test_same_item_opposite_decision_by_damage_source(huntress):
    calc = weapon(CombinedDPS=110, MinionDPS=70)
    calc["base"] = {**BASE, "MinionDPS": 100}
    player = advice.assess(BOW, BOW, huntress, calc, DIRECT)
    assert player["code"] == "G" and "+10 % daño personaje" in player["reason"]
    huntress["variants"][0]["skills"] = [{"name": "Skeletal Sniper", "main": True}]
    minion = advice.assess(BOW, BOW, huntress, calc, DIRECT)
    assert minion["code"] != "G" and "-30 % daño esbirro" in minion["reason"]
    assert advice.assess(BOW, BOW, huntress, calc, {**DIRECT, "focus": "player"})["code"] == "G"
    calc["dps_stat"] = "FullDPS"
    calc["base"]["FullDPS"] = 150
    assert ib.damage_key(calc, {"traits": ["minion"]}) == "FullDPS"
    assert ib.damage_key(calc, {"focus": "minion"}) == "MinionDPS"


def test_damage_missing_or_down_does_not_invent_an_upgrade(huntress):
    calc = weapon(CombinedDPS=70, FireResist=18)
    assert advice.assess(BOW, BOW, huntress, calc, DIRECT)["code"] != "G"
    assert advice.assess(BOW, BOW, huntress, calc, {**DIRECT, "focus": "minion"})["code"] == "?"
    del calc["slots"][0]["stats"]["CombinedDPS"]
    assert advice.assess(BOW, BOW, huntress, calc, DIRECT)["code"] == "?"
    card = ib.for_card(weapon(CombinedDPS=150), {"focus": "auto", "traits": ["minion"]})
    assert card["dps_stat"] == "MinionDPS" and ib.damage_key(card, {"traits": ["minion"]}) is None


def test_second_ring_empty_is_better_than_replacing_first(huntress):
    calc = {"ok": True, "base": BASE, "slots": [
        {"slot": "Ring 1", "equipped": "Test ring", "stats": {**BASE, "Life": 220}},
        {"slot": "Ring 2", "stats": {**BASE, "Life": 270}},
    ]}
    for direct in (True, False):
        result = advice.assess(RING, RING, huntress, calc, {**DIRECT, "decisive": direct})
        assert result["code"] == "G" and result["slot"] == "rightRing" and "libre" in result["reason"]
    assert advice.assess(RING, RING, huntress, {**calc, "unsupported": ["mod"]}, DIRECT)["code"] == "?"
    calc["slots"][1]["equipped"] = "Conflicting ring"
    assert advice.assess(RING, RING, huntress, calc, DIRECT)["code"] == "?"


def test_never_inherit_unrelated_profile_or_discard_when_stale(huntress, monkeypatch):
    monkeypatch.setattr(advice, "_read", lambda _: {"inventory_profile": {
        "session": "other", "name": "Test", "league": "test", "decisive": True, "focus": "minion"}})
    link = {"session_id": "solo", "identity": "id", "name": "Test", "league": "test",
            "snapshot_at": time.time() - 370}
    huntress["url"] = "pob2://linked/id"
    def profile(**log):
        return advice.profile_for(huntress, log, session_id="solo", get_link=lambda _: link)
    old = profile()
    assert old["stale"] and not old["decisive"] and old["focus"] == "auto"
    assert advice.assess(BOW, BOW, huntress, weapon(CombinedDPS=70), {**old, "decisive": True})["code"] == "?"
    link["snapshot_at"] = time.time()
    assert not profile()["stale"] and profile()["revision"] != old["revision"]
    assert profile(character_level=10)["stale"]
    assert not profile(character_name="Wrong")
    link["identity"] = "different"
    assert not profile()


@pytest.mark.anyio
async def test_profile_endpoint_is_local_and_bound_to_one_character(huntress, tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main, "session_store", store)
    monkeypatch.setattr(main.overlay_hub, "poll_client_log", lambda: {})
    monkeypatch.setattr(main.overlay_hub, "publish", lambda *_: None)

    def attach(sid, identity):
        assert store.link_character(sid, identity, identity, "test")
        snap = SimpleNamespace(identity=identity, name=identity, league="test", mtime=time.time(), fingerprint="1")
        build = {**huntress, "url": "pob2://linked/" + identity}
        assert store.save_character_snapshot(sid, snap, "pob_auto", build, {}) == "ready"

    sid = store.create_session(title="Solo")["id"]
    other = store.create_session(title="Group")["id"]
    attach(sid, "A")
    attach(other, "B")
    url = f"/api/overlay/inventory-profile/{sid}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url="http://127.0.0.1:8765") as client:
        async def read(session):
            response = await client.get("/api/overlay/state", params={"session_id": session})
            assert response.status_code == 200
            return response.json()["inventory"]

        first = await read(sid)
        assert first["customizable"] and not first["decisive"] and "poison" in first["traits"]
        data = {"focus": "minion", "decisive": True, "revision": first["revision"]}
        assert (await client.post(url, json=data, headers={"Origin": "https://example.org"})).status_code == 403
        assert (await client.post(url, json={**data, "focus": "x"})).status_code == 422
        before = store.pob_link(sid)
        updated = await client.post(url, json=data)
        assert updated.status_code == 200
        assert updated.json()["inventory"]["focus"] == "minion" and (await read(sid))["decisive"]
        monkeypatch.setattr(main, "read_build_xml", lambda _: "<xml/>")
        calc = {"ok": True, "base": {**BASE, "MinionDPS": 100}, "slots": [
            {"slot": "Ring 1", "equipped": "Test ring", "stats": {**BASE, "MinionDPS": 70}},
            {"slot": "Ring 2", "stats": {**BASE, "MinionDPS": 110, "CombinedDPS": 80}},
        ]}
        monkeypatch.setattr(main.pob_engine, "compare_item", lambda *_: calc)
        # A regular Ctrl+C must use the profile even when native inventory marks are off.
        req = main.OverlayCompareRequest(raw_text=RING, session_id=sid, source="clipboard")
        card = (await main._compare_item(req, publish=False))["comparison"]
        assert card["matched_slot"] == "rightRing"
        assert card["deltas"]["character"]["dps_pct"] == 10
        assert card["deltas"]["character"]["dps_stat"] == "MinionDPS"
        assert not store.set_inventory_profile(before, "player", False)
        assert (await client.post(url, json=data)).status_code == 409
        assert (await read(other))["focus"] == "auto" and not (await read(other))["decisive"]
        store.unlink_character(sid)
        assert (await client.post(url, json=data)).status_code == 409
        attach(sid, "A")
        assert not (await read(sid))["decisive"] and (await read(sid))["focus"] == "auto"
