"""Exercise the actual pinned filter, including its order and Continue chains."""

import operator
import re
from pathlib import Path

import pytest

from app import loot_filter_rules as rules


_DATA = Path(__file__).parents[1] / "app" / "loot_data"
_BASE = (_DATA / "NeverSink.filter").read_text(encoding="utf-8-sig")
_TAGS = re.compile(r"^(?:Show|Hide).*?(\$type->\S+\s+\$tier->\S+)", re.M)
_ACTIONS = ("Set", "Play", "MinimapIcon", "DisableDropSound", "Continue")
_COMPARE = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}


def _blocks(text):
    """Read active lines independently of the compiler's tab-based scanner."""
    blocks = []
    for line in text.splitlines():
        line = line.partition("#")[0].strip()
        if line in {"Show", "Hide"}:
            blocks.append((line, []))
        elif line:
            blocks[-1][1].append(line)
    return blocks


def _matches(line, item):
    key, value = line.split(" ", 1)
    if key in {"Class", "BaseType"}:
        names = re.findall(r'"([^"]+)"', value)
        if value.startswith("=="):
            return item[key] in names
        return any(name in item[key] for name in names)
    if key == "Rarity":
        return item[key] in value.split()
    if value in {"True", "False"}:
        return item.get(key, False) == (value == "True")
    if key == "HasExplicitMod":
        return False  # These fixtures have no explicit mods.
    actual = item.get(key, 0)
    if value.isdecimal():
        return actual == int(value)
    op, n = value.split()
    return _COMPARE[op](actual, int(n))


def _drop(text, cls, name, rarity="Normal", area=28, **properties):
    item = dict(Class=cls, BaseType=name, Rarity=rarity, AreaLevel=area, ItemLevel=area)
    item.update(properties)
    actions = {}
    for kind, lines in _blocks(text):
        if all(_matches(line, item) for line in lines if not line.startswith(_ACTIONS)):
            for line in lines:
                if line.startswith(_ACTIONS) and line != "Continue":
                    key, value = line.split(" ", 1)
                    actions[key] = value
            if "Continue" not in lines:
                return kind, actions
    pytest.fail("No terminal match")


@pytest.fixture(scope="module")
def profile():
    return rules.render_filter(20, {"ring", "boots", "quiver"}, True)


def test_pinned_base_metadata_license_and_determinism(profile):
    assert len(_blocks(_BASE)) == 473
    assert "# VERSION:  1.0.1a" in _BASE
    assert "# TYPE:     2-SEMI-STRICT" in _BASE
    assert "NeverSink PoE 2 2-SEMI-STRICT 1.0.1a" in profile
    for line in (_DATA / "LICENSE").read_text(encoding="utf-8").splitlines():
        assert ("# " + line).rstrip() in profile
    assert profile == rules.render_filter(20, {"boots", "quiver", "ring"}, True)
    assert len(profile.encode("utf-8")) < 1_000_000
    comments = [s for s in _BASE.splitlines() if s.startswith("#")]
    assert [s for s in profile.splitlines() if s.startswith("#")][-len(comments):] == comments


def test_rejects_unreviewed_base(monkeypatch, tmp_path):
    (tmp_path / "NeverSink.filter").write_bytes((_BASE + "\nHide").encode())
    monkeypatch.setattr(rules, "_DATA", tmp_path)
    with pytest.raises(ValueError, match="NeverSink"):
        rules.render_filter(20, set(), True)


@pytest.mark.parametrize("band,missing,bow", [
    (-10, set(), True), (100, set(), True), (8, set(), True),
    (False, set(), True), (0, {"belt"}, False), (20, set(), 1),
])
def test_rejects_unknown_input(band, missing, bow):
    with pytest.raises(ValueError):
        rules.render_filter(band, missing, bow)


def test_continue_chains_actions_and_rule_order(profile):
    upstream = _blocks(_BASE)
    output = _blocks(profile)
    decorators = [block for block in upstream if "Continue" in block[1]]
    assert len(decorators) == 39
    assert [block for block in output if "Continue" in block[1]] == decorators
    # Each specialization stays at the position of its parent rule.
    original = _TAGS.findall(_BASE)
    generated = _TAGS.findall(profile)
    assert len(generated) == len(output)
    for (_, lines), tag in zip(output, generated):
        fields = [line.split()[0] for line in lines]
        for key in set(fields) - {"ItemLevel", "AreaLevel", "WaystoneTier"}:
            assert fields.count(key) == 1, (tag, key)
        assert tag in original
    # Verify signals and all numeric range bounds on every duplicated rule.
    def preserved(lines):
        return [s for s in lines if s.startswith(
            ("Play", "Disable", "Minimap", "ItemLevel", "WaystoneTier")
        )]
    assert len(set(original)) == len(original)
    sources = dict(zip(original, upstream))
    assert [tag for i, tag in enumerate(generated) if i == 0 or tag != generated[i - 1]] == original
    for tag, (_, lines) in zip(generated, output):
        assert preserved(lines) == preserved(sources[tag][1])
        if not tag.endswith("->supplieslow"):
            assert [s for s in lines if s.startswith("BaseType ")] == [
                s for s in sources[tag][1] if s.startswith("BaseType ")
            ]
        bounds = [s for s in sources[tag][1] if s.startswith("AreaLevel")]
        if bounds:
            assert [s for s in lines if s.startswith("AreaLevel")] == bounds


def test_every_hide_is_rare_safe_even_without_rarity(profile):
    def classes(lines):
        names = next((s for s in lines if s.startswith("Class ")), "")
        return set(re.findall(r'"([^"]+)"', names)) or {None}

    def conditions(lines):
        return [s for s in lines if not s.startswith(_ACTIONS + ("Class ", "Rarity "))]

    hides = {t: lines for t, (k, lines) in zip(_TAGS.findall(_BASE), _blocks(_BASE)) if k == "Hide"}
    assert len(hides) == 20
    output = list(zip(_TAGS.findall(profile), _blocks(profile)))
    assert sum(kind == "Hide" for _, (kind, _) in output) == 19
    for tag, lines in hides.items():
        variants = [block for t, block in output if t == tag]
        if "Rarity Normal Magic" in lines:
            assert variants == [("Hide", lines)]
            continue
        # A rarity-free Hide is still needed for currency and other non-gear.
        # Preceding Shows must cover precisely its original predicates for Rare.
        found = set()
        for i, (kind, variant) in enumerate(variants):
            if kind == "Hide":
                assert i == len(variants) - 1
                assert not any("Rare" in s for s in variant if s.startswith("Rarity "))
            elif "Rarity Rare" in variant:
                assert conditions(variant) == conditions(lines)
                assert "Continue" not in variant and "SetFontSize 18" not in variant
                assert not found.intersection(classes(variant))
                found.update(classes(variant))
        assert found == classes(lines), tag


@pytest.mark.parametrize("cls,name,rarity,properties,color", [
    ("Bows", "Shortbow", "Normal", {}, "62 224 106 255"),
    ("Bows", "Shortbow", "Magic", {"area": 2}, "62 224 106 255"),
    ("Bows", "Shortbow", "Rare", {}, "62 234 106 255"),
    ("Quivers", "Broadhead Quiver", "Magic", {}, "62 255 106 255"),
    ("Rings", "Iron Ring", "Rare", {"Width": 1, "Height": 1}, "74 154 255 255"),
    ("Amulets", "Amber Amulet", "Normal", {}, "74 154 224 255"),
    ("Boots", "Rawhide Boots", "Rare", {"BaseEvasion": 15}, "74 154 255 255"),
    ("Boots", "Rawhide Boots", "Normal", {"Sockets": 1}, "74 154 255 255"),
    ("Boots", "Rawhide Boots", "Magic", {"Quality": 12}, "74 154 255 255"),
    ("Skill Gems", "Poisonburst Arrow", "Normal", {}, "197 127 255 255"),
    ("Support Gems", "Acceleration I", "Normal", {}, "197 127 255 255"),
    ("Stackable Currency", "Uncut Skill Gem", "Normal", {}, "197 127 255 255"),
    ("Stackable Currency", "Uncut Support Gem", "Normal", {}, "197 127 255 255"),
    ("Stackable Currency", "Regal Orb", "Normal", {}, "255 201 69 255"),
    ("Stackable Currency", "Armourer's Scrap", "Normal", {}, "255 201 69 255"),
    ("Stackable Currency", "Exalted Orb", "Normal", {}, "255 201 69 255"),
])
def test_priorities(profile, cls, name, rarity, properties, color):
    kind, actions = _drop(profile, cls, name, rarity, **properties)
    assert kind == "Show"
    assert actions["SetBorderColor"] == color


@pytest.mark.parametrize("name", ["Alchemy Shard", "Artificer's Shard", "Regal Shard", "Transmutation Shard"])
def test_shards_in_campaign_only(profile, name):
    assert _drop(_BASE, "Stackable Currency", name, area=64)[0] == "Hide"
    kind, actions = _drop(profile, "Stackable Currency", name, area=64)
    assert kind == "Show" and actions["SetBorderColor"] == "255 201 69 255"
    assert actions["SetBackgroundColor"] == "29 25 15 235"
    assert _drop(profile, "Stackable Currency", name, area=65)[0] == "Hide"


@pytest.mark.parametrize("cls,name,rarity,properties", [
    ("Bows", "Shortbow", "Rare", {"Quality": 27}),
    ("Bows", "Shortbow", "Rare", {"UnidentifiedItemTier": 4}),
    ("Crossbows", "Makeshift Crossbow", "Rare", {}),
    ("Belts", "Heavy Belt", "Rare", {}),
    ("Rings", "Iron Ring", "Unique", {}),
    ("Stackable Currency", "Divine Orb", "Normal", {}),
    ("Stackable Currency", "Uncut Spirit Gem", "Normal", {}),
    ("Stackable Currency", "Uncut Skill Gem", "Normal", {"GemLevel": 20}),
    ("Stackable Currency", "Exalted Orb", "Normal", {"area": 65}),
])
def test_priority_exceptions_and_non_targets_unchanged(profile, cls, name, rarity, properties):
    assert _drop(profile, cls, name, rarity, **properties) == _drop(_BASE, cls, name, rarity, **properties)


def test_rare_only_hide_and_implicit_hide(profile):
    for cls, name, properties in [
        ("Bows", "Shortbow", {"area": 82}),
        ("Life Flasks", "Lesser Life Flask", {"area": 25}),
    ]:
        assert _drop(_BASE, cls, name, "Rare", **properties)[0] == "Hide"
        kind, actions = _drop(profile, cls, name, "Rare", **properties)
        assert kind == "Show"
        assert int(actions["SetFontSize"]) >= 36
        assert _drop(profile, cls, name, "Normal", **properties)[0] == "Hide"


def test_progression_and_secondary_bow():
    def bow_style(band, missing, bow):
        return _drop(rules.render_filter(band, missing, bow), "Bows", "Shortbow")[1]

    stages = [bow_style(band, set(), True) for band in range(0, 100, 10)]
    greens = [int(s["SetBorderColor"].split()[1]) for s in stages]
    assert all(a > b for a, b in zip(greens, greens[1:]))
    assert int(stages[0]["SetFontSize"]) > int(stages[-1]["SetFontSize"])
    assert bow_style(90, {"bow"}, True)["SetFontSize"] == "45"
    secondary = bow_style(90, set(), False)
    assert int(secondary["SetFontSize"]) < int(stages[-1]["SetFontSize"])
    red, green, blue, _ = map(int, secondary["SetBorderColor"].split())
    assert max(red, blue) < green < greens[-1]
