"""Deterministic per-clip SNR/clipping QC, -23 LUFS normalization, and classification (A13)."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

import numpy as np

from app.corpus.slicer import SlicedClip
from app.models import AudioMetrics, SampleReviewStatus
from app.voices.ingest import (
    ACTIVE_FRAME_RMS_FLOOR,
    MIN_SNR_DB,
    _analyze_and_normalize,
    _compute_frame_rms,
    _decode_pcm_wav,
    _has_consecutive_clipping,
)

AUTO_APPROVE_MIN_SNR_DB = 22.0
AUTO_APPROVE_MIN_DURATION_SEC = 3.0
AUTO_APPROVE_MAX_DURATION_SEC = 12.0
AUTO_APPROVE_MIN_ACTIVE_RATIO = 0.45


@dataclass(frozen=True, slots=True)
class ScoredClip:
    """QC-scored and (for passing clips) -23 LUFS normalized corpus clip."""

    index: int
    start_ms: int
    end_ms: int
    wav_bytes: bytes
    sha256: str
    metrics: AudioMetrics
    active_frame_ratio: float
    review_status: SampleReviewStatus
    rejection_reason: str | None = None


def _measure_raw_metrics(wav_bytes: bytes) -> tuple[AudioMetrics, float, bool]:
    """Compute acoustic metrics, active frame ratio, and clipping status without raising."""
    samples, sample_rate = _decode_pcm_wav(wav_bytes)
    duration_sec = round(float(len(samples) / sample_rate), 3)
    clipped = _has_consecutive_clipping(samples)
    frame_rms = _compute_frame_rms(samples, sample_rate)
    active_mask = frame_rms >= ACTIVE_FRAME_RMS_FLOOR
    active_ratio = float(np.mean(active_mask)) if len(frame_rms) else 0.0

    if not np.any(active_mask):
        snr_db = 0.0
        lufs = -90.0
    else:
        # Tight VAD slices may have <10% boundary silence; 2nd percentile of 20ms frames
        # measures true room-tone noise floor without confusing active speech for noise.
        noise_rms = max(float(np.percentile(frame_rms, 2)), 1e-7)
        signal_rms = float(np.mean(frame_rms[active_mask]))
        snr_db = 20.0 * math.log10(max(signal_rms, 1e-7) / noise_rms)
        active_sq = max(float(np.mean(frame_rms[active_mask] ** 2)), 1e-12)
        lufs = -0.691 + 10.0 * math.log10(active_sq)

    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    peak_dbfs = 20.0 * math.log10(max(peak, 1e-9))
    metrics = AudioMetrics(
        duration_sec=duration_sec,
        sample_rate=sample_rate,
        snr_db=round(snr_db, 2),
        lufs=round(lufs, 2),
        peak_dbfs=round(peak_dbfs, 2),
    )
    return metrics, round(active_ratio, 4), clipped


class CorpusClipScorer:
    """Reuses AudioIngestService quality gates to normalize and classify sliced clips (A13)."""

    def score_clip(self, clip: SlicedClip) -> ScoredClip:
        """Score, classify, and normalize a single 48kHz sliced clip."""
        raw_metrics, active_ratio, clipped = _measure_raw_metrics(clip.wav_bytes)

        if clipped:
            return ScoredClip(
                index=clip.index,
                start_ms=clip.start_ms,
                end_ms=clip.end_ms,
                wav_bytes=clip.wav_bytes,
                sha256=hashlib.sha256(clip.wav_bytes).hexdigest(),
                metrics=raw_metrics,
                active_frame_ratio=active_ratio,
                review_status=SampleReviewStatus.REJECTED,
                rejection_reason="AUDIO_CLIPPED",
            )

        if active_ratio <= 0.0:
            return ScoredClip(
                index=clip.index,
                start_ms=clip.start_ms,
                end_ms=clip.end_ms,
                wav_bytes=clip.wav_bytes,
                sha256=hashlib.sha256(clip.wav_bytes).hexdigest(),
                metrics=raw_metrics,
                active_frame_ratio=active_ratio,
                review_status=SampleReviewStatus.REJECTED,
                rejection_reason="AUDIO_PURE_SILENCE",
            )

        if raw_metrics.snr_db < MIN_SNR_DB:
            return ScoredClip(
                index=clip.index,
                start_ms=clip.start_ms,
                end_ms=clip.end_ms,
                wav_bytes=clip.wav_bytes,
                sha256=hashlib.sha256(clip.wav_bytes).hexdigest(),
                metrics=raw_metrics,
                active_frame_ratio=active_ratio,
                review_status=SampleReviewStatus.REJECTED,
                rejection_reason=f"AUDIO_LOW_SNR ({raw_metrics.snr_db:.1f} dB < {MIN_SNR_DB:.1f} dB)",
            )

        norm_bytes, norm_metrics = _analyze_and_normalize(clip.wav_bytes, enforce_snr=False)
        final_metrics = AudioMetrics(
            duration_sec=norm_metrics.duration_sec,
            sample_rate=norm_metrics.sample_rate,
            snr_db=raw_metrics.snr_db,
            lufs=norm_metrics.lufs,
            peak_dbfs=norm_metrics.peak_dbfs,
        )
        sha256 = hashlib.sha256(norm_bytes).hexdigest()

        qualifies_auto = (
            AUTO_APPROVE_MIN_DURATION_SEC <= final_metrics.duration_sec <= AUTO_APPROVE_MAX_DURATION_SEC
            and final_metrics.snr_db >= AUTO_APPROVE_MIN_SNR_DB
            and active_ratio >= AUTO_APPROVE_MIN_ACTIVE_RATIO
        )
        status = (
            SampleReviewStatus.AUTO_APPROVED
            if qualifies_auto
            else SampleReviewStatus.NEEDS_REVIEW
        )
        return ScoredClip(
            index=clip.index,
            start_ms=clip.start_ms,
            end_ms=clip.end_ms,
            wav_bytes=norm_bytes,
            sha256=sha256,
            metrics=final_metrics,
            active_frame_ratio=active_ratio,
            review_status=status,
        )

    def score_clips(self, clips: list[SlicedClip]) -> list[ScoredClip]:
        """Score and normalize all sliced clips deterministically."""
        return [self.score_clip(clip) for clip in clips]
