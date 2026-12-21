"""One-step, in-memory PoB trials on the copied item, never on a stripped equipped base."""
from __future__ import annotations

import re
from collections import Counter

from app.inventory_advice import assess
from app.item_compare import _paperdoll_slot_in_use
from app.item_parser import parse_single_item
from app.item_ratings import _fits, match_mods, required_level


_GEAR = {"Rings", "Amulets", "Belts", "Boots", "Gloves", "Helmets", "Body Armours",
         "Shields", "Bucklers", "Foci", "Sceptres", "Tower Shields", "Targes"}
_TARGETS = (
    (r"\+(\d+) to Level of (?:all )?Minion Skills", "niv. esbirros", 1),
    (r"\+(\d+) to Spirit", "espíritu", 10),
    (r"(\d+)% increased Spirit", "% espíritu", 10),
    (r"(\d+)% increased Movement Speed", "% velocidad", 15),
    (r"\+(\d+)% to all Elemental Resistances", "% res. elemental", 6),
    (r"\+(\d+)% to Chaos Resistance", "% caos", 8),
    (r"\+(\d+) to maximum Life", "vida", 40),
    (r"\+(\d+) to maximum Energy Shield", "escudo", 25),
    (r"(\d+)% increased Energy Shield", "% escudo", 35),
    (r"\+(\d+)% to Lightning Resistance", "% rayo", 15),
    (r"\+(\d+)% to Fire Resistance", "% fuego", 15),
    (r"\+(\d+)% to Cold Resistance", "% hielo", 15),
    (r"Minions deal (\d+)% increased Damage", "% daño esbirros", 15),
    (r"\+(\d+) to Strength", "fuerza", 15),
    (r"\+(\d+) to Dexterity", "destreza", 15),
    (r"\+(\d+) to Intelligence", "inteligencia", 15),
)


def _target(line):
    for order, (pattern, label, minimum) in enumerate(_TARGETS):
        match = re.fullmatch(pattern, line, re.I)
        if match and int(match[1]) >= minimum:
            return order, f"+{match[1]}{'' if label.startswith('%') else ' '}{label}"
    return None


def options(pool, rarity, level, ilvl):
    """Count complete affixes, including hybrids. Decline uncertain group assignments."""
    lines = pool.get("explicits") or []
    mods = [m for m in pool.get("mods") or [] if m.get("group") and m.get("lines")
            and m.get("type") in ("Prefix", "Suffix") and 0 < (m.get("level") or 0) <= ilvl]
    if not lines or not mods or not any(_target(line) for line in lines):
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
        target = _target(m.get("sample") or "")
        if not target:
            continue
        order, label = target
        if order not in best or m["level"] > best[order][0]["level"]:
            best[order] = m, label
    for order in sorted(best):
        mod, label = best[order]
        yield dict(orb=orb, prefix=free["Prefix"], suffix=free["Suffix"], target=label,
                   line=mod["sample"], affix="prefijo" if mod["type"] == "Prefix" else "sufijo",
                   keep=next(_target(line)[1] for line in lines if _target(line)))


def suggest(engine, xml, text, build, calc, profile, advice):
    if (not profile.get("decisive") or not text or not xml or not calc or not calc.get("ok")
            or calc.get("unsupported") or not advice.get("slot") or advice["code"] not in ("D", "R", "V")):
        return None
    item = parse_single_item(text)
    level = int(build.get("level") or 0)
    ilvl = item.get("item_level")
    if (not ilvl or level < profile.get("level", 0) or item.get("item_class") not in _GEAR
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
    for plan in options(pool, item["rarity"], level, ilvl):
        candidate = text.strip().replace("\r\n", "\n")
        if plan["orb"] == "regio":
            _, sep, body = candidate.partition("--------")
            if not sep:
                continue
            candidate = f"Item Class: {item['item_class']}\nRarity: Rare\nTrial\n{pool['base']}\n--------{body}"
        trial = candidate + "\n" + plan["line"]
        tested = engine.compare_item(xml, trial)
        if not tested or not tested.get("ok") or tested.get("unsupported"):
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
        dps = pct("FullDPS" if tested.get("dps_stat") == "FullDPS" else "MinionDPS")
        # A rare costs an exalted orb. Reserve that suggestion for a sizeable upside.
        score = max(ehp, dps, after["Spirit"]-base["Spirit"],
                    100*(after.get("MovementSpeedMod", 0)-base.get("MovementSpeedMod", 0)),
                    15 if "niv. esbirros" in outcome["reason"] else 0,
                    *(after[k]-base[k] for k in ("FireResist","ColdResist","LightningResist","ChaosResist")))
        if (plan["orb"] == "exaltado" and score < 8) or (best and score <= best[0]):
            continue
        # Confirm PoB retained all original explicits and parsed exactly the intended extra line.
        check = engine.craft_pool(xml, trial)
        if (not check or check.get("base") != pool["base"]
                or Counter(check.get("explicits") or []) != Counter(pool["explicits"] + [plan["line"]])):
            continue
        plan.update(slot=slot, ehp=round(ehp, 1) if base.get("TotalEHP") and after.get("TotalEHP") else None,
                    impact=outcome["reason"], ilvl=ilvl)
        best = score, plan
    return best[1] if best else None
