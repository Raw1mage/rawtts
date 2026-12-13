"""SingingProvider protocol, request/result models, MockSingingProvider, and Phase 3C rvc-v2 guard (A21 leaf)."""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import numpy as np

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.singing.pitch_align import probe_wav_info


@dataclass(frozen=True, slots=True)
class SingingConversionRequest:
    """Normalized inputs for singing voice conversion (A21 -> A22)."""

    singing_job_id: str
    voice_id: str
    dry_vocal_wav: bytes
    reference_voice_wav: bytes
    pitch_shift_mode: str = "auto"
    semi_tone_shift: int = 0
    checkpoint_id: str | None = None
    checkpoint_engine: str | None = None


@dataclass(frozen=True, slots=True)
class SingingConversionResult:
    """Converted 48kHz vocal stem and telemetry returned by a SingingProvider."""

    converted_vocal_wav: bytes
    sample_rate: int
    pitch_shift_applied: int
    driver_id: str
    vram_peak_mb: int | None = None


@runtime_checkable
class SingingProvider(Protocol):
    """Pluggable singing voice conversion adapter (Zero-Shot SoulX-Singer-SVC or future Phase 3C RVC)."""

    @property
    def name(self) -> ProviderName: ...

    async def convert(self, request: SingingConversionRequest) -> SingingConversionResult: ...

    async def health(self) -> dict[str, Any]: ...


def enforce_supported_svc_engine(checkpoint_engine: str | None) -> None:
    """Guard Phase 3C engines (rvc-v2) with explicit 501 SINGING_ENGINE_NOT_IMPLEMENTED."""
    if checkpoint_engine is None or not checkpoint_engine.strip():
        return
    clean = checkpoint_engine.strip().lower()
    if clean == "rvc-v2":
        raise RawTTSError(
            ErrorCode.SINGING_ENGINE_NOT_IMPLEMENTED,
            "Phase 3C singing engine 'rvc-v2' (Applio) is not implemented in Phase 3A/3B; "
            "omit checkpoint_id to use Zero-Shot SoulX-Singer-SVC",
            http_status=501,
            outcome=OutcomeClass.NOT_RUN,
        )
    if clean not in ("soulx-singer-svc", "voxcpm2", "voxcpm1.5"):
        raise RawTTSError(
            ErrorCode.SINGING_ENGINE_NOT_IMPLEMENTED,
            f"Unsupported singing checkpoint engine '{checkpoint_engine}'",
            http_status=501,
            outcome=OutcomeClass.NOT_RUN,
        )


class MockSingingProvider:
    """Deterministic zero-GPU singing voice conversion provider for CI tests."""

    @property
    def name(self) -> ProviderName:
        return ProviderName.MOCK

    async def convert(self, request: SingingConversionRequest) -> SingingConversionResult:
        enforce_supported_svc_engine(request.checkpoint_engine)
        info = probe_wav_info(request.dry_vocal_wav)
        applied_shift = 0 if request.pitch_shift_mode == "auto" else request.semi_tone_shift
        sample_rate = 48000
        duration = min(max(info.duration_sec, 0.2), 10.0)
        n = max(int(sample_rate * duration), 480)
        freq = 330.0 * (2.0 ** (applied_shift / 12.0))
        t = np.arange(n, dtype=np.float64) / sample_rate
        pcm = (0.24 * np.sin(2.0 * np.pi * freq * t) * 32767.0).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm.tobytes())
        return SingingConversionResult(
            converted_vocal_wav=buf.getvalue(),
            sample_rate=sample_rate,
            pitch_shift_applied=applied_shift,
            driver_id="mock_soulx_singer",
            vram_peak_mb=0,
        )

    async def health(self) -> dict[str, Any]:
        return {"ready": True, "driver": "mock_soulx_singer", "vram_peak_mb": 0}
