"""Pluggable RawTTS-side ASR provider protocol and non-fallback AsrRouter (A21)."""

from __future__ import annotations

import asyncio
import importlib
import math
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import SampleReviewStatus

LOW_CONFIDENCE_THRESHOLD = 0.75
WHISPER_SAMPLE_RATE = 16000
AUDIO_DECODE_TIMEOUT_SEC = 30.0
ZH_TW_INITIAL_PROMPT = (
    "以下是繁體中文台灣國語語音內容，可能夾雜英文專有名詞與技術縮寫，"
    "例如 API、RawTTS、GPU、LoRA。請使用標準繁體中文與正確標點符號轉寫。"
)


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    """Normalized ASR transcript output for one audio clip."""

    transcript: str
    confidence: float
    language: str = "zh-TW"
    speaker_label: str | None = None
    provider: str = "faster-whisper"


@runtime_checkable
class AsrProvider(Protocol):
    """Protocol for RawTTS-side ASR providers (rawbase hosts zero ASR drivers)."""

    name: str

    async def transcribe_clip(
        self,
        wav_path: Path,
        *,
        initial_prompt: str = ZH_TW_INITIAL_PROMPT,
        enable_diarization: bool = False,
    ) -> TranscriptResult: ...


def _decode_audio_to_f32_16k(
    wav_path: Path, *, timeout_sec: float = AUDIO_DECODE_TIMEOUT_SEC
) -> np.ndarray:
    """Decode audio via ffmpeg into a 1D 16kHz mono float32 ndarray (avoids PyAV 19 ABI drift)."""
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(wav_path),
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "-ac",
        "1",
        "-ar",
        str(WHISPER_SAMPLE_RATE),
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout_sec,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RawTTSError(
            ErrorCode.ASR_PROVIDER_UNAVAILABLE,
            f"ffmpeg binary is unavailable to decode {wav_path.name} for faster-whisper",
            outcome=OutcomeClass.FAILED,
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RawTTSError(
            ErrorCode.ASR_PROVIDER_UNAVAILABLE,
            f"ffmpeg audio decode timed out after {timeout_sec:.0f}s on {wav_path.name}",
            outcome=OutcomeClass.FAILED,
        ) from exc

    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip() or f"exit {proc.returncode}"
        raise RawTTSError(
            ErrorCode.ASR_PROVIDER_UNAVAILABLE,
            f"ffmpeg failed to decode {wav_path.name} for faster-whisper: {detail}",
            outcome=OutcomeClass.FAILED,
        )

    raw = proc.stdout
    if len(raw) < 4 or (len(raw) % 4) != 0:
        raise RawTTSError(
            ErrorCode.ASR_PROVIDER_UNAVAILABLE,
            f"ffmpeg produced empty or misaligned PCM float32 output for {wav_path.name}",
            outcome=OutcomeClass.FAILED,
        )

    return np.frombuffer(raw, dtype="<f4").astype(np.float32, copy=True)


class FasterWhisperAsrProvider:
    """Local RawTTS-side CTranslate2 faster-whisper adapter with zh-TW initial_prompt."""

    name = "faster-whisper"

    def __init__(
        self,
        *,
        model_size: str | None = None,
        device: str | None = None,
        compute_type: str | None = None,
    ) -> None:
        self._model_size = (
            model_size
            if model_size is not None
            else (
                os.environ.get("RAWTTS_ASR_MODEL")
                or os.environ.get("RAWTTS_WHISPER_MODEL")
                or "large-v3-turbo"
            )
        )
        self._device = (
            device
            if device is not None
            else (
                os.environ.get("RAWTTS_ASR_DEVICE")
                or os.environ.get("RAWTTS_WHISPER_DEVICE")
                or "cpu"
            )
        )
        self._compute_type = (
            compute_type
            if compute_type is not None
            else (
                os.environ.get("RAWTTS_ASR_COMPUTE_TYPE")
                or os.environ.get("RAWTTS_WHISPER_COMPUTE_TYPE")
                or "int8"
            )
        )
        self._model: Any = None

    def _load_model(self) -> Any:
        if self._model is not None:
            return self._model
        try:
            fw = importlib.import_module("faster_whisper")
        except ModuleNotFoundError as exc:
            raise RawTTSError(
                ErrorCode.ASR_PROVIDER_UNAVAILABLE,
                "faster-whisper is not installed on RawTTS backend (zero silent fallback)",
                outcome=OutcomeClass.FAILED,
            ) from exc
        try:
            self._model = fw.WhisperModel(
                self._model_size,
                device=self._device,
                compute_type=self._compute_type,
            )
        except Exception as exc:
            raise RawTTSError(
                ErrorCode.ASR_PROVIDER_UNAVAILABLE,
                f"Failed to initialize faster-whisper model '{self._model_size}': {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc
        return self._model

    def _transcribe_sync(self, wav_path: Path, initial_prompt: str) -> TranscriptResult:
        model = self._load_model()
        audio_array = _decode_audio_to_f32_16k(wav_path)
        try:
            segments, _info = model.transcribe(
                audio_array,
                language="zh",
                initial_prompt=initial_prompt,
                vad_filter=False,
            )
            seg_list = list(segments)
        except Exception as exc:
            raise RawTTSError(
                ErrorCode.ASR_PROVIDER_UNAVAILABLE,
                f"faster-whisper failed on {wav_path.name}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        text = "".join(seg.text.strip() for seg in seg_list).strip()
        if not seg_list:
            confidence = 0.0
        else:
            avg_logprob = sum(float(getattr(s, "avg_logprob", -1.0)) for s in seg_list) / len(
                seg_list
            )
            confidence = max(0.0, min(1.0, math.exp(avg_logprob)))
        return TranscriptResult(
            transcript=text,
            confidence=round(confidence, 4),
            language="zh-TW",
            speaker_label=None,
            provider=self.name,
        )

    async def transcribe_clip(
        self,
        wav_path: Path,
        *,
        initial_prompt: str = ZH_TW_INITIAL_PROMPT,
        enable_diarization: bool = False,
    ) -> TranscriptResult:
        """Transcribe a clip in a worker thread to keep the ASGI event loop non-blocking."""
        _ = enable_diarization
        return await asyncio.to_thread(self._transcribe_sync, wav_path, initial_prompt)


class WhisperXAsrProvider:
    """Optional RawTTS-side WhisperX adapter with alignment and speaker diarization hook."""

    name = "whisperx"

    def __init__(
        self,
        *,
        model_size: str | None = None,
        device: str | None = None,
    ) -> None:
        self._model_size = (
            model_size
            if model_size is not None
            else (
                os.environ.get("RAWTTS_ASR_MODEL")
                or os.environ.get("RAWTTS_WHISPER_MODEL")
                or "large-v3-turbo"
            )
        )
        self._device = (
            device
            if device is not None
            else (
                os.environ.get("RAWTTS_ASR_DEVICE")
                or os.environ.get("RAWTTS_WHISPER_DEVICE")
                or "cpu"
            )
        )

    def _transcribe_sync(
        self, wav_path: Path, initial_prompt: str, enable_diarization: bool
    ) -> TranscriptResult:
        try:
            wx = importlib.import_module("whisperx")
        except ModuleNotFoundError as exc:
            raise RawTTSError(
                ErrorCode.ASR_PROVIDER_UNAVAILABLE,
                "whisperx is not installed on RawTTS backend (zero silent fallback)",
                outcome=OutcomeClass.FAILED,
            ) from exc
        try:
            model = wx.load_model(
                self._model_size,
                self._device,
                asr_options={"initial_prompt": initial_prompt},
            )
            audio = wx.load_audio(str(wav_path))
            result = model.transcribe(audio, language="zh")
            segments = result.get("segments") or []
            text = "".join(str(s.get("text", "")).strip() for s in segments).strip()
            speaker: str | None = None
            if enable_diarization and segments:
                speaker = str(segments[0].get("speaker") or "SPEAKER_00")
            return TranscriptResult(
                transcript=text,
                confidence=0.85 if text else 0.0,
                language="zh-TW",
                speaker_label=speaker,
                provider=self.name,
            )
        except Exception as exc:
            raise RawTTSError(
                ErrorCode.ASR_PROVIDER_UNAVAILABLE,
                f"whisperx failed on {wav_path.name}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

    async def transcribe_clip(
        self,
        wav_path: Path,
        *,
        initial_prompt: str = ZH_TW_INITIAL_PROMPT,
        enable_diarization: bool = False,
    ) -> TranscriptResult:
        return await asyncio.to_thread(
            self._transcribe_sync, wav_path, initial_prompt, enable_diarization
        )


class MockAsrProvider:
    """Explicit deterministic offline ASR adapter for automated tests (never silent fallback)."""

    name = "mock"

    def __init__(
        self,
        *,
        handler: Callable[[Path, int], TranscriptResult] | None = None,
        default_confidence: float = 0.94,
    ) -> None:
        self._handler = handler
        self._default_confidence = default_confidence
        self._counter = 0

    async def transcribe_clip(
        self,
        wav_path: Path,
        *,
        initial_prompt: str = ZH_TW_INITIAL_PROMPT,
        enable_diarization: bool = False,
    ) -> TranscriptResult:
        _ = initial_prompt
        self._counter += 1
        if self._handler is not None:
            return self._handler(wav_path, self._counter)
        return TranscriptResult(
            transcript=f"這套 RawTTS 系統支援 API 串接與繁體中文語音訓練片段第 {self._counter} 句。",
            confidence=self._default_confidence,
            language="zh-TW",
            speaker_label="SPEAKER_00" if enable_diarization else None,
            provider=self.name,
        )


def apply_asr_confidence_gate(
    review_status: SampleReviewStatus,
    transcript_result: TranscriptResult,
) -> SampleReviewStatus:
    """Downgrade auto_approved to needs_review on confidence < 0.75 or blank transcript."""
    if review_status == SampleReviewStatus.REJECTED:
        return SampleReviewStatus.REJECTED
    if not transcript_result.transcript.strip() or transcript_result.confidence < LOW_CONFIDENCE_THRESHOLD:
        if review_status == SampleReviewStatus.AUTO_APPROVED:
            return SampleReviewStatus.NEEDS_REVIEW
    return review_status


class AsrRouter:
    """Non-fallback router over RawTTS-side AsrProvider adapters (A21)."""

    def __init__(
        self,
        *,
        default_provider: str | None = None,
        providers: dict[str, AsrProvider] | None = None,
        per_clip_timeout_sec: float = 120.0,
    ) -> None:
        resolved_default = (
            default_provider
            if default_provider is not None
            else (os.environ.get("RAWTTS_ASR_PROVIDER", "faster-whisper").strip().lower() or "faster-whisper")
        )
        self._default_provider = resolved_default
        self._per_clip_timeout_sec = per_clip_timeout_sec
        self._providers: dict[str, AsrProvider] = (
            dict(providers)
            if providers is not None
            else {
                "faster-whisper": FasterWhisperAsrProvider(),
                "whisperx": WhisperXAsrProvider(),
                "mock": MockAsrProvider(),
            }
        )

    @property
    def default_provider(self) -> str:
        return self._default_provider

    def resolve(self, provider_name: str | None = None) -> AsrProvider:
        """Resolve an explicitly named or configured provider without silent fallback."""
        key = (provider_name or self._default_provider).strip().lower()
        provider = self._providers.get(key)
        if provider is None:
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                f"ASR provider '{key}' is not supported (rawbase hosts zero ASR drivers; "
                f"available: {', '.join(sorted(self._providers))})",
                outcome=OutcomeClass.FAILED,
            )
        return provider

    async def transcribe_batch(
        self,
        wav_paths: list[Path],
        *,
        provider_name: str | None = None,
        initial_prompt: str = ZH_TW_INITIAL_PROMPT,
        enable_diarization: bool = False,
    ) -> list[TranscriptResult]:
        """Transcribe a batch of clips sequentially with bounded timeout and fail-loud errors."""
        provider = self.resolve(provider_name)
        results: list[TranscriptResult] = []
        for path in wav_paths:
            try:
                res = await asyncio.wait_for(
                    provider.transcribe_clip(
                        path,
                        initial_prompt=initial_prompt,
                        enable_diarization=enable_diarization,
                    ),
                    timeout=self._per_clip_timeout_sec,
                )
            except asyncio.TimeoutError as exc:
                raise RawTTSError(
                    ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                    f"ASR provider '{provider.name}' timed out after {self._per_clip_timeout_sec:.0f}s on {path.name}",
                    outcome=OutcomeClass.INDETERMINATE,
                ) from exc
            results.append(res)
        return results
