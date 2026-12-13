"""WAV validation, SNR/clipping quality gates, and -23 LUFS normalization (A12)."""

from __future__ import annotations

import hashlib
import io
import math
import re
import secrets
import wave
from dataclasses import dataclass

import numpy as np

from app.corpus.asr import AsrProvider
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import AudioMetrics, VoiceProfile, VoiceSample, VoiceStatus, utc_now
from app.storage.blob_store import BlobStore
from app.storage.repository import VoiceRepository
from app.voices.auto_asr import auto_transcribe_wav_bytes
from app.voices.prompt_sets import PROMPT_SET_V1, get_prompt_by_id
from app.voices.service import VoiceService

MIN_SAMPLE_RATE = 16000
CLIPPING_THRESHOLD = 0.99
MAX_CONSECUTIVE_CLIPPED_SAMPLES = 5
MIN_SNR_DB = 18.0
TARGET_LUFS = -23.0
ACTIVE_FRAME_RMS_FLOOR = 0.002


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Typed result returned by AudioIngestService.ingest_clip / ingest_direct_sample."""

    outcome: OutcomeClass
    voice: VoiceProfile
    metrics: AudioMetrics
    preview_url: str
    transcript_auto_generated: bool = False


@dataclass(frozen=True, slots=True)
class PromptSampleIngestResult:
    """Typed result returned by AudioIngestService.ingest_prompt_sample."""

    sample: VoiceSample
    voice: VoiceProfile
    completed_prompts: int
    total_prompts: int
    audio_url: str


def _decode_pcm_wav(raw_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decode 16-bit or 24-bit PCM WAV bytes into mono float64 samples in [-1.0, 1.0]."""
    if len(raw_bytes) < 44 or raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WAVE":
        raise RawTTSError(
            ErrorCode.AUDIO_FORMAT_UNSUPPORTED,
            "Uploaded audio must be a valid RIFF/WAVE PCM file",
        )
    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sample_rate = wf.getframerate()
            comptype = wf.getcomptype()
            nframes = wf.getnframes()
            frames = wf.readframes(nframes)
    except (wave.Error, EOFError) as exc:
        raise RawTTSError(
            ErrorCode.AUDIO_FORMAT_UNSUPPORTED,
            f"Invalid WAV container: {exc}",
        ) from exc

    if comptype != "NONE" or sampwidth not in (2, 3) or channels not in (1, 2):
        raise RawTTSError(
            ErrorCode.AUDIO_FORMAT_UNSUPPORTED,
            "Only uncompressed 16-bit or 24-bit mono/stereo PCM WAV is supported",
        )
    if sample_rate < MIN_SAMPLE_RATE or nframes == 0:
        raise RawTTSError(
            ErrorCode.AUDIO_FORMAT_UNSUPPORTED,
            f"Sample rate must be >= {MIN_SAMPLE_RATE} Hz with non-zero frames",
        )

    if sampwidth == 2:
        pcm = np.frombuffer(frames, dtype="<i2").astype(np.float64) / 32768.0
    else:
        raw_u8 = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3)
        signed = (
            raw_u8[:, 0].astype(np.int32)
            | (raw_u8[:, 1].astype(np.int32) << 8)
            | (raw_u8[:, 2].astype(np.int32) << 16)
        )
        signed = np.where(signed & 0x800000, signed - 0x1000000, signed)
        pcm = signed.astype(np.float64) / 8388608.0

    if channels == 2:
        pcm = pcm.reshape(-1, 2).mean(axis=1)
    return pcm, sample_rate


def _encode_pcm16_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    """Encode mono float64 samples in [-1.0, 1.0] into 16-bit PCM WAV bytes."""
    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = np.round(clipped * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _has_consecutive_clipping(samples: np.ndarray) -> bool:
    """Return True if >= 0.99 full scale occurs across > 5 consecutive samples."""
    clipped_mask = np.abs(samples) >= CLIPPING_THRESHOLD
    if not np.any(clipped_mask):
        return False
    # Run-length check using padded diff
    padded = np.concatenate(([False], clipped_mask, [False]))
    diffs = np.diff(padded.astype(np.int8))
    starts = np.flatnonzero(diffs == 1)
    ends = np.flatnonzero(diffs == -1)
    max_run = int(np.max(ends - starts)) if starts.size else 0
    return max_run > MAX_CONSECUTIVE_CLIPPED_SAMPLES


def _compute_frame_rms(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """Split signal into 20ms frames and compute RMS per frame."""
    frame_len = max(1, int(sample_rate * 0.02))
    usable = (len(samples) // frame_len) * frame_len
    if usable == 0:
        return np.array([float(np.sqrt(np.mean(samples**2)))], dtype=np.float64)
    frames = samples[:usable].reshape(-1, frame_len)
    return np.sqrt(np.mean(frames**2, axis=1))


def _analyze_and_normalize(
    raw_bytes: bytes,
    *,
    enforce_snr: bool = True,
) -> tuple[bytes, AudioMetrics]:
    """Validate WAV quality gates and normalize loudness to -23 LUFS."""
    samples, sample_rate = _decode_pcm_wav(raw_bytes)
    if _has_consecutive_clipping(samples):
        raise RawTTSError(
            ErrorCode.AUDIO_CLIPPED,
            "Audio hits digital full scale (>= 0.99) across > 5 consecutive samples",
        )

    duration_sec = float(len(samples) / sample_rate)
    if duration_sec <= 0.0:
        raise RawTTSError(
            ErrorCode.AUDIO_TOO_SHORT,
            "Uploaded WAV has zero duration",
            outcome=OutcomeClass.EMPTY,
        )

    frame_rms = _compute_frame_rms(samples, sample_rate)
    active_mask = frame_rms >= ACTIVE_FRAME_RMS_FLOOR
    if not np.any(active_mask):
        raise RawTTSError(
            ErrorCode.AUDIO_TOO_SHORT,
            "Uploaded WAV contained pure silence (0 active speech frames)",
            outcome=OutcomeClass.EMPTY,
        )

    noise_rms = max(float(np.percentile(frame_rms, 10)), 1e-7)
    signal_rms = float(np.mean(frame_rms[active_mask]))
    snr_db = 20.0 * math.log10(max(signal_rms, 1e-7) / noise_rms)
    if enforce_snr and snr_db < MIN_SNR_DB:
        raise RawTTSError(
            ErrorCode.AUDIO_LOW_SNR,
            f"Estimated SNR {snr_db:.1f} dB is below required {MIN_SNR_DB:.1f} dB",
        )

    active_mean_sq = max(float(np.mean(frame_rms[active_mask] ** 2)), 1e-12)
    current_lufs = -0.691 + 10.0 * math.log10(active_mean_sq)
    gain_linear = 10.0 ** ((TARGET_LUFS - current_lufs) / 20.0)
    normalized = samples * gain_linear

    peak_after = float(np.max(np.abs(normalized)))
    if peak_after > 0.98:
        normalized = normalized * (0.98 / peak_after)
        peak_after = 0.98

    norm_sq = max(float(np.mean((normalized**2))) if not np.any(active_mask) else float(np.mean((_compute_frame_rms(normalized, sample_rate)[active_mask]) ** 2)), 1e-12)
    final_lufs = -0.691 + 10.0 * math.log10(norm_sq)
    peak_dbfs = 20.0 * math.log10(max(peak_after, 1e-9))

    out_bytes = _encode_pcm16_wav(normalized, sample_rate)
    metrics = AudioMetrics(
        duration_sec=round(duration_sec, 3),
        sample_rate=sample_rate,
        snr_db=round(snr_db, 2),
        lufs=round(final_lufs, 2),
        peak_dbfs=round(peak_dbfs, 2),
    )
    return out_bytes, metrics


class AudioIngestService:
    """Server-side audio normalization, optional consent archival, and best-effort auto-ASR (A12)."""

    def __init__(
        self,
        voice_repo: VoiceRepository,
        blob_store: BlobStore,
        voice_service: VoiceService,
        *,
        auto_asr_provider: AsrProvider | None = None,
        auto_asr_timeout_sec: float | None = None,
    ) -> None:
        self._repo = voice_repo
        self._blobs = blob_store
        self._voices = voice_service
        self._auto_asr = auto_asr_provider
        self._auto_asr_timeout_sec = auto_asr_timeout_sec

    @property
    def auto_asr_provider(self) -> AsrProvider | None:
        return self._auto_asr

    @property
    def auto_asr_timeout_sec(self) -> float | None:
        return self._auto_asr_timeout_sec

    async def ingest_clip(
        self,
        raw_token: str,
        *,
        reference_wav: bytes,
        consent_wav: bytes | None = None,
        ref_transcript: str = "",
        consent_code: str | None = None,
    ) -> IngestResult:
        """Validate invite and reference WAV (optional consent WAV), normalize to -23 LUFS, and persist."""
        _ = consent_code  # Retained for backward-compatible invite payloads; consent gate retired
        invite, voice = await self._voices.validate_invite(raw_token)

        # Validate reference (and optional consent) clips BEFORE any DB/blob mutation
        norm_consent_wav: bytes | None = None
        if consent_wav:
            norm_consent_wav, _ = _analyze_and_normalize(
                consent_wav,
                enforce_snr=False,
            )
        norm_ref_wav, metrics = _analyze_and_normalize(
            reference_wav,
            enforce_snr=True,
        )

        ref_key = f"voices/{voice.voice_id}/ref_{invite.invite_id}.wav"
        consent_key = (
            f"voices/{voice.voice_id}/consent_{invite.invite_id}.wav"
            if norm_consent_wav is not None
            else None
        )
        result = await self._persist_ingested_sample(
            voice,
            ref_key=ref_key,
            norm_ref_wav=norm_ref_wav,
            metrics=metrics,
            ref_transcript=ref_transcript,
            consent_key=consent_key,
            norm_consent_wav=norm_consent_wav,
        )
        await self._voices.consume_invite(invite)
        return result

    async def ingest_direct_sample(
        self,
        voice_id: str,
        *,
        reference_wav: bytes,
        ref_transcript: str = "",
        consent_wav: bytes | None = None,
    ) -> IngestResult:
        """Validate and ingest a reference WAV directly from Studio UI without an invite token."""
        voice = await self._voices.get_voice(voice_id)
        norm_ref_wav, metrics = _analyze_and_normalize(
            reference_wav,
            enforce_snr=True,
        )
        norm_consent_wav: bytes | None = None
        if consent_wav:
            norm_consent_wav, _ = _analyze_and_normalize(
                consent_wav,
                enforce_snr=False,
            )

        stamp = utc_now().strftime("%Y%m%d%H%M%S%f")
        ref_key = f"voices/{voice.voice_id}/ref_direct_{stamp}.wav"
        consent_key = (
            f"voices/{voice.voice_id}/consent_direct_{stamp}.wav"
            if norm_consent_wav is not None
            else None
        )
        return await self._persist_ingested_sample(
            voice,
            ref_key=ref_key,
            norm_ref_wav=norm_ref_wav,
            metrics=metrics,
            ref_transcript=ref_transcript,
            consent_key=consent_key,
            norm_consent_wav=norm_consent_wav,
        )

    async def _persist_ingested_sample(
        self,
        voice: VoiceProfile,
        *,
        ref_key: str,
        norm_ref_wav: bytes,
        metrics: AudioMetrics,
        ref_transcript: str,
        consent_key: str | None,
        norm_consent_wav: bytes | None,
    ) -> IngestResult:
        clean_transcript = (ref_transcript or "").strip()
        transcript_auto_generated = False
        if not clean_transcript:
            clean_transcript, transcript_auto_generated = await auto_transcribe_wav_bytes(
                norm_ref_wav,
                asr_provider=self._auto_asr,
                timeout_sec=self._auto_asr_timeout_sec,
            )

        await self._blobs.put_blob(ref_key, norm_ref_wav, content_type="audio/wav")
        if consent_key is not None and norm_consent_wav is not None:
            await self._blobs.put_blob(consent_key, norm_consent_wav, content_type="audio/wav")

        now = utc_now()
        self._voices.assert_transition(voice.status, VoiceStatus.PREVIEW_READY)
        voice.ref_audio_key = ref_key
        voice.ref_transcript = clean_transcript
        if consent_key is not None:
            voice.consent_audio_key = consent_key
        voice.consent_verified_at = now
        voice.audio_metrics = metrics
        voice.status = VoiceStatus.PREVIEW_READY
        voice.updated_at = now

        updated_voice = await self._repo.update_voice(voice)
        preview_url = self._blobs.sign_url(ref_key, ttl_seconds=900)
        return IngestResult(
            outcome=OutcomeClass.OK,
            voice=updated_voice,
            metrics=metrics,
            preview_url=preview_url,
            transcript_auto_generated=transcript_auto_generated,
        )

    def sign_blob_url(self, key: str, *, ttl_seconds: int = 900) -> str:
        """Sign a stored blob key for client playback or corpus manifest export."""
        return self._blobs.sign_url(key, ttl_seconds=ttl_seconds)

    async def ingest_prompt_sample(
        self,
        voice_id: str,
        tenant_id: str,
        *,
        reference_wav: bytes,
        prompt_id: str,
        transcript: str,
        style_tag: str | None = None,
        title: str | None = None,
        set_primary: bool = False,
    ) -> PromptSampleIngestResult:
        """Validate/normalize a prompt recording, persist VoiceSample, and sync primary voice."""
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        clean_prompt_id = re.sub(r"[^a-zA-Z0-9_-]+", "_", prompt_id.strip()) or "custom"
        clean_transcript = transcript.strip()
        if not clean_transcript:
            raise RawTTSError(
                ErrorCode.AUDIO_FORMAT_UNSUPPORTED,
                "transcript must not be blank",
                http_status=422,
            )

        norm_ref_wav, metrics = _analyze_and_normalize(
            reference_wav,
            enforce_snr=True,
        )
        sha256 = hashlib.sha256(norm_ref_wav).hexdigest()
        stamp = utc_now().strftime("%Y%m%d%H%M%S%f")
        audio_key = f"voices/{voice.voice_id}/samples/{clean_prompt_id}_{stamp}.wav"
        await self._blobs.put_blob(
            audio_key,
            norm_ref_wav,
            content_type="audio/wav",
            expected_sha256=sha256,
        )

        existing_samples = await self._repo.list_samples(tenant_id, voice.voice_id)
        has_primary = any(s.is_primary for s in existing_samples)
        replacing_primary = clean_prompt_id != "custom" and any(
            s.prompt_id == clean_prompt_id and s.is_primary for s in existing_samples
        )
        is_primary = bool(set_primary or not has_primary or replacing_primary)

        prompt_def = get_prompt_by_id(clean_prompt_id)
        resolved_style = (
            style_tag.strip()
            if style_tag and style_tag.strip()
            else (prompt_def.style_tag if prompt_def else "custom")
        )
        resolved_title = (
            title.strip()
            if title and title.strip()
            else (prompt_def.title if prompt_def else clean_prompt_id)
        )

        sample = VoiceSample(
            sample_id=f"smp_{secrets.token_hex(8)}",
            tenant_id=tenant_id,
            voice_id=voice.voice_id,
            prompt_id=clean_prompt_id,
            style_tag=resolved_style,
            title=resolved_title,
            transcript=clean_transcript,
            audio_key=audio_key,
            sha256=sha256,
            duration_sec=metrics.duration_sec,
            sample_rate=metrics.sample_rate,
            snr_db=metrics.snr_db,
            lufs=metrics.lufs,
            peak_dbfs=metrics.peak_dbfs,
            is_primary=is_primary,
            created_at=utc_now(),
        )
        saved_sample = await self._repo.upsert_prompt_sample(sample)

        updated_voice = voice
        now = utc_now()
        needs_update = False
        if voice.consent_verified_at is None:
            voice.consent_verified_at = now
            needs_update = True
        if is_primary:
            if voice.status.value in ("DRAFT", "PENDING_CONSENT"):
                voice.status = VoiceStatus.PREVIEW_READY
            voice.ref_audio_key = saved_sample.audio_key
            voice.ref_transcript = saved_sample.transcript
            voice.audio_metrics = metrics
            needs_update = True
        if needs_update:
            voice.updated_at = now
            updated_voice = await self._repo.update_voice(voice)

        all_samples = await self._repo.list_samples(tenant_id, voice.voice_id)
        completed_prompts = len(
            {s.prompt_id for s in all_samples if get_prompt_by_id(s.prompt_id) is not None}
        )
        return PromptSampleIngestResult(
            sample=saved_sample,
            voice=updated_voice,
            completed_prompts=completed_prompts,
            total_prompts=len(PROMPT_SET_V1),
            audio_url=self._blobs.sign_url(saved_sample.audio_key, ttl_seconds=900),
        )
