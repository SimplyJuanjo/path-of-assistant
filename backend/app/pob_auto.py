"""Refresh a linked PoE 2 character, independently of zone, level and saved XML."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import stat
import time
from pathlib import Path
from typing import Callable

from app.config import get_settings
from app.app_settings import _read
from app.tools.trade_price import SETTINGS_FILE
from app.pob_engine import find_pob2_install, pob_engine
from app.pob_parser import cache_build_xml, parse_pob_xml
from app.pob_snapshot import Snapshot, SnapshotError, parse_snapshot, read_snapshot
from app.poe_character_api import CharacterAPI, CharacterAPIError
from app.sessions import SessionStore

log = logging.getLogger(__name__)
API_INTERVAL = 120
POLL_INTERVAL = 2
MESSAGES = {
    "off": "Vincula la última importación completa de PoB2 a este chat.",
    "waiting": "Esperando una importación completa en PoB2. No hace falta guardar.",
    "syncing": "Calculando el personaje con PoB2…",
    "ready": "Última importación de PoB2. Importa de nuevo en PoB2 para obtener datos más recientes.",
    "simulation": "Simulación conservada. El chat también recibe el personaje real por separado.",
    "other_character": "La última respuesta pertenece a otro personaje o liga. Se conserva la anterior.",
    "manual_build": "Hay otra build en esta sesión. Usa un chat sin build para vincular el personaje.",
    "stale": "La respuesta es anterior a la última sincronización. Se conserva la más reciente.",
    "error": "No se pudo importar la respuesta con PoB2. Se conserva la última build válida.",
    "authorization": "La descarga requiere autorización. Puedes seguir usando las importaciones locales.",
    "rate_limited": "GGG ha pedido una pausa. Se respetará el plazo antes de volver a consultar.",
    "unavailable": "Sin respuesta del servidor. Se conserva la última build y se reintentará más tarde.",
}


def _response_mtime(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        info = path.lstat()
    except (OSError, ValueError):
        return None
    return info.st_mtime_ns if stat.S_ISREG(info.st_mode) else None


def response_path() -> Path | None:
    directory = find_pob2_install()
    standard = directory / "poe_api_response.json" if directory else None
    extra = get_settings().pob2_auto_response_dir.strip()
    if not extra:
        return standard
    snapshot = Path(extra) / "poe_character_snapshot.json"
    snapshot_mtime = _response_mtime(snapshot)
    if snapshot_mtime is None:
        return standard
    standard_mtime = _response_mtime(standard)
    # Prefer the usual response on a tie. The selected file still goes through read_snapshot.
    return snapshot if standard_mtime is None or snapshot_mtime > standard_mtime else standard


def _convert(snapshot: Snapshot) -> dict:
    xml = pob_engine.import_character(snapshot.character)
    build = parse_pob_xml(xml, source_url=f"pob2://linked/{snapshot.identity}")
    if str(build.get("level")) != str(snapshot.character["level"]) or not build.get("variants"):
        raise ValueError("Incomplete character import")
    path = cache_build_xml(xml)
    if not path:
        raise ValueError("Failed to cache the character XML")
    build["pob_xml_path"] = path
    return build


class CharacterSync:
    def __init__(self, store: SessionStore, change_lock: asyncio.Lock, memory: Callable,
                 publish: Callable, *, path=response_path, convert=_convert, api=None, on_snapshot=None):
        self.store = store
        self.change_lock = change_lock
        self.memory = memory
        self.publish = publish
        self.on_snapshot = on_snapshot
        self.path = path
        self.convert = convert
        self.api = api or CharacterAPI()
        self.api_session: str | None = None
        self.next_request = 0.0
        self.states: dict[str, str] = {}
        self._seen: dict[str, tuple] = {}
        self._retry_after: dict[str, tuple] = {}
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._profile_signature = None

    def _local(self) -> Snapshot:
        path = self.path()
        if not path:
            raise SnapshotError("missing")
        return read_snapshot(path)

    def _signature(self):
        path = self.path()
        if not path:
            return None
        try:
            stat = path.stat()
            return (path, stat.st_mtime_ns, stat.st_size, stat.st_ino)
        except OSError:
            return None

    def summary(self, sid: str, link: dict) -> dict:
        state = self.states.get(sid, "ready" if link.get("snapshot_at") else "waiting")
        source = link["source"]
        message = MESSAGES[state]
        if state == "ready" and source == "pob_auto":
            message = ("Última captura automática de PoB2. Con Auto-refresh activo, PoB2 consulta "
                       "cada 2 minutos salvo pausas del servidor. Comprueba la antigüedad de la foto.")
        if state == "ready" and source == "api":
            message = ("Última consulta a GGG. Actualización periódica activa."
                       if self.api.authorized and sid == self.api_session
                       else "Última consulta a GGG. Autoriza de nuevo para reanudar las descargas.")
        if state == "authorization" and self.api_session == sid and self.api.last_error:
            message = "La autorización no se completó. Vuelve a autorizar para reanudar las descargas."
        return {"source": source, "state": state, "message": message,
                "snapshot_at": link["snapshot_at"], "updated_at": link["updated_at"]}

    async def status(self, sid: str) -> dict:
        session = self.store.get_session(sid, False, True)
        if not session:
            raise KeyError(sid)
        link = self.store.pob_link(sid)
        candidate = None
        state = "off"
        if not link:
            try:
                snap = await asyncio.to_thread(self._local)
                build = session.get("loaded_build")
                if build and build.get("url") != f"pob2://linked/{snap.identity}":
                    state = "manual_build"
                else:
                    candidate = {"name": snap.name, "league": snap.league, "identity": snap.identity}
            except SnapshotError:
                state = "waiting"
        info = self.summary(sid, link) if link else {
            "state": state, "message": MESSAGES[state], "source": "local",
            "snapshot_at": None, "updated_at": None,
        }
        return {**info, "enabled": bool(link), "candidate": candidate,
                "name": link["name"] if link else None, "league": link["league"] if link else None,
                "api_configured": self.api.configured, "authorized": self.api_session == sid and self.api.authorized}

    async def link(self, sid: str, identity: str) -> None:
        async with self._lock:
            snap = await asyncio.to_thread(self._local)
            if identity != snap.identity:
                raise ValueError(MESSAGES["other_character"])
            async with self.change_lock:
                if not self.store.link_character(sid, snap.identity, snap.name, snap.league):
                    raise ValueError("Esta sesión ya tiene un vínculo u otra build.")
            self.states[sid] = "syncing"
            self._seen.pop(sid, None)
            self._retry_after.pop(sid, None)
            self._wake.set()

    async def unlink(self, sid: str) -> None:
        async with self._lock:
            self.store.unlink_character(sid)
            self._seen.pop(sid, None)
            self._retry_after.pop(sid, None)
            self.states.pop(sid, None)
            if self.api_session == sid:
                self.api_session = None
                await self.api.close()

    async def authorize(self, sid: str) -> None:
        async with self._lock:
            if not self.store.pob_link(sid) or self.api_session not in (None, sid):
                raise ValueError("La autorización se asocia a un solo chat vinculado.")
            await self.api.authorize()
            self.api_session = sid
            self.states[sid] = "authorization"
            self._wake.set()

    async def _apply(self, link: dict, snap: Snapshot, source: str) -> None:
        sid = link["session_id"]
        if snap.identity != link["identity"] or snap.league != link["league"]:
            self.states[sid] = "other_character"
            return
        if snap.mtime < (link["snapshot_at"] or 0):
            self.states[sid] = "stale"
            return
        if snap.fingerprint == link["fingerprint"]:
            build = self.store.pob_link(sid)["build"]
        else:
            self.states[sid] = "syncing"
            build = await asyncio.to_thread(self.convert, snap)
        async with self.change_lock:
            state = self.store.save_character_snapshot(sid, snap, source, build, self.memory(build))
            if state == "unchanged":
                session = self.store.get_session(sid, False, True)
                simulated = ((session or {}).get("loaded_build") or {}).get("local_changes")
                self.states[sid] = "simulation" if simulated else "ready"
            else:
                self.states[sid] = state
                if state in ("ready", "simulation"):
                    self.publish(sid, build, state == "simulation")
        # A fresh download can confirm an earlier equipment change without changing the build.
        if self.on_snapshot and state in ("ready", "simulation", "unchanged"):
            try:
                await self.on_snapshot(sid)
            except Exception:
                log.warning("Snapshot listener failed; the imported character is unaffected")

    async def _poll_link(self, link: dict) -> None:
        sid = link["session_id"]
        if self.api_session == sid and self.api.authorized:
            now = time.monotonic()
            if now < self.next_request:
                return
            self.next_request = now + API_INTERVAL
            try:
                payload = await self.api.fetch(link["name"])
                snap = parse_snapshot(payload, time.time())
                del payload
            except CharacterAPIError as exc:
                self.next_request = max(self.next_request, time.monotonic() + exc.retry_after)
                if exc.code in ("not_authorized", "forbidden", "auth_failed"):
                    await self.api.close()
                    self.api_session = None
                    self.states[sid] = "authorization"
                else:
                    self.states[sid] = "rate_limited" if exc.code == "rate_limited" else "unavailable"
                return
            await self._apply(link, snap, "api")
            return
        signature = await asyncio.to_thread(self._signature)
        if not signature:
            self._seen.pop(sid, None)
            self.states[sid] = "waiting"
            return
        if self._seen.get(sid) == signature:
            return
        previous, deadline = self._retry_after.get(sid, (None, 0))
        if previous == signature and time.monotonic() < deadline:
            return
        try:
            snap = await asyncio.to_thread(self._local)
        except SnapshotError as exc:
            self.states[sid] = "waiting"
            if exc.code not in ("unstable", "unreadable", "missing"):
                self._seen[sid] = signature
            return
        # A bad import must not restart the engine every two seconds.
        self._retry_after[sid] = (signature, time.monotonic() + 60)
        # A newer manual import can arrive between two periodic snapshots.
        source = "pob_auto" if signature[0].name == "poe_character_snapshot.json" else "local"
        await self._apply(link, snap, source)
        self._retry_after.pop(sid, None)
        self._seen[sid] = signature

    async def _link_inventory_import(self, links: list[dict]) -> None:
        """One-time opt-in migration from a named public profile to the fork's first full snapshot."""
        folder = get_settings().pob2_auto_response_dir.strip()
        if not folder:
            return
        path = Path(folder) / "poe_character_snapshot.json"
        stamp = _response_mtime(path)
        if not stamp or stamp == self._profile_signature:
            return
        profile = _read(SETTINGS_FILE).get("inventory_profile") or {}
        sid = profile.get("session")
        since = profile.get("auto_link_after")
        if not sid or not since or any(link["session_id"] == sid for link in links):
            return
        session = self.store.get_session(sid, False, True)
        old = (session or {}).get("loaded_build") or {}
        if (not old.get("inventory_remote") or old.get("local_changes") or not profile.get("file")
                or old.get("local_file") != profile["file"]):
            return
        try:
            snap = await asyncio.to_thread(read_snapshot, path)
        except SnapshotError:
            return
        self._profile_signature = stamp
        if (snap.mtime < since or snap.name != profile.get("name") or snap.league != profile.get("league")
                or snap.character["level"] < max(int(old.get("level") or 0), int(profile.get("level") or 0))
                or not snap.character["equipment"] or not snap.character["skills"]):
            return
        build = await asyncio.to_thread(self.convert, snap)
        if not build.get("variants") or not build["variants"][0].get("items"):
            return
        async with self.change_lock:
            result = self.store.save_character_snapshot(sid, snap, "pob_auto", build, self.memory(build),
                                                        replace_remote=old)
            if result == "ready":
                self.states[sid] = result
                self.publish(sid, build, False)

    async def tick(self) -> None:
        async with self._lock:
            links = self.store.pob_links()
            try:
                await self._link_inventory_import(links)
            except Exception:
                log.warning("Could not link the inventory import, retaining the previous build")
            if self.api_session and not any(link["session_id"] == self.api_session for link in links):
                await self.api.close()
                self.api_session = None
            for link in links:
                try:
                    await self._poll_link(link)
                except Exception:
                    # Never log the exception: a parser error can contain the API response.
                    self.states[link["session_id"]] = "error"
                    log.warning("PoB2 character sync failed; retaining previous snapshot")

    async def run(self) -> None:
        # A new app lifespan can have a different event loop.
        self._wake = asyncio.Event()
        while True:
            self._wake.clear()
            try:
                await self.tick()
            except Exception:
                log.warning("PoB2 character sync storage unavailable")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), POLL_INTERVAL)

    async def close(self) -> None:
        await self.api.close()
        self.api_session = None
