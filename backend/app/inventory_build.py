"""Build signals for inventory recommendations. PoB's swap result decides upgrades."""
from __future__ import annotations

import logging
import re
from functools import lru_cache

from app.item_compare import items_in_use
from app.pob_gems import load_gems
from app.weapon_dps import load_weapon_bases


_TRAITS = {"minion", "bow", "attack", "spell", "poison", "chaos", "physical",
           "fire", "cold", "lightning", "projectile", "melee"}


@lru_cache(maxsize=1)
def _catalog() -> dict:
    # Only requested when the character has skills. Never fetch a guide or infer from class.
    try:
        gems = load_gems() or []
    except Exception:
        logging.getLogger(__name__).warning("PoB gem tags unavailable for inventory advice")
        return {}
    return {g["name"].casefold(): g for g in gems if not g.get("legacy") and not g.get("hidden")}


def _skill_traits(skill: dict) -> set[str]:
    result = set()
    for entry in [skill, *(skill.get("supports") or [])]:
        if not isinstance(entry, dict):
            continue
        name = (entry.get("name") or "").casefold()
        gem = _catalog().get(name, {})
        tags = {str(t).lower() for t in (gem.get("types") or [])}
        tags.update(re.findall("[a-z]+", str(gem.get("tags", "")).lower()))
        result.update(tags & _TRAITS)
        if "poison" in name:
            result.update(("poison", "chaos"))
        if not gem:
            result.update(set(re.findall("[a-z]+", name)) & _TRAITS)
            if name.startswith(("skeletal ", "summon ")):
                result.add("minion")
    return result


def build_traits(build: dict | None, profile: dict) -> set[str]:
    """Use the calculated weapon set and active gem groups, never another character's settings."""
    if "traits" in profile:
        return set(profile["traits"])
    variant = ((build or {}).get("variants") or [{}])[0]
    traits = set()
    skills = [s for s in variant.get("skills") or [] if isinstance(s, dict)]
    main = next((s for s in skills if s.get("main")), None)
    main_tags = _skill_traits(main) if main else set()
    for skill in skills:
        if skill.get("source") == "Default Attack" and skill is not main:
            continue
        tags = main_tags if skill is main else _skill_traits(skill)
        if main and "minion" in tags and "minion" not in main_tags:
            continue
        traits.update(tags)
    for item in items_in_use(variant):
        if item.get("slot") != "mainHand":
            continue
        name = str(item.get("base_type") or item.get("item_class") or item.get("name") or "")
        if re.search(r"\bbows?\b", name, re.I) or any(
            row.get("type") == "Bow" and base.lower() in name.lower()
            and re.search(r"\b" + re.escape(base) + r"\b", name, re.I)
            for base, row in load_weapon_bases().items()
        ):
            traits.update(("bow", "projectile", "attack"))
    if profile.get("focus") == "player":
        traits.discard("minion")
    elif profile.get("focus") == "minion":
        traits.add("minion")
    return traits


def damage_key(calc: dict | None, profile: dict) -> str | None:
    """Pick a single baseline before checking any slot. A missing metric is not a zero delta."""
    base = (calc or {}).get("base") or {}
    focus = profile.get("focus", "auto")
    if focus == "minion":
        order = ["MinionDPS"]
    elif focus == "player":
        order = ["CombinedDPS"]
    else:
        order = ["FullDPS"] if (calc or {}).get("dps_stat") == "FullDPS" else []
        if "minion" in profile.get("traits", ()):
            order.append("MinionDPS")
        else:
            order += ["CombinedDPS", "MinionDPS"]
    return next((k for k in order if isinstance(base.get(k), (int, float)) and base[k] > 0), None)


def for_card(calc: dict, profile: dict) -> dict:
    """Keep the selected damage source on the comparison card even if PoB has no number."""
    if not profile:
        return calc
    metric = damage_key(calc, profile)
    if not metric:
        if profile.get("focus") == "minion" or "minion" in profile.get("traits", ()):
            metric = "MinionDPS"
        elif profile.get("focus") == "player":
            metric = "CombinedDPS"
        else:
            return calc
    return {**calc, "dps_stat": metric, "exact_metric": True}
