"""One-step, in-memory PoB trials on the copied item, never on a stripped equipped base."""
from __future__ import annotations

import re
from collections import Counter
from itertools import islice

from app.inventory_advice import assess
from app.inventory_build import build_traits, damage_key
from app.inventory_marks import GEAR
from app.item_compare import _paperdoll_slot_in_use
from app.item_parser import parse_single_item
from app.item_ratings import _fits, match_mods, required_level


# Each trial requires a full character calculation on the clipboard queue.
_MAX_TRIALS = 8
_MINION_LEVEL = r"\+(\d+) to Level of (?:all )?Minion Skills"
_GENERAL = (
    (r"(\d+)% increased Movement Speed", "% velocidad", 15),
    (r"\+(\d+)% to all Elemental Resistances", "% res. elemental", 6),
    (r"\+(\d+)% to Chaos Resistance", "% caos", 8),
    (r"\+(\d+) to maximum Life", "vida", 40),
    (r"\+(\d+) to maximum Energy Shield", "escudo", 25),
    (r"(\d+)% increased Energy Shield", "% escudo", 35),
    (r"\+(\d+)% to Lightning Resistance", "% rayo", 15),
    (r"\+(\d+)% to Fire Resistance", "% fuego", 15),
    (r"\+(\d+)% to Cold Resistance", "% hielo", 15),
    (r"\+(\d+) to Spirit", "espíritu", 10),
    (r"(\d+)% increased Spirit", "% espíritu", 10),
    (r"\+(\d+) to Strength", "fuerza", 15),
    (r"\+(\d+) to Dexterity", "destreza", 15),
    (r"\+(\d+) to Intelligence", "inteligencia", 15),
)


def _targets(traits):
    """Recognize PoB's English affix samples. Never construct a mod or its roll."""
    attack = bool(traits & {"attack", "bow", "melee"})
    if "minion" in traits:
        yield _MINION_LEVEL, "niv. esbirros", 1
        yield r"(?:Minions|Allies in your Presence) deal (\d+)% increased Damage", "% daño aliados", 1
    if traits & {"projectile", "bow"}:
        yield r"\+(\d+) to Level of all Projectile Skills", "niv. proyectiles", 1
    if "melee" in traits:
        yield r"\+(\d+) to Level of all Melee Skills", "niv. cuerpo a cuerpo", 1
    if "bow" in traits:
        yield r"(\d+)% increased Damage with Bow Skills", "% daño con arco", 1
    if "poison" in traits:
        yield r"(\d+)% increased Magnitude of Damaging Ailments you inflict", "% magnitud de dolencias", 1
    if "spell" in traits:
        yield r"\+(\d+) to Level of all Spell Skills", "niv. hechizos", 1
        yield r"(\d+)% (?:increased|more) Spell Damage", "% daño de hechizos", 1
        yield r"(\d+)% increased Cast Speed", "% velocidad de lanzamiento", 1
    if attack:
        yield r"(\d+)% increased Attack Speed", "% velocidad de ataque", 1
        yield r"(\d+)% increased Physical Damage", "% daño físico", 1
        yield r"Adds (\d+) to (\d+) Physical Damage(?: to Attacks)?", "daño físico", 1
        if traits & {"fire", "cold", "lightning"}:
            yield r"(\d+)% increased Elemental Damage with Attacks", "% daño elemental de ataques", 1
    for kind, label in (("Chaos", "caos"), ("Fire", "fuego"), ("Cold", "hielo"),
                        ("Lightning", "rayo"), ("Physical", "físico")):
        if kind.lower() not in traits and not (kind == "Chaos" and "poison" in traits):
            continue
        if "spell" in traits:
            yield rf"\+(\d+) to Level of all {kind} Spell Skills", f"niv. hechizos de {label}", 1
        if kind != "Physical":
            yield rf"(\d+)% increased {kind} Damage", f"% daño de {label}", 1
            yield rf"Gain (\d+)% of Damage as Extra {kind} Damage", f"% daño extra de {label}", 1
            if attack:
                yield rf"Adds (\d+) to (\d+) {kind} Damage(?: to Attacks)?", f"daño de {label}", 1
        elif "spell" in traits:
            yield r"(\d+)% increased Spell Physical Damage", "% daño físico de hechizos", 1
    if attack:
        yield r"\+(\d+) to Accuracy Rating", "precisión", 1
        yield r"(\d+)% increased Critical Hit Chance for Attacks", "% prob. crítico de ataques", 1
    if "spell" in traits:
        yield r"(\d+)% increased Critical Hit Chance for Spells", "% prob. crítico de hechizos", 1
    yield from _GENERAL


def _target(line, targets):
    for order, (pattern, label, minimum) in enumerate(targets):
        match = re.fullmatch(pattern, line, re.I)
        if match and int(match[1]) >= minimum:
            value = "–".join(match.groups())
            return order, f"+{value}{'' if label.startswith('%') else ' '}{label}"
    return None


def options(pool, rarity, level, ilvl, traits=frozenset()):
    """Count complete affixes, including hybrids. Decline uncertain group assignments."""
    lines = pool.get("explicits") or []
    mods = [m for m in pool.get("mods") or [] if m.get("group") and m.get("lines")
            and m.get("type") in ("Prefix", "Suffix") and 0 < (m.get("level") or 0) <= ilvl]
    targets = tuple(_targets(traits))
    keep = next((t[1] for line in lines if (t := _target(line, targets))), None)
    if not keep or not mods:
        return
    matched = match_mods(lines, mods, level)
    used = set()
    counts = Counter()
    for affix in matched:
        if not affix["type"]:
            return
        candidates = {(m["type"], m["group"]) for m in mods
                      if len(m["lines"]) == len(affix["lines"]) and
                      all(_fits(v, t) for v, t in zip(affix["lines"], m["lines"]))}
        if len(candidates) != 1:
            return
        # A greedy hybrid match may hide two distinct affixes. A text copy
        # cannot establish the remaining slots in this case.
        if len(affix["lines"]) > 1 and all(
            any(len(m["lines"]) == 1 and _fits(line, m["lines"][0]) for m in mods)
            for line in affix["lines"]
        ):
            return
        kind, group = candidates.pop()
        if group in used:
            return
        counts[kind] += 1
        used.add(group)
    magic = rarity == "Magic"
    cap = 1 if magic else 3
    if max(counts.values(), default=0) > cap or (not magic and len(used) >= 6):
        return
    promote = magic and len(used) == 2
    orb = "regio" if promote else "de aumento" if magic else "exaltado"
    free = {k: cap-counts[k] for k in ("Prefix", "Suffix")}
    best = {}
    for m in mods:
        if m["group"] in used or (not promote and not free[m["type"]]) or required_level(m) > level:
            continue
        sample = m.get("sample") or ""
        if len(m["lines"]) != 1 or not sample or not _fits(sample, m["lines"][0]):
            continue
        target = _target(sample, targets)
        if not target:
            continue
        order, label = target
        if order not in best or (m["level"], sample) > (best[order][0]["level"], best[order][0]["sample"]):
            best[order] = m, label
    # Keep room for defensive rolls on mixed builds with many offensive tags.
    general = sorted(i for i in best if i >= len(targets) - len(_GENERAL))
    specific = sorted(set(best) - set(general))
    priority = _MAX_TRIALS - min(2, len(general))
    for order in specific[:priority] + general + specific[priority:]:
        mod, label = best[order]
        yield dict(orb=orb, prefix=free["Prefix"], suffix=free["Suffix"], target=label,
                   line=mod["sample"], affix="prefijo" if mod["type"] == "Prefix" else "sufijo",
                   keep=keep)


def suggest(engine, xml, text, build, calc, profile, advice):
    if (profile.get("decisive") is not True or profile.get("stale")
            or not text or not xml or not calc or not calc.get("ok")
            or calc.get("unsupported") or not advice.get("slot") or advice["code"] not in ("D", "R", "V")):
        return None
    item = parse_single_item(text)
    level = int(build.get("level") or 0)
    ilvl = item.get("item_level")
    if (not ilvl or level < profile.get("level", 0) or item.get("item_class") not in GEAR
            or item.get("rarity") not in ("Rare", "Magic") or build.get("local_changes")
            or re.search(r"(?im)^(?:unidentified|corrupted|mirrored|sanctified|split)\s*$"
                         r"|(?:prefix|suffix) modifiers? allowed|\((?:fractured|desecrated|veiled)\)", text)):
        return None
    req = re.search(r"(?im)^(?:Requires:?\s*)?Level:?\s*(\d+)", text)
    if req and int(req[1]) > level:
        return None
    pool = engine.craft_pool(xml, text)
    if (not pool or not pool.get("base") or pool.get("corrupted") or pool.get("mirrored")
            or int(pool.get("level") or 0) != ilvl):
        return None
    best = None
    traits = build_traits(build, profile)
    profile = {**profile, "traits": traits}
    key = damage_key(calc, profile)
    plans = options(pool, item["rarity"], level, ilvl, traits)
    for plan in islice(plans, _MAX_TRIALS):
        candidate = text.strip().replace("\r\n", "\n")
        if plan["orb"] == "regio":
            _, sep, body = candidate.partition("--------")
            if not sep:
                continue
            candidate = f"Item Class: {item['item_class']}\nRarity: Rare\nTrial\n{pool['base']}\n--------{body}"
        trial = candidate + "\n" + plan["line"]
        tested = engine.compare_item(xml, trial)
        if (not tested or not tested.get("ok") or tested.get("unsupported")
                or damage_key(tested, profile) != key):
            continue
        outcome = assess(trial, trial, build, tested, profile)
        if outcome["code"] != "G" or not outcome.get("slot"):
            continue
        slot = outcome["slot"]
        row = next((r for r in tested["slots"] if _paperdoll_slot_in_use(r["slot"]) == slot), None)
        old = next((r for r in calc["slots"] if _paperdoll_slot_in_use(r["slot"]) == slot), None)
        if not row or not old:
            continue
        base, after = tested["base"], row["stats"]
        def pct(k):
            return 100 * (after[k]/base[k]-1) if base.get(k, 0) > 0 and k in after else 0
        ehp = pct("TotalEHP")
        dps = pct(key) if key else 0
        # A rare costs an exalted orb. Reserve that suggestion for a sizeable upside.
        score = max(ehp, dps, after["Spirit"]-base["Spirit"],
                    100*(after.get("MovementSpeedMod", 0)-base.get("MovementSpeedMod", 0)),
                    15 if re.fullmatch(_MINION_LEVEL, plan["line"], re.I) else 0,
                    *(after[k]-base[k] for k in ("FireResist","ColdResist","LightningResist","ChaosResist")))
        if (plan["orb"] == "exaltado" and score < 8) or (best and score <= best[0]):
            continue
        # Confirm PoB retained all original explicits and parsed exactly the intended extra line.
        check = engine.craft_pool(xml, trial)
        if (not check or check.get("base") != pool["base"] or check.get("level") != pool.get("level")
                or Counter(check.get("explicits") or []) != Counter(pool["explicits"] + [plan["line"]])):
            continue
        plan.update(slot=slot, ehp=round(ehp, 1) if base.get("TotalEHP") and after.get("TotalEHP") else None,
                    impact=outcome["reason"], ilvl=ilvl)
        best = score, plan
    return best[1] if best else None
