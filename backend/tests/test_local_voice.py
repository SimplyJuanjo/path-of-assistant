"""The HTTP contract works with no physical microphone, speakers, or model download."""
import io
import wave
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import local_voice as voice


ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(voice.router)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}, client=("127.0.0.1", 55050)) as c:
        yield c


def test_missing_optional_components(client, monkeypatch, tmp_path):
    monkeypatch.setattr(voice, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(voice, "_windows_voice", lambda text=None: None)
    status = client.get("/api/voice/status").json()
    assert status == {"stt": False, "tts": False, "language": "es", "voice": None}
    r = client.post("/api/voice/transcribe", content=b"bytes", headers={"Content-Type": "audio/webm"})
    assert r.status_code == 503
    assert client.post("/api/voice/speak", json={"text": "Hola"}).status_code == 503
    assert list(tmp_path.iterdir()) == []


def test_loopback_only(client):
    for headers in ({"Origin": "https://example.org"}, {"Origin": "null"}, {"Host": "example.org", "Origin": "http://example.org"}):
        assert client.get("/api/voice/status", headers=headers).status_code == 403
    with TestClient(client.app, base_url=ORIGIN, client=("192.0.2.1", 45050)) as remote:
        assert remote.get("/api/voice/status").status_code == 403


def test_audio_limits_before_decoding(client, monkeypatch):
    monkeypatch.setattr(voice, "MAX_AUDIO", 5)
    monkeypatch.setattr(voice, "_transcribe", lambda *_: pytest.fail("unexpected decoding"))
    url = "/api/voice/transcribe"
    headers = {"Content-Type": "audio/wav"}
    assert client.post(url, content=b"bad", headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.post(url, content=b"", headers=headers).status_code == 400
    assert client.post(url, content=b"123456", headers=headers).status_code == 413


@pytest.mark.parametrize("mime,fmt", [("audio/webm;codecs=opus", "webm"), ("audio/wav", "wav")])
def test_spanish_dictation(client, monkeypatch, mime, fmt):
    def decode(data, format_name):
        assert (data, format_name) == (b"bytes", fmt)
        return "samples"

    def transcribe(audio, **kwargs):
        assert audio == "samples" and kwargs["language"] == "es" and kwargs["vad_filter"]
        return iter([SimpleNamespace(text=" Hola"), SimpleNamespace(text=" colega")]), None

    monkeypatch.setattr(voice, "_stt_installed", lambda: True)
    monkeypatch.setattr(voice, "_decode", decode)
    monkeypatch.setattr(voice, "_model", lambda: SimpleNamespace(transcribe=transcribe))
    r = client.post("/api/voice/transcribe", content=b"bytes", headers={"Content-Type": mime})
    assert r.headers["cache-control"] == "no-store"
    assert r.json() == {"text": "Hola colega"}


def test_malformed_audio_and_silence(client, monkeypatch):
    monkeypatch.setattr(voice, "_stt_installed", lambda: True)

    def invalid(*_):
        raise ValueError("private data")

    monkeypatch.setattr(voice, "_decode", invalid)
    url, headers = "/api/voice/transcribe", {"Content-Type": "audio/wav"}
    r = client.post(url, content=b"bytes", headers=headers)
    assert r.status_code == 400 and "private data" not in r.text
    monkeypatch.setattr(voice, "_decode", lambda *_: [])
    monkeypatch.setattr(voice, "_model", lambda: SimpleNamespace(transcribe=lambda *a, **k: ([], None)))
    assert client.post(url, content=b"bytes", headers=headers).status_code == 422


def test_decoded_audio_duration_is_bounded():
    pytest.importorskip("av")
    pytest.importorskip("numpy")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(bytes((voice.MAX_SECONDS + 1) * 8000 * 2))
    with pytest.raises(HTTPException) as exc:
        voice._decode(buf.getvalue(), "wav")
    assert exc.value.status_code == 413


def test_speech_plain_text_and_limits(client, monkeypatch):
    monkeypatch.setattr(voice, "_windows_voice", lambda text=None: b"RIFF" if text == "Hola" else "es-ES")
    assert client.get("/api/voice/status").json()["tts"] is True
    url = "/api/voice/speak"
    r = client.post(url, json={"text": " Hola "})
    assert r.content == b"RIFF" and r.headers["content-type"] == "audio/wav"
    assert r.headers["cache-control"] == "no-store"
    assert client.post(url, content=b"text").status_code == 415
    for text in ("", " ", "a" * 1201):
        assert client.post(url, json={"text": text}).status_code == 422
    with voice._tts_lock:
        assert client.post(url, json={"text": "Hola"}).status_code == 429
