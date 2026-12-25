import asyncio
import hashlib
import json
import os
import re
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

import edge_tts
import httpx
from dotenv import load_dotenv
from fastapi import HTTPException, UploadFile
from google import genai
from google.genai import types

BASE_DIR = Path(__file__).resolve().parent.parent
VOICE_CACHE_DIR = BASE_DIR / "outputs" / "voice"
VOICE_SETTINGS_PATH = BASE_DIR / "config" / "voice_settings.json"

DEFAULT_TTS_VOICE = "en-US-AndrewNeural"
DEFAULT_TTS_RATE = "+0%"
DEFAULT_TTS_PITCH = "+0Hz"
DEFAULT_TTS_VOLUME = "+0%"
_MEMORY_TTS_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_MEMORY_TTS_CACHE_MAX = 64


def _log_timing(stage: str, ms: float, extra: str = "") -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
    suffix = f" {extra}" if extra else ""
    print(f"[timing] {ts} stage={stage} ms={ms:.1f}{suffix}", flush=True)
TRANSCRIBE_PROMPT = (
    "Transcribe the following audio verbatim. "
    "Return only the spoken text with no extra commentary."
)


def get_voice_config() -> dict[str, str]:
    load_dotenv(BASE_DIR / ".env", override=True, encoding="utf-8-sig")
    tts_voice = os.getenv("TTS_VOICE", DEFAULT_TTS_VOICE).strip() or DEFAULT_TTS_VOICE
    stt_provider = os.getenv("STT_PROVIDER", "").strip().lower()
    return {
        "tts_voice": tts_voice,
        "stt_provider": stt_provider,
    }


def _clean_text_for_tts(text: str) -> str:
    """Strip Markdown syntax so edge-tts speaks clean, natural prose."""
    cleaned = text.replace("```", " ")
    cleaned = re.sub(r"`([^`]*)`", r"\1", cleaned)
    cleaned = re.sub(r"^\s*#{1,6}\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s*[-*•]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = cleaned.replace("**", "").replace("__", "").replace("*", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def load_voice_settings() -> dict[str, str]:
    """Read live voice settings from config/voice_settings.json with .env fallback."""
    cfg = get_voice_config()
    settings = {
        "voice": cfg["tts_voice"],
        "rate": DEFAULT_TTS_RATE,
        "pitch": DEFAULT_TTS_PITCH,
        "volume": DEFAULT_TTS_VOLUME,
    }
    if VOICE_SETTINGS_PATH.is_file():
        try:
            raw = json.loads(VOICE_SETTINGS_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for key in ("voice", "rate", "pitch", "volume"):
                    val = str(raw.get(key, "")).strip()
                    if val:
                        settings[key] = val
        except Exception:
            pass
    return settings


def _resolve_tts_params(
    voice: str | None = None,
    rate: str | None = None,
    pitch: str | None = None,
    volume: str | None = None,
) -> tuple[str, str, str, str]:
    saved = load_voice_settings()
    selected_voice = (voice or "").strip() or saved["voice"]
    selected_rate = (rate or "").strip() or saved["rate"]
    selected_pitch = (pitch or "").strip() or saved["pitch"]
    selected_volume = (volume or "").strip() or saved["volume"]
    return selected_voice, selected_rate, selected_pitch, selected_volume


async def synthesize_speech(
    text: str,
    voice: str | None = None,
    rate: str | None = None,
    pitch: str | None = None,
    volume: str | None = None,
) -> Path:
    """Synthesize speech asynchronously with edge-tts and cache as MP3."""
    spoken_text = _clean_text_for_tts(text) or text.strip()
    if not spoken_text:
        raise HTTPException(status_code=400, detail="Text must not be empty.")

    selected_voice, selected_rate, selected_pitch, selected_volume = _resolve_tts_params(
        voice=voice, rate=rate, pitch=pitch, volume=volume
    )

    VOICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_sig = f"{selected_voice}\n{selected_rate}\n{selected_pitch}\n{selected_volume}\n{spoken_text}"
    cache_key = hashlib.sha256(cache_sig.encode("utf-8")).hexdigest()[:24]
    out_path = VOICE_CACHE_DIR / f"{cache_key}.mp3"

    if not out_path.exists() or out_path.stat().st_size == 0:
        communicate = edge_tts.Communicate(
            spoken_text,
            selected_voice,
            rate=selected_rate,
            pitch=selected_pitch,
            volume=selected_volume,
        )
        await communicate.save(str(out_path))

    return out_path


async def _transcribe_openai_compatible(
    url: str,
    api_key: str,
    model: str,
    filename: str,
    audio_bytes: bytes,
    content_type: str,
    provider_name: str,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {api_key}"}
    files = {"file": (filename, audio_bytes, content_type)}
    data = {"model": model}

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, files=files, data=data)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"STT provider '{provider_name}' request failed: {exc}",
        ) from exc

    if resp.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"STT provider '{provider_name}' error ({resp.status_code}): {resp.text}",
        )

    payload = resp.json()
    return {
        "text": (payload.get("text") or "").strip(),
        "provider": provider_name,
        "model": model,
    }


async def _transcribe_gemini(audio_bytes: bytes, content_type: str) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=501,
            detail="GEMINI_API_KEY is missing in .env for Gemini STT.",
        )

    model_name = os.getenv("MODEL_NAME", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    mime_type = content_type if content_type and content_type != "application/octet-stream" else "audio/wav"

    try:
        client = genai.Client(api_key=api_key)
        response = await client.aio.models.generate_content(
            model=model_name,
            contents=[
                types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                TRANSCRIBE_PROMPT,
            ],
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"STT provider 'gemini' error: {exc}",
        ) from exc

    return {
        "text": (response.text or "").strip(),
        "provider": "gemini",
        "model": model_name,
    }


async def synthesize_speech_bytes(
    text: str,
    voice: str | None = None,
    rate: str | None = None,
    pitch: str | None = None,
    volume: str | None = None,
) -> bytes:
    """Synthesize complete MP3 bytes in memory with 1-time retry (~150 ms pause)."""
    spoken_text = _clean_text_for_tts(text) or text.strip()
    if not spoken_text:
        raise HTTPException(status_code=400, detail="Text must not be empty.")

    selected_voice, selected_rate, selected_pitch, selected_volume = _resolve_tts_params(
        voice=voice, rate=rate, pitch=pitch, volume=volume
    )
    cache_sig = f"{selected_voice}\n{selected_rate}\n{selected_pitch}\n{selected_volume}\n{spoken_text}"
    cache_key = hashlib.sha256(cache_sig.encode("utf-8")).hexdigest()[:24]
    t0 = time.perf_counter()

    cached = _MEMORY_TTS_CACHE.get(cache_key)
    if cached:
        _MEMORY_TTS_CACHE.move_to_end(cache_key)
        _log_timing("tts_first_chunk", (time.perf_counter() - t0) * 1000.0, f"voice={selected_voice} cache=hit")
        return cached

    last_exc: Exception | None = None
    for attempt in range(2):
        chunks: list[bytes] = []
        first_logged = False
        try:
            communicate = edge_tts.Communicate(
                spoken_text,
                selected_voice,
                rate=selected_rate,
                pitch=selected_pitch,
                volume=selected_volume,
            )
            async for msg in communicate.stream():
                if msg.get("type") == "audio":
                    data = msg.get("data") or b""
                    if data:
                        if not first_logged:
                            first_logged = True
                            _log_timing(
                                "tts_first_chunk",
                                (time.perf_counter() - t0) * 1000.0,
                                f"voice={selected_voice} rate={selected_rate} pitch={selected_pitch} cache=miss attempt={attempt + 1}",
                            )
                        chunks.append(data)
            audio_bytes = b"".join(chunks)
            if not audio_bytes:
                raise RuntimeError("edge-tts returned empty audio.")
            _MEMORY_TTS_CACHE[cache_key] = audio_bytes
            _MEMORY_TTS_CACHE.move_to_end(cache_key)
            while len(_MEMORY_TTS_CACHE) > _MEMORY_TTS_CACHE_MAX:
                _MEMORY_TTS_CACHE.popitem(last=False)
            return audio_bytes
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(0.15)
                continue

    raise HTTPException(
        status_code=502,
        detail=f"TTS synthesis failed after retry: {last_exc}",
    ) from last_exc


async def stream_speech_bytes(
    text: str,
    voice: str | None = None,
    rate: str | None = None,
    pitch: str | None = None,
    volume: str | None = None,
) -> AsyncIterator[bytes]:
    """Compatibility wrapper yielding complete verified MP3 bytes in memory."""
    yield await synthesize_speech_bytes(text, voice=voice, rate=rate, pitch=pitch, volume=volume)


async def transcribe_audio(file: UploadFile) -> dict[str, Any]:
    """Transcribe uploaded audio using a zero-RAM cloud STT API adapter."""
    cfg = get_voice_config()
    provider = cfg["stt_provider"]

    if not provider or provider == "none":
        raise HTTPException(
            status_code=501,
            detail=(
                "STT is not configured. Set STT_PROVIDER=auto (Groq primary + Gemini fallback), "
                "groq, gemini, or openai in .env. Text chat and TTS remain available."
            ),
        )

    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Uploaded audio file is empty.")

    filename = file.filename or "audio.wav"
    content_type = file.content_type or "audio/wav"

    if provider == "auto":
        groq_key = os.getenv("GROQ_API_KEY", "").strip()
        groq_error: str | None = None
        if groq_key:
            groq_model = os.getenv("STT_MODEL", "whisper-large-v3-turbo").strip() or "whisper-large-v3-turbo"
            try:
                return await _transcribe_openai_compatible(
                    url="https://api.groq.com/openai/v1/audio/transcriptions",
                    api_key=groq_key,
                    model=groq_model,
                    filename=filename,
                    audio_bytes=audio_bytes,
                    content_type=content_type,
                    provider_name="groq",
                )
            except HTTPException as exc:
                groq_error = str(exc.detail)

        try:
            return await _transcribe_gemini(audio_bytes, content_type)
        except HTTPException as exc:
            if groq_error:
                raise HTTPException(
                    status_code=exc.status_code,
                    detail=f"Groq STT failed ({groq_error}); Gemini fallback failed ({exc.detail})",
                ) from exc
            raise

    if provider == "groq":
        api_key = os.getenv("GROQ_API_KEY", "").strip()
        if not api_key:
            raise HTTPException(
                status_code=501,
                detail="STT_PROVIDER=groq is set, but GROQ_API_KEY is missing in .env.",
            )
        model = os.getenv("STT_MODEL", "whisper-large-v3-turbo").strip() or "whisper-large-v3-turbo"
        return await _transcribe_openai_compatible(
            url="https://api.groq.com/openai/v1/audio/transcriptions",
            api_key=api_key,
            model=model,
            filename=filename,
            audio_bytes=audio_bytes,
            content_type=content_type,
            provider_name="groq",
        )

    if provider == "gemini":
        return await _transcribe_gemini(audio_bytes, content_type)

    if provider == "openai":
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise HTTPException(
                status_code=501,
                detail="STT_PROVIDER=openai is set, but OPENAI_API_KEY is missing in .env.",
            )
        model = os.getenv("STT_MODEL", "whisper-1").strip() or "whisper-1"
        return await _transcribe_openai_compatible(
            url="https://api.openai.com/v1/audio/transcriptions",
            api_key=api_key,
            model=model,
            filename=filename,
            audio_bytes=audio_bytes,
            content_type=content_type,
            provider_name="openai",
        )

    raise HTTPException(
        status_code=501,
        detail=f"Unsupported STT_PROVIDER '{provider}'. Expected 'auto', 'groq', 'gemini', or 'openai'.",
    )
