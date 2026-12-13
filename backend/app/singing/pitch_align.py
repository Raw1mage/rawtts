"""Dry vocal activity gate, auto/manual semitone key alignment, and 0700 scratch staging (A13 leaf)."""

from __future__ import annotations

import io
import math
import os
import shutil
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.errors import ErrorCode, OutcomeClass, RawTTSError

SILENCE_VOCAL_THRESHOLD_DBFS = -55.0


@dataclass(frozen=True, slots=True)
class WavInfo:
    """Verified PCM WAV header metrics."""

    sample_rate: int
    channels: int
    sample_width: int
    n_frames: int
    duration_sec: float


@dataclass(frozen=True, slots=True)
class AlignedStemBundle:
    """Output of VocalPitchAligner carrying vocal activity outcome and staged scratch paths."""

    outcome: OutcomeClass
    vocal_rms_dbfs: float
    pitch_shift_mode: str
    semi_tone_shift: int
    scratch_dir: Path | None = None
    raw_vocals_path: Path | None = None
    instrumental_path: Path | None = None
    error_code: ErrorCode | None = None
    error_message: str | None = None


def resolve_singing_scratch_root() -> Path:
    """Resolve scratch root strictly under $XDG_CACHE_HOME/scratch/rawtts-singing (never /tmp)."""
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    root = (base / "scratch" / "rawtts-singing").resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def create_job_scratch_dir(singing_job_id: str) -> Path:
    """Create a private 0700 per-job scratch directory under the XDG cache root."""
    safe_id = "".join(ch for ch in singing_job_id if ch.isalnum() or ch in ("_", "-"))
    if not safe_id:
        raise ValueError("singing_job_id must contain safe identifier characters")
    job_dir = (resolve_singing_scratch_root() / safe_id).resolve()
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(job_dir, 0o700)
    except OSError:
        pass
    return job_dir


def cleanup_scratch_dir(scratch_dir: Path | None) -> None:
    """Best-effort recursive cleanup of a per-job scratch directory inside finally blocks."""
    if scratch_dir is not None and scratch_dir.exists():
        shutil.rmtree(scratch_dir, ignore_errors=True)


def probe_wav_info(wav_bytes: bytes) -> WavInfo:
    """Parse and validate a RIFF/WAVE PCM payload."""
    if len(wav_bytes) < 44 or wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise RawTTSError(
            ErrorCode.SINGING_SEPARATION_FAILED,
            "Invalid WAV header (expected RIFF/WAVE PCM)",
            outcome=OutcomeClass.FAILED,
        )
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate = int(wf.getframerate())
            channels = int(wf.getnchannels())
            width = int(wf.getsampwidth())
            frames = int(wf.getnframes())
    except wave.Error as exc:
        raise RawTTSError(
            ErrorCode.SINGING_SEPARATION_FAILED,
            f"Corrupt WAV stream: {exc}",
            outcome=OutcomeClass.FAILED,
        ) from exc
    if rate <= 0 or channels not in (1, 2) or frames <= 0:
        raise RawTTSError(
            ErrorCode.SINGING_SEPARATION_FAILED,
            f"Unsupported WAV geometry: rate={rate}, channels={channels}, frames={frames}",
            outcome=OutcomeClass.FAILED,
        )
    return WavInfo(
        sample_rate=rate,
        channels=channels,
        sample_width=width,
        n_frames=frames,
        duration_sec=round(frames / float(rate), 4),
    )


def measure_wav_rms_dbfs(wav_bytes: bytes) -> float:
    """Measure integrated RMS amplitude of a PCM WAV track in dBFS."""
    info = probe_wav_info(wav_bytes)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        raw = wf.readframes(info.n_frames)
    if not raw:
        return -120.0
    if info.sample_width == 2:
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    elif info.sample_width == 4:
        samples = np.frombuffer(raw, dtype=np.int32).astype(np.float64) / 2147483648.0
    elif info.sample_width == 1:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    else:
        # 24-bit PCM unpacked into signed 32-bit values
        raw_u8 = np.frombuffer(raw, dtype=np.uint8)
        triples = raw_u8[: (len(raw_u8) // 3) * 3].reshape(-1, 3)
        padded = np.zeros((triples.shape[0], 4), dtype=np.uint8)
        padded[:, 1:4] = triples
        samples = padded.view(np.int32).reshape(-1).astype(np.float64) / 2147483648.0
    if samples.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(samples))))
    if rms <= 1e-9:
        return -120.0
    return round(20.0 * math.log10(rms), 2)


class VocalPitchAligner:
    """Checks dry vocal activity (< -55 dBFS -> empty) and stages stems in 0700 scratch (A13)."""

    def __init__(self, *, silence_threshold_dbfs: float = SILENCE_VOCAL_THRESHOLD_DBFS) -> None:
        self._silence_threshold_dbfs = silence_threshold_dbfs

    def align(
        self,
        *,
        singing_job_id: str,
        raw_vocals_wav: bytes,
        instrumental_wav: bytes,
        pitch_shift_mode: str = "auto",
        semi_tone_shift: int = 0,
        scratch_dir: Path | None = None,
    ) -> AlignedStemBundle:
        """Gate silent vocal stems as empty and stage verified WAVs for SVC and mixing."""
        if pitch_shift_mode not in ("auto", "manual") or not (-12 <= semi_tone_shift <= 12):
            raise RawTTSError(
                ErrorCode.INVALID_PITCH_SHIFT,
                f"Invalid pitch shift configuration: mode={pitch_shift_mode}, shift={semi_tone_shift}",
                outcome=OutcomeClass.NOT_RUN,
            )

        vocal_rms_dbfs = measure_wav_rms_dbfs(raw_vocals_wav)
        probe_wav_info(instrumental_wav)

        if vocal_rms_dbfs < self._silence_threshold_dbfs:
            return AlignedStemBundle(
                outcome=OutcomeClass.EMPTY,
                vocal_rms_dbfs=vocal_rms_dbfs,
                pitch_shift_mode=pitch_shift_mode,
                semi_tone_shift=semi_tone_shift,
                error_code=ErrorCode.SINGING_NO_VOCALS_DETECTED,
                error_message=(
                    f"Separated dry vocal RMS ({vocal_rms_dbfs:.1f} dBFS) is below "
                    f"{self._silence_threshold_dbfs:.1f} dBFS (pure instrumental track)"
                ),
            )

        target_dir = scratch_dir if scratch_dir is not None else create_job_scratch_dir(singing_job_id)
        vocals_path = target_dir / "raw_vocals.wav"
        inst_path = target_dir / "instrumental.wav"
        vocals_path.write_bytes(raw_vocals_wav)
        inst_path.write_bytes(instrumental_wav)

        effective_shift = 0 if pitch_shift_mode == "auto" else semi_tone_shift
        return AlignedStemBundle(
            outcome=OutcomeClass.OK,
            vocal_rms_dbfs=vocal_rms_dbfs,
            pitch_shift_mode=pitch_shift_mode,
            semi_tone_shift=effective_shift,
            scratch_dir=target_dir,
            raw_vocals_path=vocals_path,
            instrumental_path=inst_path,
        )
