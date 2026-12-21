"""Optional, local Spanish dictation (Whisper) and speech (Windows SAPI).

Install requirements-voice.txt, then explicitly run `python -m app.local_voice --install`
from backend/. The HTTP handlers never download models or keep recordings on disk.
"""
from __future__ import annotations

import io
import os
import sys
import threading
import wave
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

_LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
MODEL_DIR = _LOCAL / "PathOfAssistant-POE2" / "voice" / "faster-whisper-base"
MODEL_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
SAMPLE_RATE = 16000
MAX_SECONDS = 30
MAX_AUDIO = 8 * 1024 * 1024
_FORMATS = {"audio/webm": "webm", "audio/wav": "wav"}
_stt_lock = threading.Lock()
_tts_lock = threading.Lock()


async def _loopback(request: Request) -> None:
    # Check Host as well as the peer address to reject DNS rebinding.
    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    if (
        not request.client
        or request.client.host not in ("127.0.0.1", "::1")
        or request.url.hostname not in ("127.0.0.1", "::1", "localhost")
        or (origin is not None and origin.lower() != f"{request.url.scheme}://{host}")
    ):
        raise HTTPException(403, "La voz solo está disponible en este equipo.")


router = APIRouter(prefix="/api/voice", dependencies=[Depends(_loopback)])


async def _read_limited(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, "El contenido supera el límite permitido.")
        data.extend(chunk)
    if not data:
        raise HTTPException(400, "No se recibió contenido.")
    return bytes(data)


def _stt_installed() -> bool:
    return find_spec("faster_whisper") is not None and all((MODEL_DIR / name).is_file() for name in MODEL_FILES)


@lru_cache(maxsize=1)
def _model():
    from faster_whisper import WhisperModel

    return WhisperModel(str(MODEL_DIR), device="cpu", compute_type="int8", cpu_threads=2, local_files_only=True)


def _decode(data: bytes, fmt: str):
    """Bound the *decoded* duration too, regardless of compressed size or metadata."""
    import av
    import numpy as np

    samples = np.empty(SAMPLE_RATE * MAX_SECONDS, dtype=np.float32)
    end = 0
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)

    def collect(frame):
        nonlocal end
        for audio in resampler.resample(frame):
            if end + audio.samples > len(samples):
                raise HTTPException(413, f"El audio no puede superar {MAX_SECONDS} segundos.")
            samples[end : end + audio.samples] = audio.to_ndarray().reshape(-1) / 32768.0
            end += audio.samples

    with av.open(io.BytesIO(data), format=fmt) as container:
        if not container.streams.audio:
            raise ValueError("Missing audio")
        for frame in container.decode(audio=0):
            frame.pts = None
            collect(frame)
        collect(None)
    if end == 0:
        raise ValueError("Empty audio")
    return samples[:end]


def _transcribe(data: bytes, fmt: str) -> str:
    if not _stt_installed():
        raise HTTPException(503, "Instala el reconocimiento de voz local y el modelo Whisper.")
    if not _stt_lock.acquire(blocking=False):
        raise HTTPException(429, "Ya se está transcribiendo una grabación.")
    try:
        try:
            audio = _decode(data, fmt)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, "No se pudo leer el audio.") from None
        try:
            segments, _ = _model().transcribe(
                audio, language="es", beam_size=1, temperature=0.0,
                condition_on_previous_text=False, vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400},
            )
            text = "".join(s.text for s in segments).strip()
        except Exception:
            raise HTTPException(503, "El reconocimiento de voz local no está disponible.") from None
        if not text:
            raise HTTPException(422, "No se detectó voz. Prueba a hablar más cerca del micrófono.")
        return text
    finally:
        _stt_lock.release()


@router.post("/transcribe")
async def transcribe(request: Request, response: Response) -> dict:
    fmt = _FORMATS.get(request.headers.get("content-type", "").partition(";")[0].strip().lower())
    if not fmt:
        raise HTTPException(415, "Se necesita audio WebM o WAV.")
    response.headers["Cache-Control"] = "no-store"
    audio = await _read_limited(request, MAX_AUDIO)
    return {"text": await run_in_threadpool(_transcribe, audio, fmt)}


def _sapi(text: str | None) -> str | bytes | None:
    from win32com.client.dynamic import Dispatch

    voice = Dispatch("SAPI.SpVoice")
    voices = voice.GetVoices()
    for index in range(voices.Count):
        token = voices.Item(index)
        # Primary language ID for Spanish, regardless of regional variant.
        if int(token.GetAttribute("Language").split(";")[0], 16) & 0x3FF != 10:
            continue
        if text is None:
            return token.GetDescription()
        voice.Voice = token
        stream = Dispatch("SAPI.SpMemoryStream")
        fmt = stream.Format
        fmt.Type = 18  # SAFT16kHz16BitMono
        stream.Format = fmt
        voice.AudioOutputStream = stream
        voice.Speak(text, 16)  # SPF_IS_NOT_XML. Never parse markup from chat as speech commands.
        result = io.BytesIO()
        with wave.open(result, "wb") as wav:
            wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", ""))
            wav.writeframes(bytes(stream.GetData()))
        return result.getvalue()
    return None


def _windows_voice(text: str | None = None) -> str | bytes | None:
    if sys.platform != "win32":
        return None
    try:
        import pythoncom

        pythoncom.CoInitialize()
        try:
            return _sapi(text)
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        return None


class _Speech(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=1200)


def _speak(text: str) -> bytes:
    if not _tts_lock.acquire(blocking=False):
        raise HTTPException(429, "Ya se está generando otro audio.")
    try:
        data = _windows_voice(text)
        if not isinstance(data, bytes):
            raise HTTPException(503, "Activa una voz española de escritorio en Windows.")
        return data
    finally:
        _tts_lock.release()


@router.post("/speak")
async def speak(request: Request) -> Response:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Se necesita texto en JSON.")
    try:
        speech = _Speech.model_validate_json(await _read_limited(request, 16384))
    except ValidationError:
        raise HTTPException(422, "Se necesitan entre 1 y 1200 caracteres de texto.") from None
    data = await run_in_threadpool(_speak, speech.text)
    return Response(data, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.get("/status")
def status() -> dict:
    voice = _windows_voice()
    return {"stt": _stt_installed(), "tts": bool(voice), "language": "es", "voice": voice}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Download the multilingual base model for offline dictation.")
    parser.add_argument("--install", action="store_true", required=True)
    parser.parse_args()
    from huggingface_hub import snapshot_download

    snapshot_download(
        "Systran/faster-whisper-base", revision="ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
        allow_patterns=list(MODEL_FILES), local_dir=MODEL_DIR, token=False,
    )
    print(f"Whisper model saved to {MODEL_DIR}")
