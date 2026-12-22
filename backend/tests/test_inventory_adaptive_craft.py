"""Synthetic item copies and PoB replies. No character, trade, or engine access."""
from types import SimpleNamespace

import pytest

from app import inventory_craft as craft


def mod(group, kind, sample, template=None, level=30):
    return dict(group=group, type=kind, lines=[template or sample], sample=sample, level=level)


LIFE = mod("life", "Prefix", "+63 to maximum Life", "+(60-79) to maximum Life")
ATTACK = mod("speed", "Suffix", "21% increased Attack Speed", "(20-22)% increased Attack Speed", 45)
PHYS = mod("phys", "Prefix", "122% increased Physical Damage", "(110-134)% increased Physical Damage", 46)
FLAT = mod("flat", "Prefix", "Adds 6 to 11 Physical Damage to Attacks",
           "Adds (5-7) to (9-13) Physical Damage to Attacks", 46)
BOW = mod("bow", "Prefix", "33% increased Damage with Bow Skills", "(31-35)% increased Damage with Bow Skills", 46)
PROJECTILE = mod("projectile", "Suffix", "+2 to Level of all Projectile Skills", level=36)
POISON = mod("ailment", "Suffix", "25% increased Magnitude of Damaging Ailments you inflict",
             "(20-30)% increased Magnitude of Damaging Ailments you inflict", 55)
CAST = mod("cast", "Suffix", "20% increased Cast Speed", "(19-21)% increased Cast Speed", 45)
SPELL = mod("spell", "Prefix", "+2 to Level of all Spell Skills", level=35)
MELEE = mod("melee", "Suffix", "+2 to Level of all Melee Skills", level=36)
MINION = mod("minion", "Suffix", "+2 to Level of all Minion Skills", level=41)
FIRE = mod("fire", "Prefix", "25% increased Fire Damage")
COLD = mod("cold", "Prefix", "25% increased Cold Damage")
LIGHTNING = mod("lightning", "Prefix", "25% increased Lightning Damage")
CHAOS = mod("chaos", "Prefix", "25% increased Chaos Damage")
RES = mod("res", "Suffix", "+28% to Lightning Resistance", "+(26-30)% to Lightning Resistance")


def pool(existing, *candidates):
    return dict(level=55, explicits=[m["sample"] for m in existing], mods=[*existing, *candidates])


@pytest.mark.parametrize("traits,expected", [
    (set(), [RES]),
    ({"attack", "melee"}, [ATTACK, PHYS, FLAT, MELEE, RES]),
    ({"bow", "poison"}, [ATTACK, PHYS, FLAT, BOW, PROJECTILE, POISON, CHAOS, RES]),
    ({"spell", "cold"}, [CAST, SPELL, COLD, RES]),
    ({"spell", "fire", "lightning"}, [CAST, SPELL, FIRE, LIGHTNING, RES]),
    ({"minion"}, [MINION, RES]),
])
def test_targets_come_from_both_signals_and_pool(traits, expected):
    mixed = pool([LIFE], RES, ATTACK, PHYS, FLAT, BOW, PROJECTILE, POISON,
                 CHAOS, CAST, SPELL, MELEE, MINION, FIRE, COLD, LIGHTNING)
    plans = list(craft.options(mixed, "Rare", 55, 55, traits))
    assert {plan["line"] for plan in plans} == {m["sample"] for m in expected}
    assert all(plan["keep"] == "+63 vida" for plan in plans)


def test_best_legal_tier_and_no_reuse_of_existing_group():
    low = mod("projectile", "Suffix", "+1 to Level of all Projectile Skills", level=18)
    high = mod("projectile", "Suffix", "+3 to Level of all Projectile Skills", level=55)
    item = pool([PHYS], low, high, PROJECTILE, dict(PHYS, sample="130% increased Physical Damage"))
    for level, ilvl, expected in [(40, 55, PROJECTILE), (55, 54, PROJECTILE), (44, 55, high)]:
        plans = list(craft.options(item, "Rare", level, ilvl, {"bow"}))
        assert [p["line"] for p in plans] == [expected["sample"]]
    assert not list(craft.options(pool([PHYS], dict(ATTACK, sample="99% increased Attack Speed")),
                                  "Rare", 55, 55, {"bow"}))


def test_ambiguous_hybrid_does_not_invent_an_open_slot():
    hybrid = dict(group="hybrid", type="Prefix", level=30, lines=[LIFE["lines"][0], RES["lines"][0]])
    item = pool([LIFE, RES], hybrid, ATTACK)
    assert not list(craft.options(item, "Magic", 55, 55, {"attack"}))


@pytest.mark.parametrize("profile", [dict(decisive=False), dict(decisive=True, stale=True)])
def test_no_engine_access_in_review_mode_or_on_stale_snapshot(profile):
    text = "Item Class: Bows\nRarity: Magic\nShortbow\n--------\nItem Level: 55\n--------\n" + PHYS["sample"]
    assert craft.suggest(None, "xml", text, {"level": 55}, {"ok": True},
                         profile, {"slot": "mainHand", "code": "V"}) is None


def simulate(kind, base_name, existing, mods, traits, *, damage="CombinedDPS", gain=12,
             change=None, altered=False, unsupported=False, rarity="Rare", focus="auto"):
    """Use the production eligibility, slot selection, damage key and assess logic."""
    offhand = kind == "Quivers"
    slot = "offHand" if offhand else "mainHand"
    pob_slot = "Weapon 2" if offhand else "Weapon 1"
    build = dict(level=55, variants=[dict(items=[dict(slot=slot, name="Old", item_class=kind)])])
    profile = dict(level=55, decisive=True, focus=focus)
    if traits is not None:
        profile["traits"] = traits
    original = dict(pool(existing, *mods), base=base_name)
    header = f"Trial\n{base_name}" if rarity == "Rare" else base_name
    text = (f"Item Class: {kind}\nRarity: {rarity}\n{header}\n--------\nItem Level: 55\n--------\n"
            + "\n".join(original["explicits"]))
    base = dict(Life=700, EnergyShield=600, Spirit=100, FireResist=75, ColdResist=75,
                LightningResist=75, ChaosResist=43, TotalEHP=4000, **{damage: 100})
    trials = []

    def calc(stats):
        return dict(ok=True, base=base, dps_stat="FullDPS" if damage == "FullDPS" else "CombinedDPS",
                    slots=[dict(slot=pob_slot, equipped="Old", stats=stats)])

    def craft_pool(xml, candidate):
        if candidate == text:
            return original
        lines = [] if altered else original["explicits"]
        return dict(original, explicits=lines + [candidate.splitlines()[-1]])

    def compare_item(xml, trial):
        trials.append(trial)
        stats = {**base, damage: 100 + gain, **(change or {})}
        return dict(calc(stats), unsupported=["unknown mod"] if unsupported else [])

    engine = SimpleNamespace(craft_pool=craft_pool, compare_item=compare_item)
    plan = craft.suggest(engine, "xml", text, build, calc({**base, damage: 90}), profile,
                         dict(code="D" if rarity == "Rare" else "V", slot=slot))
    return plan, trials


@pytest.mark.parametrize("kind,name,existing,additional,traits,dps", [
    ("Bows", "Shortbow", PHYS, PROJECTILE, {"bow", "attack", "poison"}, "CombinedDPS"),
    ("Quivers", "Broadhead Quiver", BOW, FLAT, {"bow", "projectile"}, "FullDPS"),
    ("Wands", "Withered Wand", SPELL, CAST, {"spell"}, "CombinedDPS"),
    ("Spears", "Iron Spear", PHYS, MELEE, {"melee"}, "CombinedDPS"),
])
def test_weapon_and_quiver_trials_use_character_damage(kind, name, existing, additional, traits, dps):
    plan, trials = simulate(kind, name, [existing], [additional], traits, damage=dps)
    assert len(trials) == 1
    assert plan["line"] == additional["sample"] and plan["orb"] == "exaltado"
    assert plan["slot"] == ("offHand" if kind == "Quivers" else "mainHand")


def test_auto_detects_equipped_bow_without_player_class_or_gem_cache():
    plan, trials = simulate("Bows", "Shortbow", [PHYS], [MINION, PROJECTILE], None)
    assert len(trials) == 1
    assert plan["line"] == PROJECTILE["sample"]


def test_minion_focus_uses_minion_damage_and_preserves_affixes():
    spirit = mod("spirit", "Prefix", "48% increased Spirit", "(45-50)% increased Spirit", 46)
    allies = mod("allies", "Prefix", "Allies in your Presence deal 30% increased Damage")
    plan, trials = simulate("Sceptres", "Withered Sceptre", [spirit], [allies, PROJECTILE],
                            {"minion"}, damage="MinionDPS", focus="minion")
    assert len(trials) == 1 and spirit["sample"] in trials[0]
    assert plan["line"] == allies["sample"]


@pytest.mark.parametrize("kwargs", [
    {"gain": 6},  # Too little upside for an exalted orb.
    {"gain": -15, "change": {"TotalEHP": 4700}},
    {"change": {"ReqDex": 110, "Dex": 100}},
    {"change": {"ColdResist": 58}},
    {"altered": True},
    {"unsupported": True},
])
def test_no_craft_on_small_gain_broken_build_or_missing_explicit(kwargs):
    result, _ = simulate("Bows", "Shortbow", [PHYS], [ATTACK], {"bow"}, **kwargs)
    assert result is None


def test_magic_promotion_and_bounded_alternatives():
    plan, trials = simulate("Bows", "Shortbow", [PHYS, ATTACK], [PROJECTILE], {"bow"}, rarity="Magic")
    assert plan["orb"] == "regio" and "Rarity: Rare" in trials[0]
    _, trials = simulate("Quivers", "Broadhead Quiver", [BOW],
                         [PROJECTILE, ATTACK, FLAT, FIRE, COLD, LIGHTNING, CHAOS, RES, LIFE, CAST, SPELL],
                         {"spell", "bow", "poison", "fire", "cold", "lightning"}, gain=0)
    assert len(trials) == 8
    assert {LIFE["sample"], RES["sample"]}.issubset({trial.splitlines()[-1] for trial in trials})
