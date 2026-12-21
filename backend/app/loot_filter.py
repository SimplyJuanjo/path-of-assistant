"""One opt-in, local PoE2 filter. Only accepted character snapshots can drive it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
from pathlib import Path

from app.loot_filter_rules import render_filter
from app.pob_parser import _get_windows_documents_dirs
from app.weapon_dps import load_weapon_bases

FILENAME = "PoA-Huntress.filter"
MAX_AGE = 6 * 60
MIN_SPACING = 60
_MAX_BYTES = 2 * 1024 * 1024
_SLOTS = ("amulet", "boots", "ring", "bow", "quiver")


class FilterError(Exception):
    """Short, displayable failure. Never include a path or the raw character."""


def game_folder() -> Path | None:
    for docs in _get_windows_documents_dirs():
        folder = docs / "My Games" / "Path of Exile 2"
        if folder.is_dir():
            return folder
    return None


def _item_type(item: dict, kind: str) -> bool:
    # Magic names in exported PoB2 XML can include both an affix and a suffix.
    for field in ("item_class", "base_type", "name"):
        value = str(item.get(field) or "")
        if not value:
            continue
        if re.search(r"\b" + kind + r"\b", value, re.I):
            return True
        if kind == "bow" and any(
            data["type"] == "Bow" and base.lower() in value.lower()
            and re.search(r"\b" + re.escape(base) + r"\b", value, re.I)
            for base, data in load_weapon_bases().items()
        ):
            return True
    return False


def profile_for(build: dict) -> dict | None:
    variants = build.get("variants")
    level = str(build.get("level", ""))
    if (build.get("local_changes") or not level.isdecimal() or not 1 <= int(level) <= 100
            or not variants or not isinstance(variants[0], dict)):
        return None
    gear = variants[0]
    if not all(isinstance(gear.get(key), list) for key in ("items", "swap_items")):
        return None
    items = gear["items"] + gear["swap_items"]
    if not items or not all(isinstance(i, dict) and i.get("slot") for i in items):
        return None
    slots = {i["slot"]: i for i in items}
    hands = ("", "Swap", "Set3")
    bows = {suffix for suffix in hands if _item_type(slots.get("mainHand" + suffix, {}), "bow")}
    quiver = any(_item_type(slots.get("offHand" + suffix, {}), "quiver") for suffix in (bows or hands))
    present = {
        "amulet": "amulet" in slots, "boots": "boots" in slots,
        "ring": {"leftRing", "rightRing"} <= slots.keys(),
        "bow": bool(bows), "quiver": quiver,
    }
    return {"level_band": min(int(level) // 10, 9) * 10, "bow": bool(bows),
            "missing": sorted(k for k, v in present.items() if not v)}


def _signals(profile: dict) -> dict:
    return {"level_band": profile["level_band"], **{k: k in profile["missing"] for k in _SLOTS}}


def _stabilize(state: dict, preview: dict, stamp: float) -> dict:
    """Two spaced observations to emphasize a gap, three to retire an emphasis or bow."""
    if stamp - state["seen"] > MAX_AGE:
        state["pending"] = {}
    state["seen"] = stamp
    current, incoming = _signals(state["profile"]), _signals(preview)
    pending = state["pending"]
    for key, value in incoming.items():
        if value == current[key]:
            pending.pop(key, None)
            continue
        prior = pending.get(key, {})
        count = prior.get("count", 0) + 1 if prior.get("value") == value else 1
        retiring = value if key == "bow" else not value
        needed = 3 if key != "level_band" and retiring else 2
        if count < needed:
            pending[key] = {"value": value, "count": count}
        else:
            current[key] = value
            pending.pop(key, None)
    missing = sorted(k for k in _SLOTS if current[k])
    return {"level_band": current["level_band"], "bow": "bow" not in missing, "missing": missing}


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _read(path: Path) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
        raise FilterError("El archivo no es una copia normal del asistente. No se ha tocado.")
    return path.read_bytes()


def _write(path: Path, data: bytes, *, check: str | None = None) -> None:
    """Stage next to the destination. Never take ownership of an existing filter."""
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(out.name)
    try:
        with out:
            out.write(data)
        if path.name == FILENAME:
            if check is None:
                # The destination must still be absent, even on a concurrent first install.
                if os.name == "nt":
                    os.rename(tmp, path)
                else:
                    os.link(tmp, path)
                return
            if _digest(_read(path)) != check:
                raise FilterError("El filtro cambió en disco. Se conservan tus cambios.")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class LootFilter:
    def __init__(self, store, data: Path | None = None, folder=game_folder):
        self.store = store
        self.folder = folder
        self.data = data or Path(__file__).resolve().parents[1] / "data" / "loot_filter"
        self.state_path = self.data / "state.json"
        self.backup = self.data / "previous.filter"
        self._lock = threading.Lock()

    def _state(self) -> dict:
        raw = _read(self.state_path)
        if raw is None:
            return {}
        try:
            state = json.loads(raw)
            if isinstance(state, dict) and {"session_id", "owner", "revision", "profile", "seen",
                                            "pending", "enabled", "updated_at"} <= state.keys():
                return state
        except ValueError:
            pass
        raise FilterError("No se pudo verificar el estado del filtro. Se conserva el archivo.")

    def _save(self, state: dict) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        _write(self.state_path, json.dumps(state, sort_keys=True).encode())

    @staticmethod
    def _owner(link: dict | None) -> str | None:
        if link:
            return _digest(json.dumps([link["identity"], link["league"]]).encode())
        return None

    @staticmethod
    def _preview(link: dict | None) -> dict | None:
        if link and link.get("snapshot_at"):
            build = link.get("build") or {}
            if build.get("url") == "pob2://linked/" + link["identity"]:
                return profile_for(build)
        return None

    def _status(self, sid: str, link: dict | None, state: dict, target: Path | None) -> dict:
        stamp = (link or {}).get("snapshot_at")
        preview = self._preview(link)
        same = bool(link and state.get("session_id") == sid and state.get("owner") == self._owner(link))
        enabled = same and state["enabled"]
        revision = _digest(_read(target)) if target else None
        conflict = bool(target and revision is not None and revision != state.get("revision"))
        installed = bool(same and revision and not conflict)
        previous = state.get("previous")
        can_restore = bool(installed and previous and _digest(_read(self.backup)) == previous["revision"])
        blocked = False
        if not link:
            message = "Vincula el personaje en Build & HUD para preparar el filtro."
        elif not target:
            message = "No se encontró la carpeta de filtros de PoE2 en Documentos."
        elif conflict:
            message = "Hay una edición externa. Se conserva. Renombra esa copia antes de volver a activar."
        elif state.get("enabled") and not same and self._owner(
                self.store.pob_link(state["session_id"])) == state["owner"]:
            blocked = True
            message = "Otro chat controla el filtro. Pausa allí las actualizaciones primero."
        elif not preview:
            message = "Esperando una captura completa de tu personaje real en PoB2."
        elif not -10 <= time.time() - stamp <= MAX_AGE:
            message = "Captura antigua. Esperando datos recientes de PoB2."
        elif enabled and not installed:
            message = "Falta la copia en disco. Pausa y vuelve a activar para recuperarla."
        elif enabled and state["pending"]:
            message = "Esperando otra captura para confirmar los cambios de equipo o nivel."
        elif enabled:
            message = "Actualización automática en disco. Recarga en el juego para aplicar los cambios."
        elif installed:
            message = "Actualizaciones pausadas. Se conserva la copia en disco."
        else:
            message = "Se creará una copia independiente en la carpeta de filtros del juego."
        return {
            "enabled": enabled, "can_enable": bool(target and not enabled and not blocked and not conflict and preview
                                                   and -10 <= time.time() - stamp <= MAX_AGE),
            "installed": installed, "can_restore": can_restore, "conflict": conflict,
            "message": message, "name": (link or {}).get("name"),
            "level": int(link["build"]["level"]) if preview else None,
            "snapshot_at": stamp, "filename": FILENAME, "pending": bool(enabled and state["pending"]),
            "updated_at": state.get("updated_at") if installed else None,
            "revision": revision if installed else None, "profile": state.get("profile") if installed else None,
            "preview": preview,
        }

    def _apply(self, target: Path, state: dict, profile: dict, remember: bool, *, restore=False) -> bool:
        previous = {"revision": state.get("revision"), "profile": state.get("profile")}
        old = _read(target)
        if old is not None and _digest(old) != state.get("revision"):
            raise FilterError("Se conservó una edición externa del filtro.")
        if restore:
            content = _read(self.backup)
            if not content or _digest(content) != state["previous"]["revision"]:
                raise FilterError("La copia de seguridad no es válida.")
        else:
            content = render_filter(profile["level_band"], set(profile["missing"]), profile["bow"]).encode("utf-8")
        if not content or len(content) > _MAX_BYTES:
            raise FilterError("No se ha podido generar un filtro válido.")
        state["profile"] = profile
        if content == old:
            return False
        self.data.mkdir(parents=True, exist_ok=True)
        if old is not None and remember:
            _write(self.backup, old)
            state["previous"] = previous
        _write(target, content, check=_digest(old))
        state.update(revision=_digest(content), updated_at=time.time())
        return True

    def request(self, sid: str, action: str | None = None) -> dict:
        with self._lock:
            state = self._state()
            link = self.store.pob_link(sid)
            folder = self.folder()
            target = folder / FILENAME if folder else None
            status = self._status(sid, link, state, target)
            if action is None:
                return status
            if action == "disable" and status["enabled"]:
                state.update(enabled=False, pending={})
            elif action == "enable" and status["can_enable"] and not status["enabled"]:
                # An explicit activation starts a new baseline, never a cross-character rollback.
                if not status["installed"]:
                    state.pop("previous", None)
                state.update(session_id=sid, owner=self._owner(link), seen=link["snapshot_at"],
                             pending={}, enabled=True)
                self._apply(target, state, status["preview"], status["installed"])
            elif action == "restore" and status["can_restore"]:
                state.update(enabled=False, pending={})
                self._apply(target, state, state["previous"]["profile"], True, restore=True)
            else:
                raise FilterError(status["message"])
            self._save(state)
            return self._status(sid, link, state, target)

    def observe(self, sid: str) -> bool:
        """Called only after a real snapshot was accepted, including unchanged fingerprints."""
        with self._lock:
            state = self._state()
            if not state.get("enabled") or sid != state["session_id"]:
                return False
            link = self.store.pob_link(sid)
            if not link or self._owner(link) != state["owner"]:
                return False
            stamp = link["snapshot_at"]
            if (not stamp or stamp - state["seen"] < MIN_SPACING
                    or not -10 <= time.time() - stamp <= MAX_AGE):
                return False
            preview = self._preview(link)
            folder = self.folder()
            if not preview or not folder:
                return False
            target = folder / FILENAME
            if _digest(_read(target)) != state["revision"]:
                return False
            profile = _stabilize(state, preview, stamp)
            changed = profile != state["profile"] and self._apply(target, state, profile, True)
            self._save(state)
            return changed
