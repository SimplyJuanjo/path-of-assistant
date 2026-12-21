"""Specialize the pinned NeverSink PoE 2 filter for a bow Huntress.

Work at each terminal rule, after all its upstream exceptions and Continue
decorators. A global Show would swallow alerts, while a global Continue would
let later border actions overwrite ours. This is not a general filter parser.
"""

import hashlib
import re
from pathlib import Path


_DATA = Path(__file__).with_name("loot_data")
_SHA256 = "3e71d55da92e0496337aa6658c47450f44fbafd8445f2759f51e12a91958ab13"
_RULE = re.compile(r"^(?:Show|Hide)\b[^\n]*(?:\n\t[^\n]+)*", re.MULTILINE)
_TAGS = re.compile(r"\$type->(\S+)\s+\$tier->(\S+)")
_SLOTS = {
    "Bows": "bow", "Quivers": "quiver", "Boots": "boots",
    "Rings": "ring", "Amulets": "amulet",
}
_GEAR = {
    "leveling->salvagable", "leveling->rare->armours", "leveling->rare->weapons",
    "leveling->rare->remaining", "leveling->normalmagicremarkable",
    "leveling->firstlevelsmagic", "leveling->normalmagic->armours",
    "leveling->normalmagic->weapons", "leveling->magic->remaining",
    "leveling->firstlevelsnormal", "rr", "rr->jewelleryeg", "rr->jewellery",
    "rare->salvagable", "endgame->normalcraft->any", "endgame->jewellery",
    "endgame->salvagable",
}
_VIOLET = "197 127 255 255"
_GOLD = "255 201 69 255"


def _value(rule: str, key: str) -> str:
    return rule.partition(f"\n\t{key} ")[2].partition("\n")[0]


def _put(rule: str, key: str, value: str) -> str:
    """Replace a single-valued field, leaving any ranges on other fields intact."""
    prefix = f"\n\t{key} "
    old = _value(rule, key)
    if old:
        return rule.replace(prefix + old, prefix + value, 1)
    if key.startswith("Set"):
        return rule + prefix + value
    header, _, body = rule.partition("\n")
    return header + prefix + value + "\n" + body


def _exact(names: list[str]) -> str:
    return "== " + " ".join(f'"{name}"' for name in names)


def _emphasize(rule: str, color: str, size: int) -> str:
    old = int(_value(rule, "SetFontSize") or 0)
    rule = _put(rule, "SetBorderColor", color)
    return _put(rule, "SetFontSize", str(max(old, size)))


def _gear(rule: str, decade: int, missing: set[str], bow: bool) -> list[str]:
    # The base uses exact Class lists here. With only BaseType, add a Class
    # intersection and retain the original fallback for the other classes.
    classes = re.findall(r'"([^"]+)"', _value(rule, "Class"))
    groups: dict[tuple[str, int], list[str]] = {}
    rare = _value(rule, "Rarity") == "Rare"
    for name, slot in _SLOTS.items():
        if classes and name not in classes:
            continue
        # Fade common bases gradually as the character levels. Keep rare gear
        # prominent and prioritize an empty slot at any level.
        weapon = slot in {"bow", "quiver"}
        secondary = weapon and not bow
        fade = 0 if rare else decade
        size = 42 if rare else 41 - fade // 2
        intensity = 234 - fade * 5
        if slot in missing:
            size, intensity = 45, 255
        if secondary:
            size -= 3
            intensity -= 48
        color = f"62 {intensity} 106 255" if weapon else f"74 154 {intensity} 255"
        groups.setdefault((color, size), []).append(name)

    parts = [
        _emphasize(_put(rule, "Class", _exact(names)), color, size)
        for (color, size), names in groups.items()
    ]
    other = [name for name in classes if name not in _SLOTS]
    if not groups or not classes:
        parts.append(rule)
    elif other:
        parts.append(_put(rule, "Class", _exact(other)))
    return parts


def _rescue(rule: str, decade: int, missing: set[str], bow: bool) -> list[str]:
    rarities = _value(rule, "Rarity").split()
    if rarities and "Rare" not in rarities:
        return [rule]

    # Keep every eligibility condition and sound option. A Show with the
    # original size 18 and alpha-zero background would still be hard to see.
    shown = _put(rule.replace("Hide", "Show", 1), "Rarity", "Rare")
    shown = _put(shown, "SetBackgroundColor", "29 25 15 235")
    shown = _put(shown, "SetTextColor", "255 245 140 255")
    shown = _emphasize(shown, "201 171 87 255", 36)
    parts = _gear(shown, decade, missing, bow) if _value(rule, "Class") else [shown]
    if rarities:
        rarities.remove("Rare")
        if rarities:
            parts.append(_put(rule, "Rarity", " ".join(rarities)))
    else:
        # Keep the original catch for non-equipment without a rarity. The
        # narrower Show just above already terminates for every matching Rare.
        parts.append(rule)
    return parts


def _compile(rule: str, decade: int, missing: set[str], bow: bool) -> list[str]:
    if "\n\tContinue" in rule:
        return [rule]
    tags = _TAGS.search(rule)
    if not tags:
        raise ValueError("Missing NeverSink rule metadata")
    kind, tier = tags.groups()
    if rule.startswith("Hide"):
        parts = _rescue(rule, decade, missing, bow)
        if (kind, tier) == ("currency", "supplieslow"):
            shards = re.findall(r'"([^"]+ Shard)"', _value(rule, "BaseType"))
            shown = _put(rule.replace("Hide", "Show", 1), "BaseType", _exact(shards))
            shown = _put(shown, "SetBackgroundColor", "29 25 15 235")
            shown = _put(shown, "SetTextColor", "255 232 171 255")
            parts.insert(0, _emphasize(_put(shown, "AreaLevel", "<= 64"), _GOLD, 39))
        return parts

    if kind in _GEAR or (kind, tier) == ("leveling->rare->universal", "jewellery"):
        return _gear(rule, decade, missing, bow)
    if (kind, tier) == ("gems", "any") or (
        kind == "gems->uncut" and tier not in {"skill19", "skill20"} and "spirit" not in tier
    ):
        return [_put(rule, "SetBorderColor", _VIOLET)]
    if kind == "currency->leveling" or (kind == "gold" and tier.endswith("lvl")):
        return [_put(rule, "SetBorderColor", _GOLD)]
    if (kind == "currency" and tier in {"b", "c", "d"}) or (
        kind == "currency->essence" and tier in {"c", "d"}
    ):
        campaign = _put(rule, "AreaLevel", "<= 64")
        return [_put(campaign, "SetBorderColor", _GOLD), rule]
    return [rule]


def render_filter(level_band: int, missing: set[str], bow: bool) -> str:
    """Return UTF-8-ready filter text, independent of character or account names."""
    if type(level_band) is not int or level_band not in range(0, 100, 10):
        raise ValueError("level_band must be a multiple of ten from 0 to 90")
    if not missing.issubset(_SLOTS.values()) or type(bow) is not bool:
        raise ValueError("Invalid Huntress equipment profile")
    raw = (_DATA / "NeverSink.filter").read_bytes()
    if hashlib.sha256(raw).hexdigest() != _SHA256:
        raise ValueError("Expected NeverSink PoE 2 2-SEMI-STRICT 1.0.1a")
    license_text = (_DATA / "LICENSE").read_text(encoding="utf-8-sig")
    header = (
        "# Path of Assistant | Huntress | Bow + Poison | Campaign\n"
        "# Based on NeverSink PoE 2 2-SEMI-STRICT 1.0.1a (DEFAULT)\n"
        "# https://github.com/NeverSinkDev/NeverSink-Filter-for-PoE2\n"
    )
    notice = "\n".join(f"# {line}".rstrip() for line in license_text.splitlines())
    body = _RULE.sub(
        lambda match: "\n\n".join(_compile(match[0], level_band // 10, missing, bow)),
        raw.decode("utf-8-sig"),
    )
    return header + notice + "\n\n" + body
