"""Pluggable CPU ONNX Silero-VAD pause-boundary speech slicer and 48kHz WAV extractor (A12)."""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.voices.ingest import _decode_pcm_wav, _encode_pcm16_wav

SILERO_FRAME_SAMPLES = 512  # 32 ms at 16 kHz
SILERO_V5_CONTEXT_SAMPLES = 64  # 4 ms rolling context required by Silero VAD v5 ONNX at 16 kHz
HARD_MIN_CLIP_SEC = 2.5
DEFAULT_MIN_CLIP_SEC = 3.0
DEFAULT_MAX_CLIP_SEC = 12.0
DEFAULT_MERGE_GAP_SEC = 0.4


@dataclass(frozen=True, slots=True)
class SpeechInterval:
    """Detected speech span in milliseconds."""

    start_ms: int
    end_ms: int

    @property
    def duration_sec(self) -> float:
        return max(0.0, (self.end_ms - self.start_ms) / 1000.0)


@dataclass(frozen=True, slots=True)
class SlicedClip:
    """Sample-accurate 48kHz PCM WAV slice extracted from a master recording."""

    index: int
    start_ms: int
    end_ms: int
    duration_sec: float
    sample_rate: int
    wav_bytes: bytes


@dataclass(frozen=True, slots=True)
class SliceResult:
    """Outcome-bearing result from VadSpeechSlicer."""

    outcome: OutcomeClass
    clips: list[SlicedClip]
    error_code: ErrorCode | None = None


@runtime_checkable
class SpeechSlicer(Protocol):
    """Protocol for CPU speech-activity detectors returning millisecond speech intervals."""

    name: str

    def detect_speech_intervals(
        self, samples_16k: np.ndarray, sample_rate: int = 16000
    ) -> list[SpeechInterval]: ...


def _probs_to_intervals(
    probs: list[float],
    *,
    frame_ms: float,
    total_ms: int,
    speech_threshold: float = 0.5,
    exit_threshold: float = 0.35,
    min_silence_ms: int = 250,
    speech_pad_ms: int = 180,
) -> list[SpeechInterval]:
    """Convert frame speech probabilities into hysteresis-filtered millisecond intervals."""
    intervals: list[SpeechInterval] = []
    in_speech = False
    start_idx = 0
    silence_frames = 0
    min_silence_frames = max(1, int(round(min_silence_ms / frame_ms)))

    for idx, prob in enumerate(probs):
        if not in_speech:
            if prob >= speech_threshold:
                in_speech = True
                start_idx = idx
                silence_frames = 0
        else:
            if prob < exit_threshold:
                silence_frames += 1
                if silence_frames >= min_silence_frames:
                    end_idx = idx - silence_frames + 1
                    s_ms = max(0, int(round(start_idx * frame_ms)) - speech_pad_ms)
                    e_ms = min(total_ms, int(round(end_idx * frame_ms)) + speech_pad_ms)
                    if e_ms > s_ms:
                        intervals.append(SpeechInterval(start_ms=s_ms, end_ms=e_ms))
                    in_speech = False
                    silence_frames = 0
            else:
                silence_frames = 0

    if in_speech:
        s_ms = max(0, int(round(start_idx * frame_ms)) - speech_pad_ms)
        e_ms = total_ms
        if e_ms > s_ms:
            intervals.append(SpeechInterval(start_ms=s_ms, end_ms=e_ms))
    return intervals


class SileroOnnxSpeechSlicer:
    """CPU ONNX silero-vad speech interval detector (fails loud if runtime/model missing)."""

    name = "silero-vad"

    def __init__(
        self,
        *,
        model_path: str | Path | None = None,
        speech_threshold: float = 0.5,
        frame_prob_fn: Callable[[np.ndarray], float] | None = None,
    ) -> None:
        self._model_path = (
            Path(model_path)
            if model_path is not None
            else (
                Path(os.environ["RAWTTS_SILERO_VAD_MODEL_PATH"])
                if os.environ.get("RAWTTS_SILERO_VAD_MODEL_PATH", "").strip()
                else None
            )
        )
        self._speech_threshold = speech_threshold
        self._frame_prob_fn = frame_prob_fn
        self._session: Any = None

    def _resolve_model_path(self) -> Path:
        if self._model_path is not None and self._model_path.is_file():
            return self._model_path
        try:
            silero_mod = importlib.import_module("silero_vad")
            pkg_root = Path(silero_mod.__file__).resolve().parent
            candidate = pkg_root / "data" / "silero_vad.onnx"
            if candidate.is_file():
                return candidate
        except ModuleNotFoundError:
            pass
        raise RawTTSError(
            ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
            "silero-vad ONNX model file is missing; install silero-vad or set "
            "RAWTTS_SILERO_VAD_MODEL_PATH (zero silent fallback)",
            outcome=OutcomeClass.FAILED,
        )

    def _ensure_session(self) -> Any:
        if self._session is not None:
            return self._session
        try:
            ort = importlib.import_module("onnxruntime")
        except ModuleNotFoundError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                "CPU onnxruntime is not installed for silero-vad slicer (zero silent fallback)",
                outcome=OutcomeClass.FAILED,
            ) from exc

        model_file = self._resolve_model_path()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(model_file),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        return self._session

    def detect_speech_intervals(
        self, samples_16k: np.ndarray, sample_rate: int = 16000
    ) -> list[SpeechInterval]:
        """Run streaming 512-sample CPU ONNX inference and return detected speech intervals."""
        if sample_rate != 16000:
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                f"SileroOnnxSpeechSlicer requires 16000 Hz audio, got {sample_rate} Hz",
            )
        audio = np.asarray(samples_16k, dtype=np.float32)
        total_ms = int(round(len(audio) * 1000.0 / sample_rate))
        if len(audio) < SILERO_FRAME_SAMPLES:
            return []

        probs: list[float] = []
        if self._frame_prob_fn is not None:
            for pos in range(0, len(audio) - SILERO_FRAME_SAMPLES + 1, SILERO_FRAME_SAMPLES):
                chunk = audio[pos : pos + SILERO_FRAME_SAMPLES]
                probs.append(float(self._frame_prob_fn(chunk)))
        else:
            session = self._ensure_session()
            input_names = {inp.name for inp in session.get_inputs()}
            sr_arr = np.array(16000, dtype=np.int64)
            if "state" in input_names:
                state = np.zeros((2, 1, 128), dtype=np.float32)
                context = np.zeros((1, SILERO_V5_CONTEXT_SAMPLES), dtype=np.float32)
                for pos in range(0, len(audio) - SILERO_FRAME_SAMPLES + 1, SILERO_FRAME_SAMPLES):
                    chunk = audio[pos : pos + SILERO_FRAME_SAMPLES].reshape(1, -1)
                    x = np.concatenate([context, chunk], axis=1)
                    out, state = session.run(None, {"input": x, "state": state, "sr": sr_arr})
                    context = x[:, -SILERO_V5_CONTEXT_SAMPLES:]
                    probs.append(float(np.squeeze(out)))
            else:
                h_arr = np.zeros((2, 1, 64), dtype=np.float32)
                c_arr = np.zeros((2, 1, 64), dtype=np.float32)
                for pos in range(0, len(audio) - SILERO_FRAME_SAMPLES + 1, SILERO_FRAME_SAMPLES):
                    chunk = audio[pos : pos + SILERO_FRAME_SAMPLES].reshape(1, -1)
                    out, h_arr, c_arr = session.run(
                        None, {"input": chunk, "h": h_arr, "c": c_arr, "sr": sr_arr}
                    )
                    probs.append(float(np.squeeze(out)))

        frame_ms = (SILERO_FRAME_SAMPLES / sample_rate) * 1000.0
        return _probs_to_intervals(
            probs,
            frame_ms=frame_ms,
            total_ms=total_ms,
            speech_threshold=self._speech_threshold,
        )


class EnergyPauseSpeechSlicer:
    """Explicitly selected deterministic CPU RMS energy pause detector (never silent fallback)."""

    name = "energy"

    def __init__(self, *, rms_threshold: float = 0.012) -> None:
        self._rms_threshold = rms_threshold

    def detect_speech_intervals(
        self, samples_16k: np.ndarray, sample_rate: int = 16000
    ) -> list[SpeechInterval]:
        """Detect active speech spans from 32ms frame RMS levels."""
        audio = np.asarray(samples_16k, dtype=np.float64)
        total_ms = int(round(len(audio) * 1000.0 / sample_rate))
        if len(audio) < SILERO_FRAME_SAMPLES:
            return []
        probs: list[float] = []
        for pos in range(0, len(audio) - SILERO_FRAME_SAMPLES + 1, SILERO_FRAME_SAMPLES):
            chunk = audio[pos : pos + SILERO_FRAME_SAMPLES]
            rms = float(np.sqrt(np.mean(chunk**2)))
            probs.append(1.0 if rms >= self._rms_threshold else 0.0)
        frame_ms = (SILERO_FRAME_SAMPLES / sample_rate) * 1000.0
        return _probs_to_intervals(
            probs,
            frame_ms=frame_ms,
            total_ms=total_ms,
            speech_threshold=0.5,
            exit_threshold=0.5,
        )


def _find_lowest_energy_split_ms(
    samples_16k: np.ndarray,
    sample_rate: int,
    *,
    search_start_ms: int,
    search_end_ms: int,
) -> int:
    """Locate the local-minimum RMS pause point inside [search_start_ms, search_end_ms]."""
    win = max(1, int(sample_rate * 0.05))  # 50 ms energy window
    s_idx = max(0, int(search_start_ms * sample_rate / 1000))
    e_idx = min(len(samples_16k), int(search_end_ms * sample_rate / 1000))
    if e_idx - s_idx <= win:
        return (search_start_ms + search_end_ms) // 2
    best_pos = (s_idx + e_idx) // 2
    best_energy = float("inf")
    step = max(1, win // 2)
    for pos in range(s_idx, e_idx - win + 1, step):
        seg = samples_16k[pos : pos + win]
        energy = float(np.mean(seg**2))
        if energy < best_energy:
            best_energy = energy
            best_pos = pos + win // 2
    return int(round(best_pos * 1000.0 / sample_rate))


class VadSpeechSlicer:
    """Coordinates pause-boundary merging/splitting and sample-accurate 48kHz WAV slicing (A12)."""

    def __init__(
        self,
        backend: SpeechSlicer | None = None,
        *,
        merge_gap_sec: float = DEFAULT_MERGE_GAP_SEC,
        hard_min_clip_sec: float = HARD_MIN_CLIP_SEC,
    ) -> None:
        self._backend = backend if backend is not None else self._build_default_backend()
        self._merge_gap_ms = int(round(merge_gap_sec * 1000))
        self._hard_min_ms = int(round(hard_min_clip_sec * 1000))

    @staticmethod
    def _build_default_backend() -> SpeechSlicer:
        mode = os.environ.get("RAWTTS_SLICER_BACKEND", "silero-vad").strip().lower() or "silero-vad"
        if mode == "silero-vad":
            return SileroOnnxSpeechSlicer()
        if mode == "energy":
            return EnergyPauseSpeechSlicer()
        raise RawTTSError(
            ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
            f"Unsupported RAWTTS_SLICER_BACKEND: {mode}",
            outcome=OutcomeClass.FAILED,
        )

    def normalize_intervals(
        self,
        raw_intervals: list[SpeechInterval],
        samples_16k: np.ndarray,
        sample_rate: int,
        *,
        min_clip_sec: float = DEFAULT_MIN_CLIP_SEC,
        max_clip_sec: float = DEFAULT_MAX_CLIP_SEC,
    ) -> list[SpeechInterval]:
        """Merge short pauses, split spans > max_clip_sec at low-energy pauses, drop < 2.5s."""
        if not raw_intervals:
            return []

        min_ms = int(round(min_clip_sec * 1000))
        max_ms = int(round(max_clip_sec * 1000))

        merged: list[SpeechInterval] = []
        for interval in sorted(raw_intervals, key=lambda x: x.start_ms):
            if not merged:
                merged.append(interval)
                continue
            prev = merged[-1]
            gap = interval.start_ms - prev.end_ms
            combined_len = interval.end_ms - prev.start_ms
            if gap <= self._merge_gap_ms and combined_len <= max_ms:
                merged[-1] = SpeechInterval(start_ms=prev.start_ms, end_ms=interval.end_ms)
            else:
                merged.append(interval)

        bounded: list[SpeechInterval] = []
        for span in merged:
            cur_start = span.start_ms
            while span.end_ms - cur_start > max_ms:
                search_lo = cur_start + max(self._hard_min_ms, min_ms)
                search_hi = min(span.end_ms - self._hard_min_ms, cur_start + max_ms)
                if search_hi <= search_lo:
                    split_ms = cur_start + max_ms
                else:
                    split_ms = _find_lowest_energy_split_ms(
                        samples_16k,
                        sample_rate,
                        search_start_ms=search_lo,
                        search_end_ms=search_hi,
                    )
                bounded.append(SpeechInterval(start_ms=cur_start, end_ms=split_ms))
                cur_start = split_ms
            bounded.append(SpeechInterval(start_ms=cur_start, end_ms=span.end_ms))

        return [iv for iv in bounded if (iv.end_ms - iv.start_ms) >= self._hard_min_ms]

    def slice_audio(
        self,
        master_48k_path: Path,
        analysis_16k_path: Path,
        *,
        min_clip_sec: float = DEFAULT_MIN_CLIP_SEC,
        max_clip_sec: float = DEFAULT_MAX_CLIP_SEC,
    ) -> SliceResult:
        """Segment 16kHz analysis track and slice sample-accurate 48kHz PCM WAV clips."""
        analysis_samples, sr_16k = _decode_pcm_wav(analysis_16k_path.read_bytes())
        master_samples, sr_48k = _decode_pcm_wav(master_48k_path.read_bytes())

        raw_intervals = self._backend.detect_speech_intervals(analysis_samples, sr_16k)
        final_intervals = self.normalize_intervals(
            raw_intervals,
            analysis_samples,
            sr_16k,
            min_clip_sec=min_clip_sec,
            max_clip_sec=max_clip_sec,
        )
        if not final_intervals:
            return SliceResult(
                outcome=OutcomeClass.EMPTY,
                clips=[],
                error_code=ErrorCode.CORPUS_NO_SPEECH_SEGMENTS,
            )

        clips: list[SlicedClip] = []
        total_master = len(master_samples)
        for idx, iv in enumerate(final_intervals, start=1):
            s_sample = max(0, min(total_master, int(round(iv.start_ms * sr_48k / 1000.0))))
            e_sample = max(s_sample, min(total_master, int(round(iv.end_ms * sr_48k / 1000.0))))
            seg = master_samples[s_sample:e_sample]
            if len(seg) == 0:
                continue
            wav_bytes = _encode_pcm16_wav(seg, sr_48k)
            clips.append(
                SlicedClip(
                    index=idx,
                    start_ms=iv.start_ms,
                    end_ms=iv.end_ms,
                    duration_sec=round(len(seg) / sr_48k, 3),
                    sample_rate=sr_48k,
                    wav_bytes=wav_bytes,
                )
            )

        if not clips:
            return SliceResult(
                outcome=OutcomeClass.EMPTY,
                clips=[],
                error_code=ErrorCode.CORPUS_NO_SPEECH_SEGMENTS,
            )
        return SliceResult(outcome=OutcomeClass.OK, clips=clips)
