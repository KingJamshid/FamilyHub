"""Local speech: faster-whisper (speech-to-text) and Piper (text-to-speech).

Both are optional (`uv sync --extra voice`) and run on this machine: audio never leaves it.
Without them, voice features say they aren't set up.
"""

import asyncio
import importlib
import importlib.util
import io
import threading
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import structlog

from app.api.errors import AppError
from app.config.settings import Settings

logger = structlog.get_logger(__name__)

MAX_AUDIO_BYTES = 10 * 1024 * 1024
SAMPLE_RATE = 16_000


class VoiceError(AppError):
    status_code = 422
    code = "VOICE_ERROR"
    message = "That recording couldn't be understood."


class VoiceUnavailableError(AppError):
    status_code = 503
    code = "VOICE_UNAVAILABLE"
    message = "Voice isn't set up on this Jarvis."


class Transcriber(Protocol):
    async def transcribe(self, audio: bytes, hints: Sequence[str] = ()) -> str:
        """`hints` are words likely to be said (the family's names): small models often
        mishear short names ("Dan" as "down") without them."""
        ...


class Synthesizer(Protocol):
    async def speak(self, text: str) -> bytes: ...  # WAV


def _module(name: str) -> Any:
    """Optional, untyped libraries (the voice extra) are loaded dynamically, so type
    checking is the same whether or not they're installed."""
    return importlib.import_module(name)


def decode(audio: bytes, max_seconds: int) -> Any:
    """Any common format (WhatsApp Ogg/Opus, browser WebM, WAV, MP3, M4A) to 16 kHz mono
    float32 samples, using PyAV. Too long or unreadable recordings are refused."""
    av, np = _module("av"), _module("numpy")

    if len(audio) > MAX_AUDIO_BYTES:
        raise VoiceError("That recording is too large.")
    try:
        container: Any = av.open(io.BytesIO(audio), mode="r")
    except Exception as exc:  # PyAV raises its own error types for bad input
        raise VoiceError from exc
    resampler: Any = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    chunks: list[Any] = []
    samples = 0
    limit = max_seconds * SAMPLE_RATE
    try:
        with container:
            for frame in container.decode(audio=0):
                for out in resampler.resample(frame):
                    data = out.to_ndarray().reshape(-1)
                    chunks.append(data)
                    samples += data.shape[0]
                if samples > limit:
                    raise VoiceError(f"Recordings can be up to {max_seconds // 60} minutes long.")
    except VoiceError:
        raise
    except Exception as exc:
        raise VoiceError from exc
    if not chunks:
        raise VoiceError("That recording was empty.")
    return np.concatenate(chunks).astype(np.float32) / 32768.0


class WhisperTranscriber:
    """faster-whisper on the CPU (int8). The model loads on first use, once."""

    def __init__(self, model: str, models_dir: str, max_seconds: int) -> None:
        self._name, self._dir, self._max = model, models_dir, max_seconds
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                self._model = _module("faster_whisper").WhisperModel(
                    self._name, device="cpu", compute_type="int8", download_root=self._dir
                )
            return self._model

    def _run(self, audio: bytes, hints: Sequence[str]) -> str:
        samples = decode(audio, self._max)
        prompt = f"Names: {', '.join(hints[:20])}." if hints else None
        segments, _info = self._load().transcribe(
            samples, language="en", vad_filter=True, initial_prompt=prompt
        )
        return " ".join(str(s.text).strip() for s in segments).strip()

    async def transcribe(self, audio: bytes, hints: Sequence[str] = ()) -> str:
        text = await asyncio.to_thread(self._run, audio, list(hints))
        if not text:
            raise VoiceError("I couldn't hear any words in that recording.")
        return text


class PiperSynthesizer:
    MAX_CHARS = 1500

    def __init__(self, model_path: str) -> None:
        self._path = model_path
        self._voice: Any = None
        self._lock = threading.Lock()

    def _run(self, text: str) -> bytes:
        with self._lock:
            if self._voice is None:
                self._voice = _module("piper_tts").PiperVoice.load(self._path)
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:
                self._voice.synthesize_wav(text[: self.MAX_CHARS], wav)
            return buffer.getvalue()

    async def speak(self, text: str) -> bytes:
        return await asyncio.to_thread(self._run, text)


@dataclass(frozen=True, slots=True)
class VoiceServices:
    transcriber: Transcriber | None = None
    synthesizer: Synthesizer | None = None


def _installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def build_voice(settings: Settings) -> VoiceServices:
    transcriber: Transcriber | None = None
    synthesizer: Synthesizer | None = None
    if settings.voice_stt_model and _installed("faster_whisper") and _installed("av"):
        transcriber = WhisperTranscriber(
            settings.voice_stt_model, settings.voice_models_dir, settings.voice_max_seconds
        )
    if settings.voice_tts_model:
        if _installed("piper_tts") and Path(settings.voice_tts_model).is_file():
            synthesizer = PiperSynthesizer(settings.voice_tts_model)
        else:
            logger.warning("voice_tts_unavailable", model=settings.voice_tts_model)
    return VoiceServices(transcriber, synthesizer)


async def family_names(engine: Any, ctx: Any) -> list[str]:
    """Names to help transcription: the tenant's active members' first names, plus names
    seen in the speaker's calendars (children without accounts, e.g. "Ayda")."""
    from sqlalchemy import select

    from app.agent.calendar_context import calendar_names
    from app.database.entities import TenantMembership, User
    from app.tenancy.transactions import tenant_transaction

    async with tenant_transaction(engine, ctx) as session:
        names = (
            await session.execute(
                select(User.display_name)
                .join(TenantMembership, TenantMembership.user_id == User.id)
                .where(
                    TenantMembership.tenant_id == ctx.tenant_id,
                    TenantMembership.status == "active",
                )
            )
        ).scalars()
        members = sorted({n.split(" ")[0] for n in names if n})
    return members + calendar_names(ctx, members)
