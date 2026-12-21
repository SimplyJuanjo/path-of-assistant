"""Optional PoE2 character reader. Requires this product's own public OAuth client.

https://www.pathofexile.com/developer/docs/authorization
Only authorization_code + PKCE, with refresh_token when granted. No disk cache.
"""

import asyncio
import base64
import hashlib
import re
import secrets
import time
import webbrowser
from contextlib import suppress
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

_OAUTH = "https://www.pathofexile.com/oauth/"
_CHARACTERS = "https://api.pathofexile.com/character/poe2/"
_SCOPE = "account:characters"
_HOST = "127.0.0.1"


class _Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="POE2_OAUTH_", env_file=Path(__file__).parents[1] / ".env",
        env_file_encoding="utf-8", extra="ignore",
    )
    client_id: str = ""
    contact: str = ""
    redirect_port: str = "17865"


class CharacterAPIError(Exception):
    def __init__(self, code: str, retry_after: float = 0):
        super().__init__(code)
        self.code = code
        self.retry_after = float(max(0, retry_after))


def _rate_delay(headers: httpx.Headers) -> float:
    """Reserve half the advertised quota and respect every active penalty."""
    delay = 0
    retry = headers.get("Retry-After")
    if retry:
        try:
            delay = int(retry) if retry.isdecimal() else parsedate_to_datetime(retry).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError, OSError):
            delay = 60
    for rule in headers.get("X-Rate-Limit-Rules", "").split(","):
        key = "X-Rate-Limit-" + rule.strip()
        limits = headers.get(key, "").split(",")
        states = headers.get(key + "-State", "").split(",")
        for limit, state in zip(limits, states):
            try:
                count, window, _ = map(int, limit.split(":"))
                used, period, penalty = map(int, state.split(":"))
            except ValueError:
                continue
            delay = max(delay, penalty)
            if window == period and used * 2 >= count:
                delay = max(delay, window)
    return max(0, delay)


class CharacterAPI:
    def __init__(self):
        config = _Config()
        self._id = config.client_id
        self._port = int(config.redirect_port) if re.fullmatch(r"[0-9]{4,5}", config.redirect_port) else 0
        self.configured = bool(
            re.fullmatch(r"[A-Za-z0-9._-]{1,128}", self._id)
            and re.fullmatch(r"[^()\s]{1,200}", config.contact)
            and config.contact.isascii() and config.contact.isprintable()
            and 1024 <= self._port <= 65535
        )
        self._agent = f"OAuth {self._id}/1.0 (contact: {config.contact})"
        self._redirect = f"http://{_HOST}:{self._port}/callback"
        self.last_error: str | None = None
        self._lock = asyncio.Lock()
        self._until = 0.0
        self._server = self._timer = None
        self._state = self._verifier = ""
        self._callbacks = set()
        self._forget()

    def _forget(self):
        self._access = self._refresh = ""
        self._expires = self._refresh_expires = 0.0

    @property
    def authorized(self) -> bool:
        now = time.monotonic()
        return bool((self._access and now < self._expires) or (self._refresh and now < self._refresh_expires))

    def _check(self):
        if not self.configured:
            raise CharacterAPIError("not_configured")
        remaining = self._until - time.monotonic()
        if remaining > 0:
            raise CharacterAPIError("rate_limited", remaining)

    def _stop_listener(self, error=None):
        self.last_error = error
        self._state = self._verifier = ""
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self._server:
            self._server.close()
            self._server = None

    async def close(self) -> None:
        async with self._lock:
            server = self._server
            self._stop_listener()
            self._forget()
            tasks = list(self._callbacks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if server:
                await server.wait_closed()

    async def authorize(self) -> None:
        async with self._lock:
            if self.authorized:
                return
            if self._server:
                raise CharacterAPIError("auth_pending")
            self._check()
            self.last_error = None
            self._state, self._verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            digest = hashlib.sha256(self._verifier.encode()).digest()
            params = urlencode(dict(
                client_id=self._id, redirect_uri=self._redirect, response_type="code",
                scope=_SCOPE, state=self._state, code_challenge_method="S256",
                code_challenge=base64.urlsafe_b64encode(digest).decode().rstrip("="),
            ))
            try:
                self._server = await asyncio.start_server(self._callback, _HOST, self._port, limit=8192)
                self._timer = asyncio.get_running_loop().call_later(180, self._stop_listener, "auth_timeout")
                if await asyncio.wait_for(asyncio.to_thread(webbrowser.open, _OAUTH + "authorize?" + params), 10):
                    return
            except asyncio.CancelledError:
                self._stop_listener()
                raise
            except (OSError, webbrowser.Error, asyncio.TimeoutError):
                pass
            self._stop_listener("auth_failed")
            raise CharacterAPIError("auth_failed")

    def _parse_callback(self, raw: bytes) -> str:
        request, *headers = raw.decode("ascii").split("\r\n")
        method, target, version = request.split(" ")
        hosts = []
        for header in filter(None, headers):
            key, separator, value = header.partition(":")
            if not re.fullmatch(r"[a-zA-Z0-9-]+", key) or not separator:
                raise ValueError
            if key.lower() == "host":
                hosts.append(value.strip())
        path, _, query = target.partition("?")
        if (method != "GET" or path != "/callback" or version != "HTTP/1.1"
                or "#" in query or hosts != [f"{_HOST}:{self._port}"]):
            raise ValueError
        fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=16)
        state, = fields.get("state", [])
        if not self._state or not state.isascii() or not secrets.compare_digest(state, self._state):
            raise ValueError
        if "error" in fields and "code" not in fields:
            return ""
        code, = fields.get("code", [])
        if not code or not code.isascii() or not code.isprintable() or "error" in fields:
            raise ValueError
        return code

    async def _callback(self, reader, writer):
        task = asyncio.current_task()
        self._callbacks.add(task)
        status = "400 Bad Request"
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
            async with self._lock:
                code = self._parse_callback(raw)
                verifier = self._verifier
                self._stop_listener(None if code else "auth_failed")  # consume state before the exchange
                if code:
                    await self._exchange(grant_type="authorization_code", code=code,
                                         redirect_uri=self._redirect, scope=_SCOPE, code_verifier=verifier)
                    self.last_error = None
                    status = "200 OK"
        except CharacterAPIError as exc:
            self.last_error = exc.code
        except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError):
            pass
        finally:
            self._callbacks.discard(task)
            with suppress(OSError):
                writer.write((f"HTTP/1.1 {status}\r\nConnection: close\r\nCache-Control: no-store\r\n"
                              "Referrer-Policy: no-referrer\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
                              "Puedes cerrar esta ventana y volver al overlay.").encode())
            writer.close()

    async def _exchange(self, **grant):
        data = await self._request(httpx.Request("POST", _OAUTH + "token", data={"client_id": self._id, **grant}))
        access, refresh, expiry = data.get("access_token"), data.get("refresh_token", ""), data.get("expires_in")
        if (str(data.get("token_type")).lower() != "bearer" or data.get("scope") != _SCOPE
                or not isinstance(expiry, int) or expiry <= 0 or not isinstance(refresh, str)
                or not isinstance(access, str) or not re.fullmatch(r"[\x21-\x7e]+", access)):
            self._forget()
            raise CharacterAPIError("auth_failed")
        self._access, self._refresh = access, refresh
        self._expires = time.monotonic() + min(expiry, 36000) * 0.99
        if grant["grant_type"] == "authorization_code":
            self._refresh_expires = time.monotonic() + 7 * 86400

    async def fetch(self, name: str) -> dict:
        if not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,64}", name):
            raise CharacterAPIError("invalid_character")
        async with self._lock:
            self._check()
            if not self.authorized:
                self._forget()
                raise CharacterAPIError("not_authorized")
            if time.monotonic() >= self._expires:
                await self._exchange(grant_type="refresh_token", refresh_token=self._refresh)
                self._check()
            result = await self._request(httpx.Request(
                "GET", _CHARACTERS + quote(name, safe=""), headers={"Authorization": "Bearer " + self._access},
            ))
            char = result.get("character")
            delay = self._until - time.monotonic()
            if "character" in result and char is None:
                raise CharacterAPIError("not_found", delay)
            received = char.get("name") if isinstance(char, dict) else None
            if not isinstance(received, str) or received.casefold() != name.casefold():
                raise CharacterAPIError("invalid_response", delay)
            return result

    async def _request(self, request: httpx.Request) -> dict:
        # A single direct transport avoids automatic redirects, proxies, cookies
        # and AsyncClient's INFO log containing the character name.
        request.headers["User-Agent"] = self._agent
        request.headers["Accept"] = "application/json"
        try:
            async with asyncio.timeout(12), httpx.AsyncHTTPTransport(trust_env=False) as transport:
                response = await transport.handle_async_request(request)
                try:
                    await response.aread()
                finally:
                    await response.aclose()
        except (httpx.HTTPError, OSError, asyncio.TimeoutError):
            self._until = time.monotonic() + 60
            raise CharacterAPIError("unavailable", 60) from None
        status = response.status_code
        delay = _rate_delay(response.headers)
        if request.method == "GET" or status != 200:
            delay = max(delay, 30)
        if status == 429 or status >= 500:
            delay = max(delay, 60)
        self._until = time.monotonic() + delay
        if status in (400, 401, 403):
            self._forget()
            raise CharacterAPIError("forbidden" if status == 403 else "not_authorized", delay)
        if status != 200:
            code = {404: "not_found", 429: "rate_limited"}.get(status, "unavailable")
            raise CharacterAPIError(code, delay)
        try:
            data = response.json()
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
        raise CharacterAPIError("invalid_response", delay)
