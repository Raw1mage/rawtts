"""A2 Synthesis orchestration facade coordinating normalizer, router, and deck batch."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import (
    JobKind,
    JobStatus,
    ProviderName,
    SynthesisJob,
    SynthesisJobItem,
    VoiceProfile,
    VoiceStatus,
    utc_now,
)
from app.storage.blob_store import BlobStore
from app.storage.repository import JobRepository, VoiceRepository
from app.storage.training_repo import TrainingRepository
from app.synthesis.deck_batch import DeckBatchResult, DeckBatchService, ProgressCallback, SlideInput
from app.synthesis.lora_binding import resolve_synthesis_checkpoint
from app.synthesis.normalizer import TaiwanTextNormalizer
from app.synthesis.providers.router import InferenceRouter, ProviderHealthResult


@dataclass(frozen=True, slots=True)
class SingleSynthesisResult:
    """Result returned by SynthesisFacade.synthesize_single."""

    outcome: OutcomeClass
    job: SynthesisJob
    audio_url: str
    duration_sec: float
    sample_rate: int
    sha256: str
    sample_id: str | None = None
    checkpoint_id: str | None = None


class SynthesisFacade:
    """Unified A2 facade for single synthesis, preview, warmup, and deck batch."""

    def __init__(
        self,
        voice_repo: VoiceRepository,
        job_repo: JobRepository,
        blob_store: BlobStore,
        *,
        training_repo: TrainingRepository | None = None,
        normalizer: TaiwanTextNormalizer | None = None,
        router: InferenceRouter | None = None,
        deck_batch: DeckBatchService | None = None,
    ) -> None:
        self._voices = voice_repo
        self._jobs = job_repo
        self._blobs = blob_store
        self._training = training_repo
        self._normalizer = normalizer or TaiwanTextNormalizer()
        self._router = router or InferenceRouter()
        self._deck_batch = deck_batch or DeckBatchService(
            self._normalizer, self._router, self._blobs, self._jobs
        )

    async def _load_voice_for_synth(
        self,
        voice_id: str,
        tenant_id: str,
        *,
        preview: bool,
        sample_id: str | None = None,
    ) -> tuple[VoiceProfile, bytes | None, str | None]:
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice not found: {voice_id}",
                outcome=OutcomeClass.NOT_RUN,
            )

        allowed = (
            {VoiceStatus.PREVIEW_READY, VoiceStatus.PUBLISHED}
            if preview
            else {VoiceStatus.PUBLISHED}
        )
        if voice.status not in allowed:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_PUBLISHED,
                f"Voice {voice_id} is {voice.status.value} and not eligible for synthesis",
                outcome=OutcomeClass.NOT_RUN,
            )

        if sample_id is not None:
            sample = await self._voices.get_sample(tenant_id, voice_id, sample_id)
            if sample is None:
                raise RawTTSError(
                    ErrorCode.VOICE_NOT_FOUND,
                    f"Voice sample not found: {sample_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )
            ref_bytes, _ = await self._blobs.get_blob(sample.audio_key)
            return voice, ref_bytes, sample.transcript

        ref_bytes: bytes | None = None
        if voice.ref_audio_key:
            ref_bytes, _ = await self._blobs.get_blob(voice.ref_audio_key)
        return voice, ref_bytes, voice.ref_transcript

    async def warmup(self, provider: ProviderName | None = None) -> ProviderHealthResult:
        """Warm up the configured or requested GPU satellite provider."""
        return await self._router.warmup(provider=provider)

    async def synthesize_single(
        self,
        voice_id: str,
        tenant_id: str,
        text: str,
        *,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        speed: float | None = None,
        dict_overrides: dict[str, str] | None = None,
        provider: ProviderName | None = None,
        quality_params: dict[str, Any] | None = None,
        preview: bool = False,
        url_ttl_seconds: int = 900,
        on_progress: ProgressCallback | None = None,
    ) -> SingleSynthesisResult:
        """Normalize text, dispatch single synthesis, store WAV, and update job state."""
        voice, ref_bytes, ref_transcript = await self._load_voice_for_synth(
            voice_id, tenant_id, preview=preview, sample_id=sample_id
        )
        eff_quality_params: dict[str, Any] = dict(quality_params or {})
        resolved_checkpoint_id: str | None = None
        if checkpoint_id is not None and checkpoint_id.strip():
            binding = await resolve_synthesis_checkpoint(
                training_repo=self._training,
                blob_store=self._blobs,
                tenant_id=tenant_id,
                voice_id=voice_id,
                checkpoint_id=checkpoint_id,
                requested_engine=eff_quality_params.get("engine"),
                url_ttl_seconds=url_ttl_seconds,
            )
            if binding is not None:
                resolved_checkpoint_id = binding.checkpoint_id
                eff_quality_params["engine"] = binding.engine
                eff_quality_params["checkpoint_id"] = binding.checkpoint_id
                eff_quality_params["lora_url"] = binding.lora_url
                eff_quality_params["lora_sha256"] = binding.lora_sha256
        norm = self._normalizer.normalize(
            text,
            voice_dict=voice.pronunciation_dict,
            dict_overrides=dict_overrides,
        )
        if norm.outcome == OutcomeClass.EMPTY:
            raise RawTTSError(
                ErrorCode.AUDIO_TOO_SHORT,
                "Input text contains zero speakable segments",
                http_status=422,
                outcome=OutcomeClass.EMPTY,
            )

        selected_provider = provider or self._router.get_provider().name
        job_id = f"job_{secrets.token_hex(8)}"
        now = utc_now()
        job = SynthesisJob(
            job_id=job_id,
            tenant_id=tenant_id,
            voice_id=voice_id,
            kind=JobKind.SINGLE,
            provider=selected_provider,
            status=JobStatus.QUEUED,
            progress_seq=0,
            completed_items=0,
            total_items=1,
            created_at=now,
            updated_at=now,
        )
        await self._jobs.create_job(job)
        if on_progress is not None:
            await on_progress(job)

        job.status = JobStatus.RUNNING
        job.progress_seq += 1
        job.updated_at = utc_now()
        await self._jobs.update_job(job)
        if on_progress is not None:
            await on_progress(job)

        eff_speed = speed if speed is not None else voice.default_speed
        try:
            audio = await self._router.synthesize(
                norm.segments,
                ref_audio_bytes=ref_bytes,
                ref_transcript=ref_transcript,
                speed=eff_speed,
                provider=selected_provider,
                quality_params=eff_quality_params or None,
            )
        except RawTTSError as exc:
            job.status = (
                JobStatus.INDETERMINATE
                if exc.outcome == OutcomeClass.INDETERMINATE
                else JobStatus.FAILED
            )
            job.error_code = exc.code.value
            job.error_message = exc.message
            job.updated_at = utc_now()
            await self._jobs.update_job(job)
            if on_progress is not None:
                await on_progress(job)
            raise

        wav_key = f"jobs/{job_id}/single.wav"
        await self._blobs.put_blob(
            wav_key,
            audio.wav_bytes,
            content_type="audio/wav",
            expected_sha256=audio.sha256,
        )
        audio_url = self._blobs.sign_url(wav_key, ttl_seconds=url_ttl_seconds)

        job.status = JobStatus.OK
        job.completed_items = 1
        job.progress_seq += 1
        job.items = [
            SynthesisJobItem(
                item_id="single",
                audio_url=audio_url,
                srt_url=None,
                duration_sec=round(audio.duration_sec, 3),
                sample_rate=audio.sample_rate,
                sha256=audio.sha256,
            )
        ]
        job.updated_at = utc_now()
        await self._jobs.update_job(job)
        if on_progress is not None:
            await on_progress(job)

        return SingleSynthesisResult(
            outcome=OutcomeClass.OK,
            job=job,
            audio_url=audio_url,
            duration_sec=round(audio.duration_sec, 3),
            sample_rate=audio.sample_rate,
            sha256=audio.sha256,
            sample_id=sample_id,
            checkpoint_id=resolved_checkpoint_id,
        )

    async def synthesize_deck(
        self,
        voice_id: str,
        tenant_id: str,
        slides: list[SlideInput],
        *,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        speed: float | None = None,
        dict_overrides: dict[str, str] | None = None,
        provider: ProviderName | None = None,
        quality_params: dict[str, Any] | None = None,
        url_ttl_seconds: int = 900,
        on_progress: ProgressCallback | None = None,
    ) -> DeckBatchResult:
        """Synthesize a multi-slide deck for a PUBLISHED voice."""
        voice, ref_bytes, ref_transcript = await self._load_voice_for_synth(
            voice_id, tenant_id, preview=False, sample_id=sample_id
        )
        eff_quality_params: dict[str, Any] = dict(quality_params or {})
        resolved_checkpoint_id: str | None = None
        if checkpoint_id is not None and checkpoint_id.strip():
            binding = await resolve_synthesis_checkpoint(
                training_repo=self._training,
                blob_store=self._blobs,
                tenant_id=tenant_id,
                voice_id=voice_id,
                checkpoint_id=checkpoint_id,
                requested_engine=eff_quality_params.get("engine"),
                url_ttl_seconds=url_ttl_seconds,
            )
            if binding is not None:
                resolved_checkpoint_id = binding.checkpoint_id
                eff_quality_params["engine"] = binding.engine
                eff_quality_params["checkpoint_id"] = binding.checkpoint_id
                eff_quality_params["lora_url"] = binding.lora_url
                eff_quality_params["lora_sha256"] = binding.lora_sha256
        return await self._deck_batch.execute_batch(
            voice,
            slides,
            ref_audio_bytes=ref_bytes,
            ref_transcript=ref_transcript,
            sample_id=sample_id,
            checkpoint_id=resolved_checkpoint_id,
            speed=speed,
            dict_overrides=dict_overrides,
            provider=provider,
            quality_params=eff_quality_params or None,
            url_ttl_seconds=url_ttl_seconds,
            on_progress=on_progress,
        )


SynthesisService = SynthesisFacade
