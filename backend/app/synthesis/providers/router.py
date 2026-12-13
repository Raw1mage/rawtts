"""Pluggable GPU satellite inference router and provider adapters (A22)."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import shutil
import wave
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import httpx
import numpy as np

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.synthesis.lora_binding import validate_checkpoint_id, validate_lora_url
from app.synthesis.normalizer import SpeechSegment

MOCK_SAMPLE_RATE = 24000
VOXCPM_ENGINES = frozenset({"voxcpm2", "voxcpm1.5"})


@dataclass(frozen=True, slots=True)
class SynthesisAudioResult:
    """Validated WAV output produced by an InferenceProvider."""

    outcome: OutcomeClass
    wav_bytes: bytes
    duration_sec: float
    sample_rate: int
    sha256: str
    provider: ProviderName


@dataclass(frozen=True, slots=True)
class ProviderHealthResult:
    """Health/warmup probe result for a satellite provider."""

    provider: ProviderName
    healthy: bool
    detail: str
    default_engine: str | None = None
    available_engines: list[str] | None = None
    engine: str | None = None


_QUALITY_PARAM_KEYS = (
    "engine",
    "temperature",
    "top_p",
    "repetition_penalty",
    "chunk_length",
    "seed",
    "cfg_value",
    "inference_timesteps",
)


@runtime_checkable
class InferenceProvider(Protocol):
    """Abstract GPU satellite TTS provider interface."""

    @property
    def name(self) -> ProviderName: ...

    async def warmup(self) -> ProviderHealthResult: ...

    async def synthesize(
        self,
        segments: list[SpeechSegment],
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        speed: float = 1.0,
        quality_params: dict[str, Any] | None = None,
    ) -> SynthesisAudioResult: ...


def inspect_wav_bytes(wav_bytes: bytes) -> tuple[float, int]:
    """Validate RIFF/WAVE PCM header and return (duration_sec, sample_rate)."""
    if len(wav_bytes) < 44 or wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise RawTTSError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Provider returned invalid WAV container",
        )
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            nframes = wf.getnframes()
            sample_rate = wf.getframerate()
    except (wave.Error, EOFError) as exc:
        raise RawTTSError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"Provider returned corrupt WAV stream: {exc}",
        ) from exc

    if nframes <= 0 or sample_rate <= 0:
        raise RawTTSError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "Provider returned zero-duration WAV",
        )
    return float(nframes / sample_rate), int(sample_rate)


class MockInferenceProvider:
    """Deterministic local PCM WAV synthesizer for dev, CI, and offline tests."""

    @property
    def name(self) -> ProviderName:
        return ProviderName.MOCK

    async def warmup(self) -> ProviderHealthResult:
        return ProviderHealthResult(
            provider=self.name,
            healthy=True,
            detail="mock deterministic PCM synthesizer ready",
        )

    async def synthesize(
        self,
        segments: list[SpeechSegment],
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        speed: float = 1.0,
        quality_params: dict[str, Any] | None = None,
    ) -> SynthesisAudioResult:
        del ref_transcript, quality_params
        clamped_speed = max(0.5, min(2.0, speed))
        base_pitch = 195.0
        if ref_audio_bytes:
            seed = int.from_bytes(hashlib.sha256(ref_audio_bytes[:256]).digest()[:2], "big")
            base_pitch = 160.0 + (seed % 110)

        chunks: list[np.ndarray] = []
        for seg in segments:
            if seg.kind == "pause":
                n_pause = int(round(MOCK_SAMPLE_RATE * (seg.pause_ms / 1000.0)))
                if n_pause > 0:
                    chunks.append(np.zeros(n_pause, dtype=np.float64))
                continue

            text = seg.text.strip()
            if not text:
                continue
            dur_sec = max(0.35, (len(text) * 0.12) / clamped_speed)
            n_samples = int(round(MOCK_SAMPLE_RATE * dur_sec))
            t = np.arange(n_samples, dtype=np.float64) / MOCK_SAMPLE_RATE
            seg_seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:2], "big")
            freq = base_pitch + (seg_seed % 45)
            # Harmonic speech-like envelope with smooth fade-in/out
            wave_data = (
                0.22 * np.sin(2.0 * np.pi * freq * t)
                + 0.09 * np.sin(2.0 * np.pi * (freq * 2.0) * t)
                + 0.04 * np.sin(2.0 * np.pi * (freq * 3.0) * t)
            )
            fade = min(400, n_samples // 10)
            if fade > 0:
                ramp = np.linspace(0.0, 1.0, fade)
                wave_data[:fade] *= ramp
                wave_data[-fade:] *= ramp[::-1]
            chunks.append(wave_data)

        if not chunks:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "No speakable audio chunks generated",
                outcome=OutcomeClass.EMPTY,
            )

        pcm = np.concatenate(chunks)
        pcm16 = np.round(np.clip(pcm, -1.0, 1.0) * 32767.0).astype("<i2")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(MOCK_SAMPLE_RATE)
            wf.writeframes(pcm16.tobytes())

        wav_bytes = buf.getvalue()
        duration_sec, sample_rate = inspect_wav_bytes(wav_bytes)
        return SynthesisAudioResult(
            outcome=OutcomeClass.OK,
            wav_bytes=wav_bytes,
            duration_sec=duration_sec,
            sample_rate=sample_rate,
            sha256=hashlib.sha256(wav_bytes).hexdigest(),
            provider=self.name,
        )


class HttpWorkerProvider:
    """Async HTTP client targeting a Fish Speech / GPU HTTP TTS worker (RAWTTS_HTTP_WORKER_URL)."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout_sec: float | None = None,
        default_engine: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        env_url = os.environ.get("RAWTTS_HTTP_WORKER_URL") or os.environ.get(
            "RAWTTS_WORKER_URL", ""
        )
        self._base_url = (base_url if base_url is not None else env_url).strip().rstrip("/")
        if timeout_sec is not None:
            self._timeout_sec = timeout_sec
        else:
            raw_timeout = os.environ.get("RAWTTS_HTTP_WORKER_TIMEOUT_SEC", "120.0").strip()
            self._timeout_sec = float(raw_timeout) if raw_timeout else 120.0
        raw_engine = (
            default_engine
            if default_engine is not None
            else os.environ.get("RAWTTS_HTTP_WORKER_ENGINE", "cosyvoice2")
        ).strip()
        self._default_engine = (
            raw_engine if raw_engine and raw_engine.lower() != "auto" else "cosyvoice2"
        )
        self._transport = transport

    @property
    def name(self) -> ProviderName:
        return ProviderName.HTTP_WORKER

    def _require_url(self) -> str:
        if not self._base_url:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "RAWTTS_HTTP_WORKER_URL is not configured",
            )
        return self._base_url

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._require_url(),
            timeout=self._timeout_sec,
            transport=self._transport,
        )

    async def warmup(self) -> ProviderHealthResult:
        url = self._require_url()
        health_data: dict[str, Any] = {}
        try:
            async with self._client() as client:
                health = await client.get("/health")
                health.raise_for_status()
                try:
                    parsed = health.json()
                    if isinstance(parsed, dict):
                        health_data = parsed
                except ValueError:
                    health_data = {}
                warm = await client.post("/warmup")
                warm.raise_for_status()
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"http-worker warmup timed out at {url}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"http-worker unhealthy at {url}: {exc}",
            ) from exc

        raw_default_engine = health_data.get("default_engine")
        default_engine = (
            raw_default_engine
            if isinstance(raw_default_engine, str) and raw_default_engine.strip()
            else self._default_engine
        )
        raw_engine = health_data.get("engine") or health_data.get("loaded_engine")
        engine = raw_engine if isinstance(raw_engine, str) and raw_engine.strip() else None
        raw_available = health_data.get("available_engines")
        available_engines = (
            [str(item) for item in raw_available if isinstance(item, str)]
            if isinstance(raw_available, list)
            else None
        )
        return ProviderHealthResult(
            provider=self.name,
            healthy=True,
            detail=f"ready at {url}",
            default_engine=default_engine,
            available_engines=available_engines,
            engine=engine,
        )

    async def synthesize(
        self,
        segments: list[SpeechSegment],
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        speed: float = 1.0,
        quality_params: dict[str, Any] | None = None,
    ) -> SynthesisAudioResult:
        url = self._require_url()
        req_engine = quality_params.get("engine") if quality_params else None
        if isinstance(req_engine, str) and req_engine.strip() and req_engine.strip().lower() != "auto":
            resolved_engine = req_engine.strip()
        else:
            resolved_engine = self._default_engine

        if resolved_engine.lower() in VOXCPM_ENGINES:
            joined_text = " ".join(s.text.strip() for s in segments if s.text.strip()).strip()
            vox_payload: dict[str, Any] = {
                "text": joined_text,
                "speed": speed,
            }
            if ref_audio_bytes:
                vox_payload["ref_audio_b64"] = base64.b64encode(ref_audio_bytes).decode("ascii")
            if ref_transcript:
                vox_payload["prompt_text"] = ref_transcript
            if quality_params:
                raw_ckpt = quality_params.get("checkpoint_id")
                if isinstance(raw_ckpt, str) and raw_ckpt.strip():
                    vox_payload["checkpoint_id"] = validate_checkpoint_id(raw_ckpt)
                raw_lora_url = quality_params.get("lora_url")
                if isinstance(raw_lora_url, str) and raw_lora_url.strip():
                    vox_payload["lora_url"] = validate_lora_url(raw_lora_url)
                raw_lora_sha = quality_params.get("lora_sha256")
                if isinstance(raw_lora_sha, str) and raw_lora_sha.strip():
                    vox_payload["lora_sha256"] = raw_lora_sha.strip().lower()
                for opt_key in ("cfg_value", "inference_timesteps", "seed"):
                    val = quality_params.get(opt_key)
                    if val is not None:
                        vox_payload[opt_key] = val
            endpoint_path = "/voxcpm/synthesize"
            request_payload = vox_payload
        else:
            payload: dict[str, Any] = {
                "segments": [
                    {
                        "kind": "speech" if s.kind == "text" else s.kind,
                        "text": s.text,
                        "pause_ms": s.pause_ms,
                    }
                    for s in segments
                ],
                "speed": speed,
                "ref_transcript": ref_transcript,
                "ref_audio_b64": (
                    base64.b64encode(ref_audio_bytes).decode("ascii") if ref_audio_bytes else None
                ),
                "engine": resolved_engine,
            }
            if quality_params:
                for key in _QUALITY_PARAM_KEYS:
                    if key in ("engine", "cfg_value", "inference_timesteps"):
                        continue
                    val = quality_params.get(key)
                    if val is not None:
                        payload[key] = val
            endpoint_path = "/synthesize"
            request_payload = payload

        try:
            async with self._client() as client:
                resp = await client.post(endpoint_path, json=request_payload)
                resp.raise_for_status()
                wav_bytes = resp.content
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"http-worker synthesis timed out at {url}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"http-worker request failed at {url}: {exc}",
            ) from exc

        duration_sec, sample_rate = inspect_wav_bytes(wav_bytes)
        return SynthesisAudioResult(
            outcome=OutcomeClass.OK,
            wav_bytes=wav_bytes,
            duration_sec=duration_sec,
            sample_rate=sample_rate,
            sha256=hashlib.sha256(wav_bytes).hexdigest(),
            provider=self.name,
        )


TeardownHook = Callable[[], Awaitable[None]]


class DginfraBatchProvider:
    """ModaOne dginfra-cli batch adapter contract with SU teardown hooks (fail-loud)."""

    def __init__(
        self,
        *,
        cli_path: str | None = None,
        s3_bucket: str | None = None,
        su_budget: float = 5.0,
    ) -> None:
        self._cli_path = cli_path or os.environ.get("RAWTTS_DGINFRA_CLI", "dginfra-cli")
        self._s3_bucket = (
            s3_bucket
            if s3_bucket is not None
            else os.environ.get("RAWTTS_DGINFRA_S3_BUCKET", "")
        ).strip()
        self._su_budget = su_budget
        self._teardown_hooks: list[TeardownHook] = []

    @property
    def name(self) -> ProviderName:
        return ProviderName.DG_INFRA_BATCH

    def register_teardown_hook(self, hook: TeardownHook) -> None:
        """Register mandatory SU deadman teardown callback."""
        self._teardown_hooks.append(hook)

    async def run_teardowns(self) -> None:
        """Execute all registered SU teardown hooks."""
        for hook in list(self._teardown_hooks):
            await hook()

    def _validate_configured(self) -> None:
        cli_exists = shutil.which(self._cli_path) is not None or os.path.isfile(self._cli_path)
        if not cli_exists or not self._s3_bucket:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "dginfra-batch is not configured (requires dginfra-cli binary and "
                "RAWTTS_DGINFRA_S3_BUCKET); never falls back silently to mock",
            )

    async def warmup(self) -> ProviderHealthResult:
        self._validate_configured()
        return ProviderHealthResult(
            provider=self.name,
            healthy=True,
            detail=f"dginfra-batch configured (su_budget={self._su_budget})",
        )

    async def synthesize(
        self,
        segments: list[SpeechSegment],
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        speed: float = 1.0,
        quality_params: dict[str, Any] | None = None,
    ) -> SynthesisAudioResult:
        del segments, ref_audio_bytes, ref_transcript, speed, quality_params
        self._validate_configured()
        raise RawTTSError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "dginfra-batch live container dispatch requires an active ModaOne batch runner",
        )


class VgpumcpSlotProvider:
    """Typed vgpumcp Colab slot failing fast until a TTS Colab backend is registered."""

    @property
    def name(self) -> ProviderName:
        return ProviderName.VGPUMCP_SLOT

    async def warmup(self) -> ProviderHealthResult:
        raise RawTTSError(
            ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
            "vgpumcp-slot has no registered TTS Colab backend in Phase 1; "
            "switch RAWTTS_INFERENCE_PROVIDER or register qwen3-tts-colab via BRNS",
        )

    async def synthesize(
        self,
        segments: list[SpeechSegment],
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        speed: float = 1.0,
        quality_params: dict[str, Any] | None = None,
    ) -> SynthesisAudioResult:
        del segments, ref_audio_bytes, ref_transcript, speed, quality_params
        raise RawTTSError(
            ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
            "vgpumcp-slot has no registered TTS Colab backend in Phase 1; "
            "switch RAWTTS_INFERENCE_PROVIDER or register qwen3-tts-colab via BRNS",
        )


class InferenceRouter:
    """Registry and non-fallback router across GPU satellite InferenceProviders."""

    def __init__(
        self,
        *,
        default_provider: ProviderName | None = None,
        providers: dict[ProviderName, InferenceProvider] | None = None,
    ) -> None:
        env_provider = os.environ.get("RAWTTS_INFERENCE_PROVIDER", "mock").strip().lower()
        self._default_provider = (
            default_provider if default_provider is not None else ProviderName(env_provider)
        )
        self._providers: dict[ProviderName, InferenceProvider] = providers or {
            ProviderName.MOCK: MockInferenceProvider(),
            ProviderName.HTTP_WORKER: HttpWorkerProvider(),
            ProviderName.DG_INFRA_BATCH: DginfraBatchProvider(),
            ProviderName.VGPUMCP_SLOT: VgpumcpSlotProvider(),
        }

    def get_provider(self, provider: ProviderName | None = None) -> InferenceProvider:
        target = provider or self._default_provider
        impl = self._providers.get(target)
        if impl is None:
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                f"Unknown inference provider: {target}",
            )
        return impl

    async def warmup(self, provider: ProviderName | None = None) -> ProviderHealthResult:
        return await self.get_provider(provider).warmup()

    async def synthesize(
        self,
        segments: list[SpeechSegment],
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        speed: float = 1.0,
        provider: ProviderName | None = None,
        quality_params: dict[str, Any] | None = None,
    ) -> SynthesisAudioResult:
        impl = self.get_provider(provider)
        return await impl.synthesize(
            segments,
            ref_audio_bytes=ref_audio_bytes,
            ref_transcript=ref_transcript,
            speed=speed,
            quality_params=quality_params,
        )
