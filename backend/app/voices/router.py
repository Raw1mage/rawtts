"""A1 Voice lifecycle REST facade router (/api/voices/* and /api/invites/*)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Header, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.errors import RawTTSError
from app.models import LanguageTag, SampleReviewStatus, VoiceSample, VoiceStatus
from app.voices.auto_asr import MAX_PREVIEW_AUDIO_BYTES, transcribe_preview_audio
from app.voices.ingest import AudioIngestService
from app.voices.prompt_sets import PROMPT_SET_V1, PROMPT_SET_VERSION, get_prompt_by_id, list_prompt_dicts
from app.voices.publisher import VoicePublisher
from app.voices.service import VoiceService

router = APIRouter(prefix="/api", tags=["voices"])


class CreateVoiceRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=80)
    language_tags: list[LanguageTag] = Field(min_length=1)
    style_tags: list[str] = Field(default_factory=list)
    default_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    pronunciation_dict: dict[str, str] = Field(default_factory=dict)
    voice_id: str | None = None


class CreateInviteRequest(BaseModel):
    ttl_hours: int = Field(default=24, ge=1, le=168)
    prompt_script: list[str] | None = None


class UpdateDictRequest(BaseModel):
    pronunciation_dict: dict[str, str]
    replace: bool = False


class UpdateVoiceRequest(BaseModel):
    ref_transcript: str | None = Field(default=None, max_length=4000)
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    default_speed: float | None = Field(default=None, ge=0.5, le=2.0)


class PublishVoiceRequest(BaseModel):
    ref_transcript: str | None = None
    default_speed: float | None = Field(default=None, ge=0.5, le=2.0)


def _error_response(exc: RawTTSError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content=exc.to_dict())


def _sample_payload(sample: VoiceSample, audio_url: str) -> dict[str, Any]:
    data = sample.model_dump(mode="json")
    data["audio_url"] = audio_url
    return data


def create_voice_router(
    voice_service: VoiceService,
    ingest_service: AudioIngestService,
    publisher: VoicePublisher,
    *,
    default_tenant: str = "default",
    voice_dependencies: Sequence[Any] | None = None,
) -> APIRouter:
    """Build an APIRouter wired to VoiceService, AudioIngestService, and VoicePublisher."""
    api = APIRouter(prefix="/api", tags=["voices"])
    protected_deps = list(voice_dependencies or [])

    @api.post("/voices", status_code=201, dependencies=protected_deps)
    async def create_voice(
        body: CreateVoiceRequest,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            voice = await voice_service.create_voice(
                tenant_id=tenant_id,
                display_name=body.display_name,
                language_tags=body.language_tags,
                style_tags=body.style_tags,
                default_speed=body.default_speed,
                pronunciation_dict=body.pronunciation_dict,
                voice_id=body.voice_id,
            )
            return JSONResponse(status_code=201, content=voice.model_dump(mode="json"))
        except RawTTSError as exc:
            return _error_response(exc)

    @api.get("/voices", dependencies=protected_deps)
    async def list_voices(
        status: VoiceStatus | None = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        voices = await voice_service.list_voices(tenant_id=tenant_id, status=status)
        return JSONResponse(
            status_code=200,
            content={"voices": [v.model_dump(mode="json") for v in voices]},
        )

    @api.get("/voices/prompt-sets", dependencies=protected_deps)
    async def get_prompt_sets() -> JSONResponse:
        return JSONResponse(
            status_code=200,
            content={
                "version": PROMPT_SET_VERSION,
                "prompts": list_prompt_dicts(),
            },
        )

    @api.post("/voices/transcribe-preview", dependencies=protected_deps)
    async def transcribe_voice_preview(
        audio: Annotated[UploadFile, File(...)],
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        _ = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            audio_bytes = await audio.read(MAX_PREVIEW_AUDIO_BYTES + 1)
            payload = await transcribe_preview_audio(
                audio_bytes,
                asr_provider=ingest_service.auto_asr_provider,
                max_bytes=MAX_PREVIEW_AUDIO_BYTES,
                timeout_sec=ingest_service.auto_asr_timeout_sec,
            )
            return JSONResponse(status_code=200, content=payload)
        except RawTTSError as exc:
            return _error_response(exc)

    @api.get("/voices/{voice_id}", dependencies=protected_deps)
    async def get_voice(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            voice = await voice_service.get_voice(voice_id, tenant_id=tenant_id)
            return JSONResponse(status_code=200, content=voice.model_dump(mode="json"))
        except RawTTSError as exc:
            return _error_response(exc)

    @api.patch("/voices/{voice_id}", dependencies=protected_deps)
    async def update_voice(
        voice_id: str,
        body: UpdateVoiceRequest,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            voice = await voice_service.update_voice(
                voice_id,
                tenant_id,
                ref_transcript=body.ref_transcript,
                display_name=body.display_name,
                default_speed=body.default_speed,
            )
            return JSONResponse(status_code=200, content=voice.model_dump(mode="json"))
        except RawTTSError as exc:
            return _error_response(exc)

    @api.patch("/voices/{voice_id}/dictionary", dependencies=protected_deps)
    async def update_dictionary(
        voice_id: str,
        body: UpdateDictRequest,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            voice = await voice_service.update_pronunciation_dict(
                voice_id,
                tenant_id,
                body.pronunciation_dict,
                replace=body.replace,
            )
            return JSONResponse(status_code=200, content=voice.model_dump(mode="json"))
        except RawTTSError as exc:
            return _error_response(exc)

    @api.post("/voices/{voice_id}/upload", dependencies=protected_deps)
    async def upload_voice_sample(
        voice_id: str,
        reference_audio: Annotated[UploadFile, File(...)],
        ref_transcript: Annotated[str, Form()] = "",
        consent_audio: Annotated[UploadFile | None, File()] = None,
    ) -> JSONResponse:
        try:
            ref_bytes = await reference_audio.read()
            consent_bytes = await consent_audio.read() if consent_audio is not None else None
            result = await ingest_service.ingest_direct_sample(
                voice_id,
                reference_wav=ref_bytes,
                ref_transcript=ref_transcript,
                consent_wav=consent_bytes,
            )
            return JSONResponse(
                status_code=200,
                content={
                    "outcome": result.outcome.value,
                    "voice": result.voice.model_dump(mode="json"),
                    "metrics": result.metrics.model_dump(mode="json"),
                    "preview_url": result.preview_url,
                    "transcript_auto_generated": result.transcript_auto_generated,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.get("/voices/{voice_id}/samples", dependencies=protected_deps)
    async def list_voice_samples(
        voice_id: str,
        review_status: SampleReviewStatus | None = None,
        source_import_id: str | None = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            all_samples = await voice_service.list_samples(voice_id, tenant_id)
            samples = all_samples
            if review_status is not None:
                samples = [s for s in samples if s.review_status == review_status]
            if source_import_id is not None:
                samples = [s for s in samples if s.source_import_id == source_import_id]
            completed_prompts = len(
                {s.prompt_id for s in all_samples if get_prompt_by_id(s.prompt_id) is not None}
            )
            total_duration = round(sum(s.duration_sec for s in samples), 3)
            return JSONResponse(
                status_code=200,
                content={
                    "voice_id": voice_id,
                    "prompt_set_version": PROMPT_SET_VERSION,
                    "total_prompts": len(PROMPT_SET_V1),
                    "completed_prompts": completed_prompts,
                    "total_duration_sec": total_duration,
                    "samples": [
                        _sample_payload(s, ingest_service.sign_blob_url(s.audio_key))
                        for s in samples
                    ],
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.post("/voices/{voice_id}/samples", dependencies=protected_deps)
    async def upload_prompt_sample(
        voice_id: str,
        reference_audio: Annotated[UploadFile, File(...)],
        prompt_id: Annotated[str, Form(...)],
        transcript: Annotated[str, Form(...)],
        style_tag: Annotated[str | None, Form()] = None,
        title: Annotated[str | None, Form()] = None,
        set_primary: Annotated[bool, Form()] = False,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            ref_bytes = await reference_audio.read()
            result = await ingest_service.ingest_prompt_sample(
                voice_id,
                tenant_id,
                reference_wav=ref_bytes,
                prompt_id=prompt_id,
                transcript=transcript,
                style_tag=style_tag,
                title=title,
                set_primary=set_primary,
            )
            return JSONResponse(
                status_code=200,
                content={
                    "sample": _sample_payload(result.sample, result.audio_url),
                    "voice": result.voice.model_dump(mode="json"),
                    "completed_prompts": result.completed_prompts,
                    "total_prompts": result.total_prompts,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.post("/voices/{voice_id}/samples/{sample_id}/primary", dependencies=protected_deps)
    async def promote_primary_sample(
        voice_id: str,
        sample_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            sample, voice = await voice_service.set_primary_sample(
                voice_id, tenant_id, sample_id
            )
            return JSONResponse(
                status_code=200,
                content={
                    "sample": _sample_payload(
                        sample, ingest_service.sign_blob_url(sample.audio_key)
                    ),
                    "voice": voice.model_dump(mode="json"),
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.delete("/voices/{voice_id}/samples/{sample_id}", dependencies=protected_deps)
    async def delete_voice_sample(
        voice_id: str,
        sample_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            remaining_count = await voice_service.delete_sample(
                voice_id, tenant_id, sample_id
            )
            return JSONResponse(
                status_code=200,
                content={
                    "deleted": True,
                    "sample_id": sample_id,
                    "remaining_count": remaining_count,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.get("/voices/{voice_id}/corpus-manifest", dependencies=protected_deps)
    async def get_corpus_manifest(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            voice = await voice_service.get_voice(voice_id, tenant_id=tenant_id)
            samples = await voice_service.list_samples(voice_id, tenant_id)
            completed_prompts = len(
                {s.prompt_id for s in samples if get_prompt_by_id(s.prompt_id) is not None}
            )
            total_duration = round(sum(s.duration_sec for s in samples), 3)
            return JSONResponse(
                status_code=200,
                content={
                    "schema_version": "rawtts-corpus-v1",
                    "voice_id": voice.voice_id,
                    "display_name": voice.display_name,
                    "prompt_set_version": PROMPT_SET_VERSION,
                    "completed_prompts": completed_prompts,
                    "total_prompts": len(PROMPT_SET_V1),
                    "total_duration_sec": total_duration,
                    "items": [
                        _sample_payload(s, ingest_service.sign_blob_url(s.audio_key))
                        for s in samples
                    ],
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.post("/voices/{voice_id}/invites", status_code=201, dependencies=protected_deps)
    async def create_invite(
        voice_id: str,
        body: CreateInviteRequest | None = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        req = body or CreateInviteRequest()
        try:
            invite, raw_token = await voice_service.create_invite(
                voice_id,
                tenant_id,
                ttl_hours=req.ttl_hours,
                prompt_script=req.prompt_script,
            )
            return JSONResponse(
                status_code=201,
                content={
                    "invite_id": invite.invite_id,
                    "voice_id": invite.voice_id,
                    "invite_token": raw_token,
                    "consent_phrase": invite.consent_phrase,
                    "consent_code": invite.consent_code,
                    "prompt_script": invite.prompt_script,
                    "expires_at": invite.expires_at.isoformat(),
                    "status": invite.status.value,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.post("/voices/{voice_id}/publish", dependencies=protected_deps)
    async def publish_voice(
        voice_id: str,
        body: PublishVoiceRequest | None = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        req = body or PublishVoiceRequest()
        try:
            result = await publisher.publish_voice(
                voice_id,
                tenant_id,
                ref_transcript=req.ref_transcript,
                default_speed=req.default_speed,
            )
            return JSONResponse(
                status_code=200,
                content={
                    "voice": result.voice.model_dump(mode="json"),
                    "release_version": result.release_version,
                    "ref_audio_url": result.ref_audio_url,
                    "manifest_key": result.manifest_key,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.post("/voices/{voice_id}/archive", dependencies=protected_deps)
    async def archive_voice(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            voice = await voice_service.archive_voice(voice_id, tenant_id)
            return JSONResponse(status_code=200, content=voice.model_dump(mode="json"))
        except RawTTSError as exc:
            return _error_response(exc)

    @api.delete("/voices/{voice_id}", dependencies=protected_deps)
    async def delete_voice(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        try:
            deleted = await voice_service.delete_voice(voice_id, tenant_id)
            return JSONResponse(
                status_code=200,
                content={"deleted": True, "voice_id": deleted.voice_id},
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.get("/invites/{token}")
    async def get_invite(token: str) -> JSONResponse:
        try:
            invite, voice = await voice_service.validate_invite(token)
            return JSONResponse(
                status_code=200,
                content={
                    "invite_id": invite.invite_id,
                    "voice_id": voice.voice_id,
                    "display_name": voice.display_name,
                    "consent_phrase": invite.consent_phrase,
                    "consent_code": invite.consent_code,
                    "prompt_script": invite.prompt_script,
                    "expires_at": invite.expires_at.isoformat(),
                    "status": invite.status.value,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    @api.post("/invites/{token}/upload")
    async def upload_invite_audio(
        token: str,
        reference_audio: Annotated[UploadFile, File(...)],
        consent_audio: Annotated[UploadFile | None, File()] = None,
        ref_transcript: Annotated[str, Form()] = "",
        consent_code: Annotated[str | None, Form()] = None,
    ) -> JSONResponse:
        try:
            ref_bytes = await reference_audio.read()
            consent_bytes = await consent_audio.read() if consent_audio is not None else None
            result = await ingest_service.ingest_clip(
                token,
                reference_wav=ref_bytes,
                consent_wav=consent_bytes,
                ref_transcript=ref_transcript,
                consent_code=consent_code,
            )
            return JSONResponse(
                status_code=200,
                content={
                    "outcome": result.outcome.value,
                    "voice": result.voice.model_dump(mode="json"),
                    "metrics": result.metrics.model_dump(mode="json"),
                    "preview_url": result.preview_url,
                    "transcript_auto_generated": result.transcript_auto_generated,
                },
            )
        except RawTTSError as exc:
            return _error_response(exc)

    return api
