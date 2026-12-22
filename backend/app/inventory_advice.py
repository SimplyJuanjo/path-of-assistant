"""Compare every eligible PoB slot. Prices can protect a drop, never justify discarding one."""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote as url_quote

import httpx

from app.app_settings import _read
from app.inventory_build import build_traits, damage_key
from app.inventory_marks import Advice, GEAR, recommend
from app.item_compare import _paperdoll_slot_in_use, items_in_use
from app.item_parser import parse_single_item
from app.item_text_table import load_table
from app.pob_engine import find_pob2_install
from app.pob_parser import decode_pob_xml
from app.tools import trade_price


def profile_for(build, log, *, session_id=None, get_link=None):
    """Derive a conservative profile from the verified PoB link. Never borrow another profile."""
    if not build:
        return {}
    saved = _read(trade_price.SETTINGS_FILE).get("inventory_profile") or {}
    if not isinstance(saved, dict):
        saved = {}
    linked = str(build.get("url") or "").startswith("pob2://linked/")
    link = None
    if linked:
        link = get_link(session_id) if session_id and get_link else None
        if (not link or link.get("session_id", session_id) != session_id
                or build["url"] != "pob2://linked/" + str(link.get("identity") or "")
                or not link.get("name") or not link.get("league")):
            return {}
        # Preserve the opt-in of an exact legacy match only. An old/other JSON profile
        # can never enable direct advice or trading for a different linked character.
        matches = (saved.get("session") == session_id
                   and all(saved.get(k) == link[k] for k in ("name", "league")))
        if not matches and not link.get("snapshot_at"):
            return {}
        profile = dict(saved) if matches else {}
        profile.update(session=session_id, name=link["name"], league=link["league"])
        if link.get("inventory_focus") is not None:
            profile["focus"] = link["inventory_focus"]
        if link.get("inventory_decisive") is not None:
            profile["decisive"] = bool(link["inventory_decisive"])
    else:
        if (not saved.get("file") or saved["file"] != build.get("local_file")
                or not saved.get("name") or not saved.get("league")):
            return {}
        profile = dict(saved)
    if log.get("character_name") and log["character_name"] != profile["name"]:
        return {}
    try:
        level = int(build.get("level") or 0)
        observed = max(level, int(profile.get("level") or 0), int(log.get("character_level") or 0))
    except (ValueError, TypeError):
        return {}
    stale = observed > level
    if link and link.get("snapshot_at"):
        stale |= not -10 <= time.time() - link["snapshot_at"] <= 360
    focus = profile.get("focus", "auto")
    profile.update(level=observed, stale=stale, customizable=linked,
                   focus=focus if focus in ("player", "minion") else "auto",
                   decisive=profile.get("decisive") is True)
    profile["traits"] = sorted(build_traits(build, profile))
    key = [session_id, build.get("url"), build.get("pob_xml_path"), (link or {}).get("fingerprint"),
           profile["focus"], profile["decisive"], profile["traits"], observed, stale]
    profile["revision"] = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:20]
    return profile


def can_refresh(profile, build, session_id):
    """Only update the imported public copy. A local save or an Equipped change takes priority."""
    return bool(profile and not str(build.get("url") or "").startswith("pob2://linked/")
                and profile.get("session") == session_id and profile.get("account")
                and not build.get("local_changes") and
                (build.get("inventory_remote") or
                 Path(build.get("pob_xml_path") or "").name == profile.get("snapshot")))


async def public_xml(profile):
    # The profile's "Open in PoB" link uses this same export format.
    parts = [profile["account"], profile["league"].lower().replace(" ", ""), profile["name"]]
    path = "/".join(url_quote(part, safe="") for part in parts)
    async with httpx.AsyncClient(timeout=6) as client:
        # The unversioned download can lag behind the public profile by over an hour.
        response = await client.get("https://poe.ninja/poe2/pob/raw/profile/code/" + path,
                                    params={"v": int(time.time() // 300)}, headers={"Cache-Control": "no-cache"})
        response.raise_for_status()
    if not re.fullmatch(r"[a-zA-Z0-9_=-]{64,200000}", response.text.strip()):
        raise ValueError("Invalid profile export")
    return decode_pob_xml(response.text)


@lru_cache(maxsize=1)
def flask_bases():
    """Read the installed PoB's base values without executing any item text."""
    root = find_pob2_install()
    if not root:
        return {}
    try:
        source = (root / "Data" / "Bases" / "flask.lua").read_text(encoding="utf-8")
    except OSError:
        return {}
    bases = {}
    for block in source.split("itemBases[")[1:]:
        name = re.search(r'name = "([^"]+)"', block)
        data = re.search(r"flask = \{ (life|mana) = (\d+), duration = ([\d.]+), chargesUsed = (\d+), chargesMax = (\d+)", block)
        if name and data:
            bases[name[1]] = (data[1], int(data[2]), float(data[3]), int(data[4]), int(data[5]))
    return bases


def quick_advice(raw, build, profile):
    """Descriptions on gems, currencies and flasks aren't equipment modifiers."""
    header = raw.split("--------", 1)[0].strip()
    if "Clase de objeto:" in header or "Rareza:" in header:
        table = load_table("spanish")
        if not table:
            return None
        header = table.translate(header)[0]
    item = parse_single_item(header + "\n--------\n")
    kind, rarity = item.get("item_class"), item.get("rarity")
    if re.search(r"(?im)^(sin identificar|no identificado|unidentified)\s*$", raw):
        return {"code": "?", "reason": "Identifica el objeto primero", "market": False}
    if rarity in ("Gem", "Currency", "Quest", "Quest Item") or kind in (
        "Currency", "Stackable Currency", "Augment", "Waystones", "Skill Gems", "Support Gems",
        "Uncut Skill Gems", "Uncut Spirit Gems", "Uncut Support Gems",
    ):
        return {"code": "G", "reason": "Guardar recurso o gema", "market": False}
    if profile.get("stale") and kind in ("Life Flasks", "Mana Flasks", "Charms"):
        return {"code": "?", "reason": "Actualiza el personaje en PoB2", "market": False}
    direct = profile.get("decisive") is True
    if (direct and kind in ("Life Flasks", "Mana Flasks", "Charms") and rarity in ("Normal", "Magic")
            and re.search(r"(?im)^(?:Calidad|Quality):[ \t]*\+?[1-9]", raw)):
        return {"code": "R", "reason": "Frasco o vial con calidad", "market": False}
    if direct and kind == "Charms" and rarity in ("Normal", "Magic"):
        return {"code": "V", "reason": "Vial común · mantén los equipados", "market": False}
    if kind not in ("Life Flasks", "Mana Flasks") or (rarity != "Normal" and not (direct and rarity == "Magic")):
        return None
    review = {"code": "?", "reason": "Revisa las propiedades del frasco", "market": False}
    if (not profile or not build or not build.get("variants")
            or int(build.get("level") or 0) < profile.get("level", 0)
            or re.search(r"(?im)^(?:Calidad:|Quality:|Corrupto|Corrupted|Mirrored|Reflejado)", raw)):
        return review
    bases = flask_bases()
    candidate = bases.get(item.get("base_type"))
    if not candidate and direct:
        candidate = next((v for name, v in bases.items() if name in (item.get("name") or "")), None)
    if not candidate:
        return review
    stat, amount, duration, cost, capacity = candidate
    for old in items_in_use(build["variants"][0]):
        if not old.get("slot", "").startswith("flask") or old.get("is_unique"):
            continue
        base = next((v for name, v in bases.items() if name in old.get("name", "") and v[0] == stat), None)
        if not base:
            continue
        label = "vida" if stat == "life" else "maná"
        reason = f"Base de {label} {amount} en {duration:g}s · equipado {base[1]} en {base[2]:g}s"
        if direct:
            return {"code": "G" if amount > base[1] else "V", "reason": reason,
                    "market": False, "slot": old["slot"]}
        safe_mods = all(re.fullmatch(r"\d+% (?:increased Recovery rate|reduced Charges per use)", mod)
                        for mod in old.get("modifiers", []))
        inferior = (amount < base[1] and duration >= base[2] and cost >= base[3] and capacity <= base[4])
        return {"code": "V" if inferior and safe_mods else "?", "reason": reason,
                "market": False, "slot": old["slot"]}
    return review


def trade_spec(item, league):
    """Only build filters from an identified item's translated base and actual mods."""
    rarity = item.get("rarity")
    props = item.get("properties") or {}
    base = item.get("base_type")
    if not league or not base or props.get("unidentified") or props.get("mirrored"):
        return None
    spec = {"league": league, "base_type": base, "corrupted": bool(props.get("corrupted"))}
    if rarity == "Unique" and item.get("name") and item["name"] != base:
        return {**spec, "rarity": "unique", "item_name": item["name"]}
    if rarity not in ("Rare", "Magic") or item.get("item_class") not in GEAR:
        return None
    # Prefer the defining rolls. Avoid pricing a whole category on a single generic stat.
    ranked = []
    for mod in item.get("mods", []):
        if not re.search(r"\d", mod) or "(" in mod or ":" in mod or len(mod) > 140:
            continue
        priority = next((i for i, key in enumerate((
            "to Level of", "Spirit", "Movement Speed", "maximum Life", "Resistance",
            "Minion", "Attack Speed", "Physical Damage", "Critical", "Energy Shield",
        )) if key in mod), 10)
        ranked.append((priority, mod))
    stats = list(dict.fromkeys(m for _, m in sorted(ranked)))
    if len(stats) < 2:
        return None
    return {**spec, "rarity": rarity.lower(), "stats": stats[:3]}


async def quote(item, league):
    spec = trade_spec(item, league)
    if not spec or not trade_price.price_check_enabled():
        return {"label": "sin cotización"}
    result = await trade_price.price_check(spec)
    if result.get("error") == "rate_limited":
        return {"label": f"límite · reintenta en {result.get('retry_after_seconds', '?')} s"}
    rel = result.get("reliability") or {}
    price = result.get("price") or {}
    if (result.get("error") or result.get("league") != league or result.get("warnings")
            or any(rel.get(k, True) for k in ("low_confidence", "mixed_currency", "partial"))
            or (price.get("listings") or 0) < 5):
        return {"label": "sin ofertas fiables"}
    currency = price.get("currency")
    median = price.get("median")
    thresholds = {"divine": 0.1, "exalted": 5, "chaos": 5}
    if not isinstance(median, (int, float)) or not median > 0 or not currency:
        return {"label": "precio sin comparar"}
    label = {"divine": "div", "exalted": "ex", "chaos": "caos", "regal": "regio"}.get(currency, currency)
    sample = {"label": f"≈{median:g} {label} · {price['listings']} ofertas",
              "price": price, "league": league,
              "cached": bool(result.get("cached")), "disclosure": trade_price.DISCLOSURE}
    # Show other denominations as quoted, without inventing an exchange rate.
    if currency in thresholds:
        sample["valuable"] = median >= thresholds[currency]
    return sample


def _levels(mods):
    return sum(int(m.group(1)) for line in mods
               if (m := re.search(r"\+(\d+) to Level of (?:all )?Minion Skills", line, re.I)))


def _swap(base, row, equipped, item, dps_key, decisive=False, *, minions=False):
    after = row.get("stats") or {}
    if not all(k in base and k in after for k in
               ("Life", "EnergyShield", "Spirit", "FireResist", "ColdResist", "LightningResist", "ChaosResist")):
        return None
    if dps_key and not isinstance(after.get(dps_key), (float, int)):
        return None

    def delta(k):
        return after[k] - base[k] if k in base and k in after else 0

    def percent(k):
        return 100 * delta(k) / base[k] if base.get(k, 0) > 0 else 0

    slot = row["slot"]
    tag = {"Ring 1": "Anillo 1", "Ring 2": "Anillo 2"}.get(slot, equipped.get("name") or slot)
    if not equipped:
        tag += " libre"
    for attr in ("Str", "Dex", "Int"):
        if after.get("Req" + attr, 0) > after.get(attr, 9999):
            return (-2, f"{tag} · faltaría {attr}")
    levels = _levels(item.get("mods", [])) - _levels(equipped.get("modifiers", [])) if minions else 0
    speed = round(100 * delta("MovementSpeedMod"))
    dps = percent(dps_key) if dps_key else 0
    damage_label = {"FullDPS": "% daño total", "MinionDPS": "% daño esbirro"}.get(dps_key, "% daño personaje")
    ehp = percent("TotalEHP")
    res = [("fuego", delta("FireResist")), ("hielo", delta("ColdResist")),
           ("rayo", delta("LightningResist")), ("caos", delta("ChaosResist"))]
    changes = [(damage_label, dps, 3), ("niv. esbirros", levels, 1), ("espíritu", delta("Spirit"), 10),
               *((name, value, 8) for name, value in res),
               ("vida", delta("Life"), 20), ("escudo", delta("EnergyShield"), 30),
               ("velocidad", speed, 5), ("bloqueo", delta("BlockChance"), 4),
               ("% vida efectiva", ehp, 5)]
    gains = [f"{v:+.0f} {k}" for k, v, threshold in changes if v >= threshold]
    losses = [f"{v:+.0f} {k}" for k, v, threshold in changes
              if v <= -threshold or (v < 0 and k in ("espíritu", "fuego", "hielo", "rayo", "caos"))]
    if decisive:
        # EHP already incorporates life, ES and mitigation. Don't count those gains twice.
        has_ehp = base.get("TotalEHP", 0) > 0 and after.get("TotalEHP", 0) > 0
        defence = ehp if has_ehp else (
            100 * (delta("Life") + delta("EnergyShield")) / max(1, base["Life"] + base["EnergyShield"])
        )
        # Tolerate small resistance losses, but keep reservations and avoid large holes.
        breaks_build = (levels < 0 or delta("Spirit") < 0 or defence <= -5 or dps <= -5
                        or any(v <= -8 for _, v in res))
        benefit = (defence >= 5 or levels > 0 or delta("Spirit") >= 10 or dps >= 5
                   or speed >= 5 or delta("BlockChance") >= 4 or any(v >= 8 for _, v in res))
        upgrade = benefit and not breaks_build
        if breaks_build:
            facts = losses[:2]
        else:
            facts = gains[:1] + losses[:1]
        if not facts and benefit:
            facts = [f"{defence:+.0f}% defensas"]
        return (2 if upgrade else -1, f"{tag} · " + (" / ".join(facts) or "sin mejora clara"))
    # Losing a reservation or a minion level matters even if effective HP went up.
    if gains and not losses:
        return (2, f"{tag} · " + " / ".join(gains[:2]))
    if gains:
        return (1, f"{tag} · {gains[0]} / {losses[0]}")
    if not losses:
        return (0, f"{tag} · sin mejora clara")
    return (-1, f"{tag} · {losses[0]}")


def _direct_action(item, raw, fallback, reason, upgrade=False):
    """Choose an action on the copied drop only. Never execute it."""
    rarity, kind = item.get("rarity"), item.get("item_class")
    if upgrade:
        return Advice("G", reason)
    if rarity == "Unique" or fallback.code == "P":
        return Advice("P", "Único o mod especial · " + reason)
    if kind not in GEAR or rarity not in ("Normal", "Magic", "Rare"):
        return fallback
    if (item.get("sockets") or item.get("quality", 0) > 0
            or re.search(r"(?im)^(?:Engarces|Sockets):[ \t]*\S|^(?:Calidad|Quality):[ \t]*\+?[1-9]", raw)):
        return Advice("R", "Calidad o engarces · " + reason, decisive=True)
    return Advice("D" if rarity == "Rare" else "V", reason, decisive=True)


def assess(raw, english, build, calc, profile):
    """Rank the legal slots, including empty slots, against one consistent PoB metric."""
    def review(reason):
        return {**asdict(Advice("?", reason)), "market": False}

    item = parse_single_item(english) if english else {}
    if (re.search(r"(?im)^(sin identificar|no identificado|unidentified)\s*$", raw)
            or (item.get("properties") or {}).get("unidentified")):
        return review("Identifica el objeto primero")
    if not english:
        # A late CLI translation can still change the comparison card. Never discard from a header.
        return review("Traducción incompleta · revisa la comparación")
    if not profile:
        return review("Sin perfil vinculado a esta build")
    level = int((build or {}).get("level") or 0)
    if profile.get("stale") or level < profile.get("level", 0):
        return review(f"PoB {level}* · actualiza la captura antes de decidir")
    if not (build or {}).get("variants"):
        return review("Falta la build de PoB")
    required = re.search(r"(?im)^(?:Requires:?[ \t]+)?Level:?[ \t]+(\d+)", english)
    if required and int(required[1]) > level:
        return review(f"PoB {level} · requiere nivel {required[1]}")

    traits = build_traits(build, profile)
    metric = damage_key(calc, {**profile, "traits": traits})
    minions = "minion" in traits or metric == "MinionDPS"
    fallback = recommend(english, minions=minions)
    if item.get("item_class") not in GEAR and item.get("rarity") != "Unique":
        return {**asdict(fallback), "market": False}
    direct = profile.get("decisive") is True
    market = bool(trade_spec(item, profile.get("league")) and trade_price.price_check_enabled())
    prefix = f"PoB {level} · "
    choices = []
    uncertain = False
    if calc and calc.get("ok") and not calc.get("unsupported"):
        gear = {it.get("slot"): it for it in items_in_use(build["variants"][0])}
        for row in calc.get("slots", []):
            slot = _paperdoll_slot_in_use(row.get("slot"))
            if not slot:
                continue
            equipped = gear.get(slot)
            if bool(equipped) != bool(row.get("equipped")):
                uncertain = True
                continue
            option = _swap(calc.get("base", {}), row, equipped or {}, item, metric, direct, minions=minions)
            if not option:
                uncertain = True
                continue
            stats = row["stats"]
            choices.append((*option, slot, stats.get("TotalEHP", 0), stats.get(metric, 0), not equipped))
    preferred = None
    if not choices:
        advice = (Advice("P", "Único o mod especial · verifica el precio")
                  if fallback.code == "P" else Advice("?", prefix + "comparación incompleta"))
    else:
        rank, reason, preferred, _, _, empty = max(choices, key=lambda x: (x[0], x[3], x[4], x[5]))
        weapon = preferred in ("mainHand", "offHand")
        if not metric and (weapon or minions or profile.get("focus") in ("minion", "player")):
            advice = Advice("?", prefix + "falta el daño seleccionado en PoB")
        elif rank != 2 and (empty or uncertain):
            advice = Advice("?", prefix + reason + " · revisa las ranuras")
        elif direct:
            advice = _direct_action(item, raw, fallback, prefix + reason, upgrade=rank == 2)
        else:
            code = "G" if rank == 2 else "?"
            if rank == -1:
                code = fallback.code if fallback.code in ("V", "R", "D") else "M"
            advice = Advice(code, prefix + reason)
    if not direct and not market and advice.code in ("D", "R", "V") and item.get("rarity") != "Normal":
        advice = Advice("?", advice.reason)
    return {**asdict(advice), "market": market, "slot": preferred,
            "needs_price": item.get("rarity") != "Normal"}
