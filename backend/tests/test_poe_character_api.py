"""Loopback HTTP only. The browser and all outbound transports are replaced."""

import asyncio
import base64
import hashlib
import socket
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from app import poe_character_api as api


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setitem(api._Config.model_config, "env_file", None)
    monkeypatch.setenv("POE2_OAUTH_CLIENT_ID", "unit-test")
    monkeypatch.setenv("POE2_OAUTH_CONTACT", "dev@example.invalid")
    monkeypatch.setenv("POE2_OAUTH_REDIRECT_PORT", str(port))
    browser, requests, replies = [], [], []

    def handle(request):
        requests.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(api.webbrowser, "open", lambda url: browser.append(url) or True)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(handle))
    return browser, requests, replies


def _token(**fields):
    payload = dict(token_type="bearer", scope="account:characters", access_token="test-token",
                   expires_in=36000, refresh_token="test-refresh")
    return httpx.Response(200, json={**payload, **fields})


async def _callback(auth_url, *, host=None, path="/callback", query=None):
    params = parse_qs(urlsplit(auth_url).query)
    redirect = urlsplit(params["redirect_uri"][0])
    assert redirect.hostname == "127.0.0.1" and redirect.path == "/callback"
    if query is None:
        query = urlencode({"code": "test-code", "state": params["state"][0]})
    reader, writer = await asyncio.open_connection("127.0.0.1", redirect.port)
    try:
        writer.write(f"GET {path}?{query} HTTP/1.1\r\nHost: {host or redirect.netloc}\r\n\r\n".encode())
        return await asyncio.wait_for(reader.read(), 2)
    finally:
        writer.close()
        await writer.wait_closed()


@pytest.mark.parametrize(("key", "value"), [
    ("CLIENT_ID", ""), ("CONTACT", "email\ninvalid"), ("REDIRECT_PORT", "65536"),
])
def test_disabled_without_public_client(monkeypatch, isolated, key, value):
    monkeypatch.setenv("POE2_OAUTH_" + key, value)
    reader = api.CharacterAPI()
    assert not reader.configured and not reader.authorized
    with pytest.raises(api.CharacterAPIError, match="not_configured"):
        asyncio.run(reader.authorize())
    assert isolated == ([], [], [])


def test_pkce_loopback_fetch_and_rate_limit(isolated, caplog):
    browser, requests, replies = isolated
    result = {"character": {"name": "Cañón", "equipment": []}}
    replies.extend([_token(), httpx.Response(200, json=result)])
    caplog.set_level("INFO")

    async def run():
        reader = api.CharacterAPI()
        try:
            assert reader.configured and not reader.authorized
            with pytest.raises(api.CharacterAPIError, match="not_authorized"):
                await reader.fetch("Cañón")
            await reader.authorize()
            with pytest.raises(api.CharacterAPIError, match="auth_pending"):
                await reader.authorize()
            url, = browser
            assert url.startswith("https://www.pathofexile.com/oauth/authorize?")
            params = parse_qs(urlsplit(url).query)
            assert params["scope"] == ["account:characters"] and params["response_type"] == ["code"]
            state = params["state"][0]
            assert len(state) >= 43
            for bad in (dict(host="wrong.invalid"), dict(path="/other"), dict(query="code=x&state=no"),
                        dict(query=f"code=x&state={state}&state={state}"),
                        dict(query=f"code=x&state={state}&code=y")):
                assert (await _callback(url, **bad)).startswith(b"HTTP/1.1 400")
                assert not reader.authorized and not requests

            response = await _callback(url)
            assert response.startswith(b"HTTP/1.1 200") and b"test-code" not in response
            assert reader.authorized and not reader._state and not reader._server
            post, = requests
            assert post.method == "POST" and str(post.url) == "https://www.pathofexile.com/oauth/token"
            body = parse_qs(post.content.decode())
            verifier, = body.pop("code_verifier")
            assert params["code_challenge_method"] == ["S256"]
            digest = hashlib.sha256(verifier.encode()).digest()
            assert params["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
            assert body == dict(code=["test-code"], client_id=["unit-test"], grant_type=["authorization_code"],
                                redirect_uri=params["redirect_uri"], scope=params["scope"])
            assert await reader.fetch("Cañón") == result
            get = requests[-1]
            assert str(get.url) == "https://api.pathofexile.com/character/poe2/Ca%C3%B1%C3%B3n"
            assert get.headers["Authorization"] == "Bearer test-token"
            assert get.headers["User-Agent"] == "OAuth unit-test/1.0 (contact: dev@example.invalid)"
            with pytest.raises(api.CharacterAPIError, match="rate_limited") as exc:
                await reader.fetch("Cañón")
            assert 25 < exc.value.retry_after <= 30
            assert len(requests) == 2
        finally:
            await reader.close()
        assert not reader.authorized and not reader._refresh and not reader._access

    asyncio.run(run())
    assert not any(word in caplog.text for word in ("test-token", "test-refresh", "test-code", "Ca%C3%"))


def test_refresh_rotates_without_extending_expiry(isolated):
    browser, requests, replies = isolated
    replies.extend([_token(), _token(refresh_token="next-refresh", access_token="rotated"),
                    httpx.Response(200, json={"character": {"name": "Player"}})])

    async def run():
        reader = api.CharacterAPI()
        try:
            await reader.authorize()
            await _callback(browser[0])
            reader._expires = 0
            initial = reader._refresh_expires
            await reader.fetch("Player")
            assert reader._refresh_expires == initial and reader._refresh == "next-refresh"
            assert parse_qs(requests[1].content.decode()) == {
                "grant_type": ["refresh_token"], "refresh_token": ["test-refresh"], "client_id": ["unit-test"],
            }
            assert requests[2].headers["Authorization"] == "Bearer rotated"
        finally:
            await reader.close()

    asyncio.run(run())


@pytest.mark.parametrize(("reply", "error", "authorized", "delay"), [
    (httpx.Response(302, headers={"Location": "https://elsewhere.invalid/"}), "unavailable", True, 30),
    (httpx.Response(401), "not_authorized", False, 30),
    (httpx.Response(403), "forbidden", False, 30),
    (httpx.Response(404), "not_found", True, 30),
    (httpx.Response(429, headers={"Retry-After": "123"}), "rate_limited", True, 123),
    (httpx.Response(500), "unavailable", True, 60),
    (httpx.ReadTimeout("test-token"), "unavailable", True, 60),
    (httpx.Response(200, json={"character": {"name": "Other"}}), "invalid_response", True, 30),
    (httpx.Response(200, json={"character": None}), "not_found", True, 30),
])
def test_errors_no_followup_requests(isolated, reply, error, authorized, delay):
    browser, requests, replies = isolated
    replies.extend([_token(), reply])

    async def run():
        reader = api.CharacterAPI()
        try:
            await reader.authorize()
            await _callback(browser[0])
            with pytest.raises(api.CharacterAPIError, match="invalid_character"):
                await reader.fetch("../bad")
            with pytest.raises(api.CharacterAPIError) as exc:
                await reader.fetch("Alice")
            assert str(exc.value) == exc.value.code == error
            assert exc.value.retry_after == pytest.approx(delay, abs=1)
            assert reader.authorized == authorized
            with pytest.raises(api.CharacterAPIError, match="rate_limited"):
                await reader.fetch("Alice")
            assert len(requests) == 2
        finally:
            await reader.close()

    asyncio.run(run())


def test_abort_close_and_invalid_scope(isolated):
    browser, requests, replies = isolated
    replies.append(_token(scope="account:profile"))

    async def run():
        reader = api.CharacterAPI()
        await reader.authorize()
        await reader.close()
        assert not reader._state and not reader._server and not reader._timer
        await reader.authorize()
        state = parse_qs(urlsplit(browser[-1]).query)["state"][0]
        await _callback(browser[-1], query=f"state={state}&error=access_denied")
        assert not reader.authorized and not requests and reader.last_error == "auth_failed"
        await reader.authorize()
        await _callback(browser[-1])
        assert not reader.authorized and reader.last_error == "auth_failed"
        await reader.close()

    asyncio.run(run())


def test_parse_multiple_quota_windows():
    assert api._rate_delay(httpx.Headers({
        "X-Rate-Limit-Rules": "client,account",
        "X-Rate-Limit-Client": "10:60:45,100:900:800",
        "X-Rate-Limit-Client-State": "6:60:0,19:900:0",
        "X-Rate-Limit-Account": "12:20:120",
        "X-Rate-Limit-Account-State": "2:20:99",
        "Retry-After": "20",
    })) == 99
