"""Read a complete PoB2 character response without retaining the API envelope or account details."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

_MAX_BYTES = 8 * 1024 * 1024


class SnapshotError(Exception):
    """Only a short code may reach logs or the UI, never the response or file path."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Snapshot:
    character: dict = field(repr=False)
    fingerprint: str
    identity: str
    name: str = field(repr=False)
    league: str = field(repr=False)
    mtime: float


def _digest(data: object) -> str:
    try:
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise SnapshotError("invalid") from None
    return hashlib.sha256(canonical.encode()).hexdigest()


def _text(data: dict, key: str) -> str:
    if key not in data:
        raise SnapshotError("partial")
    value = data[key]
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise SnapshotError("invalid")
    return value


def character_identity(character: dict) -> str:
    """Opaque selection key usable with both a list entry and a full character."""
    if not isinstance(character, dict):
        raise SnapshotError("invalid")
    realm = _text(character, "realm") if "realm" in character else "poe2"
    return _digest(["poe2-character", realm, _text(character, "league"), _text(character, "id")])


# Fields used by PoB2's ImportTab, including nested support gems, runes and rolled modifiers.
# Keep mod IDs but omit individual item IDs, images, gem help text and account metadata.
_ITEM = set("""
    inventoryId x y socket name baseType typeLine frameType ilvl quality level support gemSkill
    weaponSet weaponSets weaponSetId duplicated mirrored corrupted sanctified doubleCorrupted
    fractured desecrated mutated properties requirements weaponRequirements grantedSkills
    sockets socketedItems gemSockets type group values mods implicitMods explicitMods
    enchantMods runeMods flavourText description flags crafted
""".split())
_MOD = {"id", "stats", "implicit", "explicit", "enchant", "fractured", "crafted", "desecrated", "mutated"}
_PASSIVES = set("""
    hashes specialisations alternate_ascendancy skill_overrides name mastery_effects quest_stats
    jewel_data subgraph groups nodes orbit orbitIndex skills proxy group expansionJewel index size
""".split())


def _project(value, fields: set[str], depth: int = 0):
    if depth > 24:
        raise SnapshotError("invalid")
    if isinstance(value, list):
        return [_project(child, fields, depth + 1) for child in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, child in value.items():
        if not isinstance(key, str):
            raise SnapshotError("invalid")
        tree_key = fields is _PASSIVES and (key.isdecimal() or (key.startswith("set") and key[3:].isdecimal()))
        if key not in fields and not tree_key:
            continue
        if key == "stats" and isinstance(child, dict):
            result[key] = {k: v for k, v in child.items() if type(v) in (int, float)}
        elif child is not None:
            result[key] = _project(child, _MOD if key == "mods" else fields, depth + 1)
    return result


def _nodes(values) -> list[int]:
    if not isinstance(values, list) or any(type(node) is not int for node in values):
        raise SnapshotError("invalid")
    return sorted(values)


def parse_snapshot(payload: dict, mtime: float) -> Snapshot:
    """Validate the same API response in memory or from PoB2's latest response file."""
    if isinstance(payload, list) or (isinstance(payload, dict) and "characters" in payload):
        raise SnapshotError("list")
    if not isinstance(payload, dict) or not isinstance(payload.get("character"), dict):
        raise SnapshotError("invalid")
    source = payload["character"]
    if not {"level", "equipment", "skills", "jewels", "passives"} <= source.keys():
        raise SnapshotError("partial")
    if type(source["level"]) is not int or not 1 <= source["level"] <= 100:
        raise SnapshotError("invalid")
    passive = source["passives"]
    if not isinstance(passive, dict) or "hashes" not in passive:
        raise SnapshotError("partial")
    tree = _project(passive, _PASSIVES)
    tree["hashes"] = _nodes(passive["hashes"])
    sets = tree.get("specialisations", {})
    if not isinstance(sets, dict):
        raise SnapshotError("invalid")
    tree["specialisations"] = {key: _nodes(nodes) for key, nodes in sets.items()}
    tree.setdefault("skill_overrides", {})
    character = {"class": _text(source, "class"), "level": source["level"], "passives": tree}
    for key in ("equipment", "skills", "jewels"):
        items = source[key]
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise SnapshotError("invalid")
        character[key] = _project(items, _ITEM)
    if not isinstance(mtime, (int, float)) or not math.isfinite(mtime):
        raise SnapshotError("invalid")
    # Gear position is encoded by inventoryId and x. Skill order can select the main skill.
    semantic = {**character, "equipment": sorted(character["equipment"], key=_digest),
                "jewels": sorted(character["jewels"], key=_digest)}
    return Snapshot(
        character=character, fingerprint=_digest(semantic), identity=character_identity(source),
        name=_text(source, "name"), league=_text(source, "league"), mtime=float(mtime),
    )


def read_snapshot(path: Path) -> Snapshot:
    """Reject partial writes or replacements. The next poll can retry without changing builds."""
    try:
        before = path.lstat()
    except FileNotFoundError:
        raise SnapshotError("missing") from None
    except OSError:
        raise SnapshotError("unreadable") from None
    if not stat.S_ISREG(before.st_mode):
        raise SnapshotError("invalid")
    if before.st_size > _MAX_BYTES:
        raise SnapshotError("too_large")
    try:
        with path.open("rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                raise SnapshotError("unstable")
            raw = stream.read(_MAX_BYTES + 1)
        after = path.lstat()
    except FileNotFoundError:
        raise SnapshotError("unstable") from None
    except OSError:
        raise SnapshotError("unreadable") from None
    if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
            or before.st_size != after.st_size or len(raw) != before.st_size):
        raise SnapshotError("unstable")
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except json.JSONDecodeError as exc:
        truncated = exc.pos >= len(exc.doc.rstrip()) or exc.msg.startswith("Unterminated")
        raise SnapshotError("partial" if truncated else "invalid") from None
    except (UnicodeError, RecursionError, ValueError):
        raise SnapshotError("invalid") from None
    return parse_snapshot(payload, after.st_mtime)
