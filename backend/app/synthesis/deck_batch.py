"""Slide-deck batch synthesis, SRT generation, and ZIP packaging (A23)."""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import zipfile
from collections.abc import Awaitable, Callable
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
    utc_now,
)
from app.storage.blob_store import BlobStore
from app.storage.repository import JobRepository
from app.synthesis.normalizer import SpeechSegment, TaiwanTextNormalizer
from app.synthesis.providers.router import InferenceRouter

MAX_DECK_SLIDES = 200
ProgressCallback = Callable[[SynthesisJob], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class SlideInput:
    """Single slide narration input for batch synthesis."""

    slide_id: str
    text: str
    pause_after_ms: int = 400


@dataclass(frozen=True, slots=True)
class DeckBatchResult:
    """Completed or empty batch synthesis result."""

    outcome: OutcomeClass
    job: SynthesisJob
    sample_id: str | None = None
    checkpoint_id: str | None = None


def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as SRT timestamp HH:MM:SS,mmm."""
    total_ms = max(0, int(round(seconds * 1000.0)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def build_slide_srt(text: str, duration_sec: float) -> str:
    """Build a single-cue SRT subtitle file for a synthesized slide clip."""
    end_ts = format_srt_timestamp(max(0.05, duration_sec))
    clean_text = text.strip()
    return f"1\n00:00:00,000 --> {end_ts}\n{clean_text}\n"


class DeckBatchService:
    """Bounded-parallel slide-deck TTS coordinator emitting WAV, SRT, and ZIP."""

    def __init__(
        self,
        normalizer: TaiwanTextNormalizer,
        router: InferenceRouter,
        blob_store: BlobStore,
        job_repo: JobRepository,
        *,
        max_concurrency: int = 4,
    ) -> None:
        self._normalizer = normalizer
        self._router = router
        self._blobs = blob_store
        self._jobs = job_repo
        self._max_concurrency = max(1, max_concurrency)

    async def execute_batch(
        self,
        voice: VoiceProfile,
        slides: list[SlideInput],
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        speed: float | None = None,
        dict_overrides: dict[str, str] | None = None,
        provider: ProviderName | None = None,
        quality_params: dict[str, Any] | None = None,
        url_ttl_seconds: int = 900,
        on_progress: ProgressCallback | None = None,
    ) -> DeckBatchResult:
        """Synthesize all speakable slides concurrently, generate SRTs, and store ZIP."""
        if len(slides) > MAX_DECK_SLIDES:
            raise RawTTSError(
                ErrorCode.QUOTA_EXCEEDED,
                f"Slide count {len(slides)} exceeds max {MAX_DECK_SLIDES}",
                outcome=OutcomeClass.NOT_RUN,
            )

        selected_provider = provider or self._router.get_provider().name
        job_id = f"job_{secrets.token_hex(8)}"
        now = utc_now()
        job = SynthesisJob(
            job_id=job_id,
            tenant_id=voice.tenant_id,
            voice_id=voice.voice_id,
            kind=JobKind.DECK_BATCH,
            provider=selected_provider,
            status=JobStatus.QUEUED,
            progress_seq=0,
            completed_items=0,
            total_items=len(slides),
            created_at=now,
            updated_at=now,
        )
        await self._jobs.create_job(job)
        if on_progress is not None:
            await on_progress(job)

        # Normalize all slides first to filter empty notes
        prepared: list[tuple[SlideInput, list[SpeechSegment]]] = []
        for slide in slides:
            norm = self._normalizer.normalize(
                slide.text,
                voice_dict=voice.pronunciation_dict,
                dict_overrides=dict_overrides,
            )
            if norm.outcome == OutcomeClass.EMPTY:
                continue
            segs = list(norm.segments)
            if slide.pause_after_ms > 0:
                segs.append(SpeechSegment(kind="pause", pause_ms=slide.pause_after_ms))
            prepared.append((slide, segs))

        if not prepared:
            job.status = JobStatus.EMPTY
            job.progress_seq += 1
            job.total_items = 0
            job.updated_at = utc_now()
            await self._jobs.update_job(job)
            if on_progress is not None:
                await on_progress(job)
            return DeckBatchResult(
                outcome=OutcomeClass.EMPTY,
                job=job,
                sample_id=sample_id,
                checkpoint_id=checkpoint_id,
            )

        job.status = JobStatus.RUNNING
        job.total_items = len(prepared)
        job.progress_seq += 1
        job.updated_at = utc_now()
        await self._jobs.update_job(job)
        if on_progress is not None:
            await on_progress(job)

        sem = asyncio.Semaphore(self._max_concurrency)
        lock = asyncio.Lock()
        eff_speed = speed if speed is not None else voice.default_speed
        eff_ref_transcript = ref_transcript if ref_transcript is not None else voice.ref_transcript

        async def _run_slide(
            idx: int, slide: SlideInput, segs: list[SpeechSegment]
        ) -> tuple[int, SynthesisJobItem, bytes, bytes]:
            async with sem:
                audio = await self._router.synthesize(
                    segs,
                    ref_audio_bytes=ref_audio_bytes,
                    ref_transcript=eff_ref_transcript,
                    speed=eff_speed,
                    provider=selected_provider,
                    quality_params=quality_params,
                )
                wav_key = f"jobs/{job_id}/slides/{slide.slide_id}.wav"
                srt_key = f"jobs/{job_id}/slides/{slide.slide_id}.srt"
                srt_bytes = build_slide_srt(slide.text, audio.duration_sec).encode("utf-8")

                await self._blobs.put_blob(
                    wav_key,
                    audio.wav_bytes,
                    content_type="audio/wav",
                    expected_sha256=audio.sha256,
                )
                await self._blobs.put_blob(
                    srt_key,
                    srt_bytes,
                    content_type="text/plain; charset=utf-8",
                )

                item = SynthesisJobItem(
                    item_id=slide.slide_id,
                    audio_url=self._blobs.sign_url(wav_key, ttl_seconds=url_ttl_seconds),
                    srt_url=self._blobs.sign_url(srt_key, ttl_seconds=url_ttl_seconds),
                    duration_sec=round(audio.duration_sec, 3),
                    sample_rate=audio.sample_rate,
                    sha256=audio.sha256,
                )
                async with lock:
                    job.completed_items += 1
                    job.progress_seq += 1
                    job.updated_at = utc_now()
                    await self._jobs.update_job(job)
                    if on_progress is not None:
                        await on_progress(job)
                return idx, item, audio.wav_bytes, srt_bytes

        try:
            results = await asyncio.gather(
                *[_run_slide(i, slide, segs) for i, (slide, segs) in enumerate(prepared)]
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

        results.sort(key=lambda row: row[0])
        ordered_items = [row[1] for row in results]

        manifest = {
            "job_id": job_id,
            "voice_id": voice.voice_id,
            "provider": selected_provider.value,
            "checkpoint_id": checkpoint_id,
            "item_count": len(ordered_items),
            "items": [item.model_dump() for item in ordered_items],
        }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        manifest_key = f"jobs/{job_id}/manifest.json"
        await self._blobs.put_blob(
            manifest_key, manifest_bytes, content_type="application/json"
        )

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", manifest_bytes)
            for _, item, wav_bytes, srt_bytes in results:
                zf.writestr(f"slides/{item.item_id}.wav", wav_bytes)
                zf.writestr(f"slides/{item.item_id}.srt", srt_bytes)

        archive_key = f"jobs/{job_id}/deck.zip"
        await self._blobs.put_blob(
            archive_key, zip_buf.getvalue(), content_type="application/zip"
        )

        job.items = ordered_items
        job.archive_url = self._blobs.sign_url(archive_key, ttl_seconds=url_ttl_seconds)
        job.status = JobStatus.OK
        job.progress_seq += 1
        job.updated_at = utc_now()
        await self._jobs.update_job(job)
        if on_progress is not None:
            await on_progress(job)

        return DeckBatchResult(
            outcome=OutcomeClass.OK,
            job=job,
            sample_id=sample_id,
            checkpoint_id=checkpoint_id,
        )
