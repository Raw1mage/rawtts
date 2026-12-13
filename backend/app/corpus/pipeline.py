"""Async CORPUS_PREP orchestration facade emitting monotonic SSE progress (A1)."""

from __future__ import annotations

import asyncio
import secrets
from pathlib import Path
from typing import Any

from app.api.rest import EventBus
from app.corpus.asr import AsrRouter, TranscriptResult, apply_asr_confidence_gate
from app.corpus.importer import LongAudioImporter
from app.corpus.qc import CorpusClipScorer, ScoredClip
from app.corpus.slicer import DEFAULT_MAX_CLIP_SEC, DEFAULT_MIN_CLIP_SEC, VadSpeechSlicer
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import (
    JobKind,
    JobStatus,
    LongAudioImport,
    ProviderName,
    SampleReviewStatus,
    SynthesisJob,
    VoiceSample,
    utc_now,
)
from app.storage.blob_store import BlobStore
from app.storage.repository import JobRepository, VoiceRepository
from app.storage.training_repo import TrainingRepository


class CorpusPrepFacade:
    """Coordinates async long-audio import -> VAD -> QC -> ASR -> VoiceSample persistence (A1)."""

    def __init__(
        self,
        *,
        voice_repo: VoiceRepository,
        job_repo: JobRepository,
        training_repo: TrainingRepository,
        blob_store: BlobStore,
        importer: LongAudioImporter,
        slicer: VadSpeechSlicer,
        scorer: CorpusClipScorer,
        asr_router: AsrRouter,
        event_bus: EventBus | None = None,
    ) -> None:
        self._voices = voice_repo
        self._jobs = job_repo
        self._training = training_repo
        self._blobs = blob_store
        self._importer = importer
        self._slicer = slicer
        self._scorer = scorer
        self._asr = asr_router
        self._bus = event_bus
        self._tasks: dict[str, asyncio.Task[LongAudioImport]] = {}

    async def _emit_progress(
        self,
        job: SynthesisJob,
        record: LongAudioImport,
        *,
        stage: str,
        clips_done: int = 0,
        clips_total: int = 0,
    ) -> None:
        job.progress_seq += 1
        job.completed_items = clips_done
        job.total_items = clips_total
        job.updated_at = utc_now()
        record.updated_at = job.updated_at
        await self._jobs.update_job(job)
        await self._training.update_import(record)
        if self._bus is not None:
            payload: dict[str, Any] = {
                "job_id": job.job_id,
                "import_id": record.import_id,
                "voice_id": record.voice_id,
                "kind": job.kind.value,
                "stage": stage,
                "status": job.status.value,
                "progress_seq": job.progress_seq,
                "clips_done": clips_done,
                "clips_total": clips_total,
                "error_code": job.error_code,
                "error_message": job.error_message,
                "updated_at": job.updated_at.isoformat(),
            }
            await self._bus.publish("job_progress", payload)

    async def submit_import(
        self,
        *,
        tenant_id: str,
        voice_id: str,
        filename: str,
        content_type: str | None,
        raw_bytes: bytes,
        asr_provider: str | None = None,
        enable_diarization: bool = False,
        min_clip_sec: float = DEFAULT_MIN_CLIP_SEC,
        max_clip_sec: float = DEFAULT_MAX_CLIP_SEC,
    ) -> tuple[LongAudioImport, SynthesisJob]:
        """Preflight upload, store raw media, queue CORPUS_PREP job, and schedule background run."""
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise RawTTSError(ErrorCode.VOICE_NOT_FOUND, f"Voice not found: {voice_id}", outcome=OutcomeClass.NOT_RUN)

        mime_type, ext = self._importer.validate_upload(
            filename=filename, content_type=content_type, size_bytes=len(raw_bytes)
        )
        self._asr.resolve(asr_provider)

        import_id = f"imp_{secrets.token_hex(8)}"
        job_id = f"job_{secrets.token_hex(8)}"
        now = utc_now()
        raw_blob_key = await self._importer.persist_raw_media(
            voice_id=voice_id, import_id=import_id, raw_bytes=raw_bytes, mime_type=mime_type, ext=ext
        )

        job = SynthesisJob(
            job_id=job_id, tenant_id=tenant_id, voice_id=voice_id,
            kind=JobKind.CORPUS_PREP, provider=ProviderName.MOCK,
            status=JobStatus.QUEUED, progress_seq=0, created_at=now, updated_at=now,
        )
        await self._jobs.create_job(job)

        record = LongAudioImport(
            import_id=import_id, tenant_id=tenant_id, voice_id=voice_id, job_id=job_id,
            filename=Path(filename or f"{import_id}{ext}").name, mime_type=mime_type,
            raw_blob_key=raw_blob_key, status=JobStatus.QUEUED, created_at=now, updated_at=now,
        )
        await self._training.create_import(record)

        task = asyncio.create_task(
            self.run_import(
                record=record, job=job, ext=ext, asr_provider=asr_provider,
                enable_diarization=enable_diarization, min_clip_sec=min_clip_sec, max_clip_sec=max_clip_sec,
            )
        )
        self._tasks[import_id] = task
        task.add_done_callback(lambda _t, iid=import_id: self._tasks.pop(iid, None))
        return record, job

    async def wait_for_import(self, import_id: str, *, timeout: float = 60.0) -> LongAudioImport | None:
        """Await an in-flight import task if still running."""
        task = self._tasks.get(import_id)
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout) if task is not None else None

    async def _persist_scored_clips(
        self,
        record: LongAudioImport,
        scored: list[ScoredClip],
        asr_by_index: dict[int, TranscriptResult],
    ) -> tuple[int, int]:
        samples: list[VoiceSample] = []
        approved_count = 0
        rejected_count = 0
        now = utc_now()

        for clip in scored:
            audio_key = f"voices/{record.voice_id}/samples/imp_{record.import_id}_{clip.index:04d}.wav"
            await self._blobs.put_blob(
                audio_key, clip.wav_bytes, content_type="audio/wav", expected_sha256=clip.sha256
            )
            tr = asr_by_index.get(clip.index)
            final_status = clip.review_status
            transcript_text = tr.transcript.strip() if tr is not None else ""
            asr_conf = tr.confidence if tr is not None else None
            speaker_label = tr.speaker_label if tr is not None else None
            if tr is not None:
                final_status = apply_asr_confidence_gate(clip.review_status, tr)
            if final_status in (SampleReviewStatus.APPROVED, SampleReviewStatus.AUTO_APPROVED):
                approved_count += 1
            elif final_status == SampleReviewStatus.REJECTED:
                rejected_count += 1

            samples.append(
                VoiceSample(
                    sample_id=f"smp_{secrets.token_hex(8)}",
                    tenant_id=record.tenant_id,
                    voice_id=record.voice_id,
                    prompt_id=f"imp_{record.import_id}_{clip.index:04d}",
                    style_tag="corpus_slice",
                    title=f"{record.filename} #{clip.index:03d}",
                    transcript=transcript_text,
                    audio_key=audio_key,
                    sha256=clip.sha256,
                    duration_sec=clip.metrics.duration_sec,
                    sample_rate=clip.metrics.sample_rate,
                    snr_db=clip.metrics.snr_db,
                    lufs=clip.metrics.lufs,
                    peak_dbfs=clip.metrics.peak_dbfs,
                    is_primary=False,
                    source_import_id=record.import_id,
                    review_status=final_status,
                    asr_confidence=asr_conf,
                    start_ms=clip.start_ms,
                    end_ms=clip.end_ms,
                    speaker_label=speaker_label,
                    created_at=now,
                )
            )
        await self._training.insert_corpus_samples(samples)
        return approved_count, rejected_count

    async def run_import(
        self,
        *,
        record: LongAudioImport,
        job: SynthesisJob,
        ext: str,
        asr_provider: str | None = None,
        enable_diarization: bool = False,
        min_clip_sec: float = DEFAULT_MIN_CLIP_SEC,
        max_clip_sec: float = DEFAULT_MAX_CLIP_SEC,
    ) -> LongAudioImport:
        """Execute ffmpeg -> VAD -> QC -> ASR -> VoiceSample persistence with scratch cleanup."""
        scratch_dir: Path | None = None
        try:
            job.status = JobStatus.RUNNING
            record.status = JobStatus.RUNNING
            await self._emit_progress(job, record, stage="extracting")

            tracks = await self._importer.extract_tracks(
                voice_id=record.voice_id, import_id=record.import_id,
                raw_blob_key=record.raw_blob_key, ext=ext,
            )
            scratch_dir = tracks.scratch_dir
            record.duration_sec = tracks.duration_sec
            record.master_wav_key = tracks.master_wav_key

            await self._emit_progress(job, record, stage="slicing_qc")
            slice_res = await asyncio.to_thread(
                self._slicer.slice_audio, tracks.master_48k_path, tracks.analysis_16k_path,
                min_clip_sec=min_clip_sec, max_clip_sec=max_clip_sec,
            )
            if slice_res.outcome == OutcomeClass.EMPTY:
                code = (slice_res.error_code or ErrorCode.CORPUS_NO_SPEECH_SEGMENTS).value
                job.status = record.status = JobStatus.EMPTY
                job.error_code = record.error_code = code
                job.error_message = record.error_message = "No valid speech segments detected (>= 2.5s)"
                await self._emit_progress(job, record, stage="empty")
                return record

            scored = await asyncio.to_thread(self._scorer.score_clips, slice_res.clips)
            total_clips = len(scored)
            await self._emit_progress(job, record, stage="transcribing", clips_done=0, clips_total=total_clips)

            non_rejected = [c for c in scored if c.review_status != SampleReviewStatus.REJECTED]
            asr_paths: list[Path] = []
            for clip in non_rejected:
                p = scratch_dir / f"clip_{clip.index:04d}.wav"
                p.write_bytes(clip.wav_bytes)
                asr_paths.append(p)

            transcripts = await self._asr.transcribe_batch(
                asr_paths, provider_name=asr_provider, enable_diarization=enable_diarization
            )
            asr_by_index = {c.index: tr for c, tr in zip(non_rejected, transcripts, strict=True)}
            approved_count, rejected_count = await self._persist_scored_clips(record, scored, asr_by_index)

            record.total_clips = total_clips
            record.approved_clips = approved_count
            record.rejected_clips = rejected_count
            record.status = job.status = JobStatus.OK
            await self._emit_progress(job, record, stage="completed", clips_done=total_clips, clips_total=total_clips)
            return record
        except RawTTSError as exc:
            terminal = JobStatus.INDETERMINATE if exc.outcome == OutcomeClass.INDETERMINATE else JobStatus.FAILED
            job.status = record.status = terminal
            job.error_code = record.error_code = exc.code.value
            job.error_message = record.error_message = exc.message
            await self._emit_progress(job, record, stage=terminal.value)
            return record
        except Exception as exc:
            job.status = record.status = JobStatus.FAILED
            job.error_code = record.error_code = ErrorCode.STORAGE_IO_ERROR.value
            job.error_message = record.error_message = str(exc)
            await self._emit_progress(job, record, stage="failed")
            return record
        finally:
            self._importer.cleanup_scratch(scratch_dir)
