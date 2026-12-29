"""Local speech: faster-whisper (speech-to-text), and Piper and Kokoro (text-to-speech).

All are optional (`uv sync --extra voice`) and run on this machine: audio never leaves it.
Without them, voice features say they aren't set up. Piper voices are small and quick;
Kokoro's sound more natural (its model and voices files go in the voices folder too).
"""

import asyncio
import importlib
import importlib.util
import io
import threading
import wave
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import structlog

from app.api.errors import AppError
from app.config.settings import Settings
from app.voice.speakable import speakable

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


@dataclass(frozen=True, slots=True)
class VoiceOption:
    id: str  # the voice file's name, e.g. "en_GB-alba-medium"
    label: str


class Synthesizer(Protocol):
    def voices(self) -> list[VoiceOption]: ...

    async def speak(self, text: str, *, voice: str | None = None, speed: float = 1.0) -> bytes:
        """WAV audio of `text`, cleaned for reading aloud (see speakable). An unknown
        `voice` falls back to the default one."""
        ...


MIN_SPEED, MAX_SPEED = 0.7, 1.6
# Friendly names for the Piper voices Jarvis suggests (any other .onnx voice in the
# voices folder is offered too, under its file name).
VOICE_LABELS = {
    "en_GB-alba-medium": "Alba (Scottish woman)",
    "en_GB-jenny_dioco-medium": "Jenny (English woman)",
    "en_GB-cori-high": "Cori (English woman, clearest)",
    "en_GB-alan-medium": "Alan (British man)",
    "en_GB-northern_english_male-medium": "Northern English man",
    "en_US-lessac-medium": "Lessac (American woman)",
    "en_US-ryan-medium": "Ryan (American man)",
}


# Kokoro's British men (the voices file holds others; these are the ones offered).
KOKORO_MODEL, KOKORO_VOICES = "kokoro-v1.0.onnx", "voices-v1.0.bin"
KOKORO_PREFIX = "kokoro-"
KOKORO_LABELS = {
    "bm_george": "George (British man, natural)",
    "bm_fable": "Fable (British man, natural)",
    "bm_lewis": "Lewis (British man, natural)",
    "bm_daniel": "Daniel (British man, natural)",
}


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
    LOADED_VOICES = 3  # each loaded voice holds ~60-110 MB

    def __init__(self, model_path: str, voices_dir: str | None = None) -> None:
        default = Path(model_path)
        self._default = default.stem.removesuffix(".onnx")
        self._paths: dict[str, Path] = {self._default: default}
        folder = Path(voices_dir) if voices_dir else default.parent
        for path in sorted(folder.glob("*.onnx")):
            if path.with_suffix(".onnx.json").is_file():
                self._paths.setdefault(path.stem, path)
        self._loaded: OrderedDict[str, Any] = OrderedDict()
        self._lock = threading.Lock()

    def voices(self) -> list[VoiceOption]:
        return [VoiceOption(v, VOICE_LABELS.get(v, v)) for v in self._paths]

    def _voice(self, voice_id: str) -> Any:
        loaded = self._loaded.get(voice_id)
        if loaded is None:
            loaded = _module("piper_tts").PiperVoice.load(str(self._paths[voice_id]))
            self._loaded[voice_id] = loaded
            while len(self._loaded) > self.LOADED_VOICES:
                self._loaded.popitem(last=False)
        self._loaded.move_to_end(voice_id)
        return loaded

    def _run(self, text: str, voice_id: str, speed: float) -> bytes:
        config = _module("piper_tts").SynthesisConfig(
            length_scale=1 / min(max(speed, MIN_SPEED), MAX_SPEED),  # < 1 is faster
            sentence_silence=0.2,
        )
        with self._lock:
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav:
                self._voice(voice_id).synthesize_wav(
                    speakable(text)[: self.MAX_CHARS], wav, syn_config=config
                )
            return buffer.getvalue()

    async def speak(self, text: str, *, voice: str | None = None, speed: float = 1.0) -> bytes:
        voice_id = voice if voice in self._paths else self._default
        return await asyncio.to_thread(self._run, text, voice_id, speed)


class KokoroSynthesizer:
    """Kokoro (82M) through ONNX Runtime on the CPU. The model (~310 MB) loads on first
    use, once; every voice shares it."""

    MAX_CHARS = 1500

    def __init__(self, folder: str) -> None:
        self._model = Path(folder) / KOKORO_MODEL
        self._voices = Path(folder) / KOKORO_VOICES
        self._kokoro: Any = None
        self._lock = threading.Lock()

    @staticmethod
    def installed(folder: str) -> bool:
        return (
            _installed("kokoro_onnx")
            and (Path(folder) / KOKORO_MODEL).is_file()
            and (Path(folder) / KOKORO_VOICES).is_file()
        )

    def voices(self) -> list[VoiceOption]:
        return [VoiceOption(KOKORO_PREFIX + v, label) for v, label in KOKORO_LABELS.items()]

    def _run(self, text: str, voice: str, speed: float) -> bytes:
        np = _module("numpy")
        with self._lock:
            if self._kokoro is None:
                self._kokoro = _module("kokoro_onnx").Kokoro(str(self._model), str(self._voices))
            samples, rate = self._kokoro.create(
                speakable(text)[: self.MAX_CHARS],
                voice=voice,
                speed=min(max(speed, MIN_SPEED), MAX_SPEED),
                lang="en-gb",
            )
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(int(rate))
            wav.writeframes(pcm.tobytes())
        return buffer.getvalue()

    async def speak(self, text: str, *, voice: str | None = None, speed: float = 1.0) -> bytes:
        name = (voice or "").removeprefix(KOKORO_PREFIX)
        if name not in KOKORO_LABELS:
            name = next(iter(KOKORO_LABELS))
        return await asyncio.to_thread(self._run, text, name, speed)


class CombinedSynthesizer:
    """Several engines as one list of voices. A voice is spoken by the engine that has
    it; an unknown one by the first engine's default."""

    def __init__(self, engines: Sequence[Synthesizer]) -> None:
        self._engines = list(engines)

    def voices(self) -> list[VoiceOption]:
        return [v for e in self._engines for v in e.voices()]

    async def speak(self, text: str, *, voice: str | None = None, speed: float = 1.0) -> bytes:
        for engine in self._engines:
            if voice in {v.id for v in engine.voices()}:
                return await engine.speak(text, voice=voice, speed=speed)
        return await self._engines[0].speak(text, voice=None, speed=speed)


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
    engines: list[Synthesizer] = []
    if settings.voice_tts_model:
        if _installed("piper_tts") and Path(settings.voice_tts_model).is_file():
            engines.append(PiperSynthesizer(settings.voice_tts_model, settings.voice_voices_dir))
        else:
            logger.warning("voice_tts_unavailable", model=settings.voice_tts_model)
    if settings.voice_voices_dir and KokoroSynthesizer.installed(settings.voice_voices_dir):
        engines.append(KokoroSynthesizer(settings.voice_voices_dir))
    if len(engines) == 1:
        synthesizer = engines[0]
    elif engines:
        synthesizer = CombinedSynthesizer(engines)
    return VoiceServices(transcriber, synthesizer)


async def family_names(engine: Any, ctx: Any) -> list[str]:
    """Names to help transcription: the tenant's active members' first names, plus names
    seen in the speaker's calendars (children without accounts, e.g. "Mia")."""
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
                    TenantMembership.is_screen.is_(False),
                )
            )
        ).scalars()
        members = sorted({n.split(" ")[0] for n in names if n})
    return members + calendar_names(ctx, members)
