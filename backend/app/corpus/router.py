"""FastAPI REST & SSE router for Phase 2A long-audio corpus curation (A2)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Header, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.api.rest import EventBus
from app.corpus.exporter import CorpusSnapshotExporter
from app.corpus.pipeline import CorpusPrepFacade
from app.corpus.slicer import DEFAULT_MAX_CLIP_SEC, DEFAULT_MIN_CLIP_SEC
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import CorpusSnapshot, LongAudioImport, SampleReviewStatus, VoiceSample
from app.storage.blob_store import BlobStore
from app.storage.repository import JobRepository, VoiceRepository
from app.storage.training_repo import TrainingRepository


class PatchSampleRequest(BaseModel):
    """Request body for PATCH /api/voices/{voice_id}/samples/{sample_id}."""

    transcript: str | None = Field(default=None, max_length=4000)
    review_status: SampleReviewStatus | None = None


class BulkReviewRequest(BaseModel):
    """Request body for POST /api/voices/{voice_id}/samples/bulk-review."""

    sample_ids: list[str] | None = None
    source_import_id: str | None = None
    min_snr_db: float | None = None
    min_asr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    target_status: SampleReviewStatus


class CreateSnapshotRequest(BaseModel):
    """Request body for POST /api/voices/{voice_id}/corpus-snapshots."""

    include_prompt_bank: bool = True
    val_split_ratio: float = Field(default=0.1, ge=0.0, lt=0.5)


def _error_response(exc: RawTTSError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=exc.to_dict())


def _sample_payload(sample: VoiceSample, audio_url: str) -> dict[str, Any]:
    data = sample.model_dump(mode="json")
    data["audio_url"] = audio_url
    return data


def _import_payload(record: LongAudioImport) -> dict[str, Any]:
    return record.model_dump(mode="json")


def _snapshot_payload(
    snapshot: CorpusSnapshot, signed_urls: dict[str, str]
) -> dict[str, Any]:
    data = snapshot.model_dump(mode="json")
    data["signed_urls"] = signed_urls
    return data


def create_corpus_router(
    *,
    voice_repo: VoiceRepository,
    job_repo: JobRepository,
    training_repo: TrainingRepository,
    blob_store: BlobStore,
    pipeline: CorpusPrepFacade,
    exporter: CorpusSnapshotExporter,
    event_bus: EventBus | None = None,
    default_tenant: str = "default",
    dependencies: Sequence[Any] = (),
) -> APIRouter:
    """Create /api/voices/{voice_id}/long-audio-imports, curation, and snapshot routes (A2)."""
    router = APIRouter(prefix="/api", tags=["corpus"])
    deps = list(dependencies)

    def _resolve_tenant(x_tenant_id: str | None) -> str:
        return (x_tenant_id or default_tenant).strip() or default_tenant

    @router.post(
        "/voices/{voice_id}/long-audio-imports",
        status_code=202,
        dependencies=deps,
    )
    async def upload_long_audio(
        voice_id: str,
        media_file: Annotated[UploadFile, File(...)],
        asr_provider: Annotated[str | None, Form()] = None,
        enable_diarization: Annotated[bool, Form()] = False,
        min_clip_sec: Annotated[float, Form()] = DEFAULT_MIN_CLIP_SEC,
        max_clip_sec: Annotated[float, Form()] = DEFAULT_MAX_CLIP_SEC,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        try:
            raw_bytes = await media_file.read()
            record, job = await pipeline.submit_import(
                tenant_id=tenant_id,
                voice_id=voice_id,
                filename=media_file.filename or "upload.wav",
                content_type=media_file.content_type,
                raw_bytes=raw_bytes,
                asr_provider=asr_provider,
                enable_diarization=enable_diarization,
                min_clip_sec=min_clip_sec,
                max_clip_sec=max_clip_sec,
            )
            return JSONResponse(
                status_code=202,
                content={
                    "import_id": record.import_id,
                    "job_id": job.job_id,
                    "voice_id": voice_id,
                    "status": record.status.value,
                    "progress_seq": job.progress_seq,
                    "import": _import_payload(record),
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @router.get("/voices/{voice_id}/long-audio-imports", dependencies=deps)
    async def list_long_audio_imports(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        try:
            voice = await voice_repo.get_voice(voice_id, tenant_id=tenant_id)
            if voice is None:
                raise RawTTSError(
                    ErrorCode.VOICE_NOT_FOUND,
                    f"Voice not found: {voice_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )
            imports = await training_repo.list_imports(tenant_id, voice_id)
            outcome = OutcomeClass.OK if imports else OutcomeClass.EMPTY
            return JSONResponse(
                status_code=200,
                content={
                    "voice_id": voice_id,
                    "outcome": outcome.value,
                    "imports": [_import_payload(item) for item in imports],
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @router.patch("/voices/{voice_id}/samples/{sample_id}", dependencies=deps)
    async def patch_voice_sample(
        voice_id: str,
        sample_id: str,
        body: PatchSampleRequest,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        try:
            voice = await voice_repo.get_voice(voice_id, tenant_id=tenant_id)
            if voice is None:
                raise RawTTSError(
                    ErrorCode.VOICE_NOT_FOUND,
                    f"Voice not found: {voice_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )
            updated = await training_repo.update_sample_curation(
                tenant_id,
                voice_id,
                sample_id,
                transcript=body.transcript,
                review_status=body.review_status,
            )
            return JSONResponse(
                status_code=200,
                content={
                    "sample": _sample_payload(
                        updated, blob_store.sign_url(updated.audio_key, ttl_seconds=900)
                    )
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @router.post("/voices/{voice_id}/samples/bulk-review", dependencies=deps)
    async def bulk_review_samples(
        voice_id: str,
        body: BulkReviewRequest,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        try:
            voice = await voice_repo.get_voice(voice_id, tenant_id=tenant_id)
            if voice is None:
                raise RawTTSError(
                    ErrorCode.VOICE_NOT_FOUND,
                    f"Voice not found: {voice_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )
            updated_count = await training_repo.bulk_update_sample_review(
                tenant_id,
                voice_id,
                target_status=body.target_status,
                sample_ids=body.sample_ids,
                source_import_id=body.source_import_id,
                min_snr_db=body.min_snr_db,
                min_asr_confidence=body.min_asr_confidence,
            )
            return JSONResponse(
                status_code=200,
                content={
                    "voice_id": voice_id,
                    "target_status": body.target_status.value,
                    "updated_count": updated_count,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @router.post(
        "/voices/{voice_id}/corpus-snapshots",
        status_code=201,
        dependencies=deps,
    )
    async def create_corpus_snapshot(
        voice_id: str,
        body: CreateSnapshotRequest | None = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        req = body or CreateSnapshotRequest()
        try:
            result = await exporter.freeze(
                tenant_id=tenant_id,
                voice_id=voice_id,
                include_prompt_bank=req.include_prompt_bank,
                val_split_ratio=req.val_split_ratio,
            )
            return JSONResponse(
                status_code=201,
                content={
                    "snapshot": _snapshot_payload(result.snapshot, result.signed_urls),
                    "signed_urls": result.signed_urls,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @router.get("/voices/{voice_id}/corpus-snapshots", dependencies=deps)
    async def list_corpus_snapshots(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        try:
            voice = await voice_repo.get_voice(voice_id, tenant_id=tenant_id)
            if voice is None:
                raise RawTTSError(
                    ErrorCode.VOICE_NOT_FOUND,
                    f"Voice not found: {voice_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )
            snapshots = await training_repo.list_snapshots(tenant_id, voice_id)
            outcome = OutcomeClass.OK if snapshots else OutcomeClass.EMPTY
            return JSONResponse(
                status_code=200,
                content={
                    "voice_id": voice_id,
                    "outcome": outcome.value,
                    "snapshots": [
                        _snapshot_payload(s, exporter.sign_snapshot_urls(s))
                        for s in snapshots
                    ],
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @router.get("/jobs/{job_id}/events", dependencies=deps)
    async def job_sse_events(
        job_id: str,
        request: Request,
        once: bool = False,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> StreamingResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        job = await job_repo.get_job(job_id, tenant_id=tenant_id)
        if job is None:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Job not found: {job_id}",
                outcome=OutcomeClass.NOT_RUN,
            )

        async def _stream() -> AsyncIterator[str]:
            initial = {
                "job_id": job.job_id,
                "voice_id": job.voice_id,
                "kind": job.kind.value,
                "status": job.status.value,
                "progress_seq": job.progress_seq,
                "clips_done": job.completed_items,
                "clips_total": job.total_items,
                "error_code": job.error_code,
                "error_message": job.error_message,
                "updated_at": job.updated_at.isoformat(),
            }
            yield f"event: job_progress\ndata: {json.dumps(initial, ensure_ascii=False)}\n\n"
            if once or event_bus is None or job.status.value in ("ok", "failed", "empty", "indeterminate"):
                return
            queue = event_bus.subscribe()
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event_name, payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                        if payload.get("job_id") == job_id:
                            yield f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                            if payload.get("status") in ("ok", "failed", "empty", "indeterminate"):
                                break
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                event_bus.unsubscribe(queue)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router
