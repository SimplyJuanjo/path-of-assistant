"""Read a compact, session-scoped snapshot from the local Path of Assistant backend."""

from __future__ import annotations

import http.client
import json
import re
from typing import Any

from app.tools.equip_compared import default_api_base

_LOCAL_API = re.compile(r"http://(127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})/?", re.I)
_MAX_BYTES = 4 * 1024 * 1024


def _error(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": code, "message": message}


def _fields(data: dict, *keys: str) -> dict:
    """Keep only named scalar fields. New fields in the HUD response stay local by default."""
    return {k: data[k] for k in keys if isinstance(data.get(k), (str, int, float))}


def _names(entries: list) -> list[str]:
    return [entry["name"] for entry in entries[:24] if isinstance(entry, dict) and isinstance(entry.get("name"), str)]


def _item(item: dict) -> dict:
    out = _fields(item, "name", "slot", "base_type", "item_class", "rarity", "item_level", "quality")
    mods = item.get("mods") or item.get("modifiers") or []
    out["modifiers"] = [s for s in mods[:18] if isinstance(s, str)]
    dps = _fields(item.get("dps") or {}, "total_dps", "physical_dps", "elemental_dps", "chaos_dps")
    if dps:
        out["weapon_dps"] = dps
    return out


def _build(build: dict) -> dict:
    out = _fields(build, "class_name", "ascendancy", "level", "weapon_set")
    stats = build.get("pob_stats") or {}
    out["pob_stats"] = {
        "offence": _fields(stats.get("offence") or {}, "dps", "dps_source", "crit_chance", "hit_chance"),
        "defence": _fields(stats.get("defence") or {}, "life", "energy_shield", "mana", "spirit",
                           "armour", "evasion", "block_chance", "ehp"),
        "resistances": _fields(stats.get("resistances") or {}, "fire", "cold", "lightning", "chaos",
                               "fire_overcap", "cold_overcap", "lightning_overcap", "chaos_overcap"),
    }
    out["items"] = [_item(i) for i in (build.get("items") or [])[:24]]
    out["swap_items"] = [_item(i) for i in (build.get("swap_items") or [])[:8]]
    out["skills"] = [
        {**_fields(s, "name", "level", "quality"), "supports": _names(s.get("supports") or [])}
        for s in (build.get("skills") or [])[:24]
    ]
    for kind in ("keystones", "notables"):
        out[kind] = _names(build.get(kind) or [])
    out["selected_ids"] = [node for node in (build.get("selected_ids") or []) if str(node).isdigit()]
    return out


def _comparison(card: dict) -> dict:
    out = _fields(card, "matched_slot", "verdict", "character_pending")
    for key in ("candidate", "equipped"):
        out[key] = _item(card[key]) if card.get(key) else None
    out["warnings"] = [w for w in (card.get("warnings") or [])[:12] if isinstance(w, str)]
    deltas = card.get("deltas") or {}
    out["weapon_dps"] = _fields(deltas.get("dps") or {}, "candidate_total", "equipped_total", "diff", "pct")
    char = deltas.get("character") or {}
    if char:
        out["character"] = _fields(
            char, "dps_stat", "dps_before", "dps_after", "dps_pct", "life_before", "life_after",
            "energy_shield_before", "energy_shield_after", "ehp_before", "ehp_after",
        )
        resistances = char.get("resistances") or {}
        out["character"]["resistances"] = {
            k: _fields(resistances[k], "before", "after")
            for k in ("fire", "cold", "lightning", "chaos") if k in resistances
        }
        out["character"]["unsupported"] = [s for s in (char.get("unsupported") or [])[:18] if isinstance(s, str)]
    else:
        out["character_unavailable"] = _fields(card.get("character_unavailable") or {}, "code")
    return out


def overlay_context(session_id: str) -> dict[str, Any]:
    """Read one session. Never follow redirects, forward a proxy or return raw server data."""
    if not isinstance(session_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", session_id):
        return _error("invalid_session", "Supply the Path of Assistant session ID for this chat.")
    address = _LOCAL_API.fullmatch(default_api_base())
    if not address or not 1 <= int(address[2]) <= 65535:
        return _error("bad_api_address", "The Path of Assistant address must be a local HTTP server with a valid port.")
    host = "::1" if address[1] == "[::1]" else "127.0.0.1"
    connection = http.client.HTTPConnection(host, int(address[2]), timeout=4)
    try:
        connection.request("GET", f"/api/overlay/state?session_id={session_id}")
        response = connection.getresponse()
        if response.status != 200:
            return _error("server_error", f"Path of Assistant answered HTTP {response.status}.")
        raw = response.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            return _error("response_too_large", "Overlay state exceeds the size limit.")
        state = json.loads(raw)
        # A missing ID can cause /overlay/state to fall back to another character.
        if (state.get("active_session") or {}).get("id") != session_id:
            return _error("session_not_found", "This chat has no matching Path of Assistant session.")
        log = state["client_log"]
        build = state.get("build")
        card = state.get("latest_comparison")
        same_session = bool(card and card.get("session_id") == session_id)
        return {
            "ok": True,
            "session_id": session_id,
            "overlay_running": state.get("overlay_running") is True,
            "client_log": _fields(log, "found", "zone", "area_level", "character_class", "character_level", "last_event_at"),
            "build": _build(build) if build else None,
            "character_sync": _fields(state.get("character_sync") or {}, "source", "snapshot_at", "updated_at", "state", "message"),
            "actual_character": _build(state["actual_character"]) if state.get("actual_character") else None,
            "latest_comparison": _comparison(card) if same_session else None,
            "latest_comparison_at": _fields(state, "latest_comparison_at").get("latest_comparison_at") if same_session else None,
        }
    except (http.client.HTTPException, OSError):
        return _error("backend_unreachable", "Start the Path of Assistant overlay or local app and try again.")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return _error("unexpected_response", "The local server did not return valid overlay state.")
    finally:
        connection.close()
