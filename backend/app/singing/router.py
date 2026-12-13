"""FastAPI REST router for Phase 3A singing covers and Phase 3B song generations (A4 facade)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Header, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.singing.cover_service import SingingCoverFacade
from app.singing.song_service import SongGenerationFacade


class SongGenerationBody(BaseModel):
    """JSON body for POST /api/voices/{voice_id}/song-generations (validated by LyricsPromptValidator)."""

    lyrics: str = ""
    style_prompt: str = ""
    language: str = "zh-TW"
    duration_sec: int = 90
    mode: str = "voice_cloned"
    composer_tier: str = "2b-turbo"
    sample_id: str | None = None
    checkpoint_id: str | None = None
    pitch_shift_mode: str = "auto"
    semi_tone_shift: int = 0
    vocal_gain_db: float = 0.0
    instrumental_gain_db: float = 0.0
    seed: int | None = None
    provider: str | None = None


def _parse_provider(provider: str | None) -> ProviderName | None:
    if not provider or not provider.strip():
        return None
    try:
        return ProviderName(provider.strip())
    except ValueError as exc:
        raise RawTTSError(
            ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
            f"Unsupported singing provider '{provider}'",
            outcome=OutcomeClass.NOT_RUN,
        ) from exc


def create_singing_router(
    *,
    cover_facade: SingingCoverFacade,
    song_facade: SongGenerationFacade | None = None,
    default_tenant: str = "default",
    dependencies: Sequence[Any] = (),
) -> APIRouter:
    """Create Bearer-protected singing-covers, song-generations, and singing-jobs routes."""
    router = APIRouter(prefix="/api", tags=["singing"])
    deps = list(dependencies)

    def _resolve_tenant(x_tenant_id: str | None) -> str:
        return (x_tenant_id or default_tenant).strip() or default_tenant

    @router.post(
        "/voices/{voice_id}/singing-covers",
        status_code=202,
        dependencies=deps,
    )
    async def create_singing_cover(
        voice_id: str,
        file: Annotated[UploadFile, File(...)],
        sample_id: Annotated[str | None, Form()] = None,
        checkpoint_id: Annotated[str | None, Form()] = None,
        pitch_shift_mode: Annotated[str, Form()] = "auto",
        semi_tone_shift: Annotated[int, Form()] = 0,
        vocal_gain_db: Annotated[float, Form()] = 0.0,
        instrumental_gain_db: Annotated[float, Form()] = 0.0,
        provider: Annotated[str | None, Form()] = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        parsed_provider = _parse_provider(provider)
        raw_bytes = await file.read()
        singing_job, _synth_job = await cover_facade.submit_cover(
            tenant_id=tenant_id,
            voice_id=voice_id,
            filename=file.filename or "song.wav",
            content_type=file.content_type,
            raw_bytes=raw_bytes,
            sample_id=sample_id,
            checkpoint_id=checkpoint_id,
            pitch_shift_mode=pitch_shift_mode,
            semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db,
            instrumental_gain_db=instrumental_gain_db,
            provider=parsed_provider,
        )
        return JSONResponse(
            status_code=202,
            content={
                "singing_job_id": singing_job.singing_job_id,
                "job_id": singing_job.job_id,
                "voice_id": singing_job.voice_id,
                "mode": singing_job.mode,
                "stage": singing_job.stage,
                "status": singing_job.status.value,
                "progress_seq": singing_job.progress_seq,
            },
        )

    @router.get(
        "/voices/{voice_id}/singing-covers",
        dependencies=deps,
    )
    async def list_singing_covers(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        jobs = await cover_facade.list_covers(tenant_id, voice_id)
        outcome = OutcomeClass.OK.value if jobs else OutcomeClass.EMPTY.value
        return JSONResponse(
            status_code=200,
            content={
                "voice_id": voice_id,
                "outcome": outcome,
                "jobs": jobs,
            },
        )

    if song_facade is not None:

        @router.post(
            "/voices/{voice_id}/song-generations",
            status_code=202,
            dependencies=deps,
        )
        async def create_song_generation(
            voice_id: str,
            body: SongGenerationBody,
            x_tenant_id: Annotated[str | None, Header()] = None,
        ) -> JSONResponse:
            tenant_id = _resolve_tenant(x_tenant_id)
            parsed_provider = _parse_provider(body.provider)
            singing_job, _synth_job = await song_facade.submit_song(
                tenant_id=tenant_id,
                voice_id=voice_id,
                lyrics=body.lyrics,
                style_prompt=body.style_prompt,
                language=body.language,
                duration_sec=body.duration_sec,
                mode=body.mode,
                composer_tier=body.composer_tier,
                seed=body.seed,
                sample_id=body.sample_id,
                checkpoint_id=body.checkpoint_id,
                pitch_shift_mode=body.pitch_shift_mode,
                semi_tone_shift=body.semi_tone_shift,
                vocal_gain_db=body.vocal_gain_db,
                instrumental_gain_db=body.instrumental_gain_db,
                provider=parsed_provider,
            )
            return JSONResponse(
                status_code=202,
                content={
                    "singing_job_id": singing_job.singing_job_id,
                    "job_id": singing_job.job_id,
                    "voice_id": singing_job.voice_id,
                    "mode": singing_job.mode,
                    "stage": singing_job.stage,
                    "status": singing_job.status.value,
                    "progress_seq": singing_job.progress_seq,
                },
            )

        @router.get(
            "/voices/{voice_id}/song-generations",
            dependencies=deps,
        )
        async def list_song_generations(
            voice_id: str,
            x_tenant_id: Annotated[str | None, Header()] = None,
        ) -> JSONResponse:
            tenant_id = _resolve_tenant(x_tenant_id)
            jobs = await song_facade.list_songs(tenant_id, voice_id)
            outcome = OutcomeClass.OK.value if jobs else OutcomeClass.EMPTY.value
            return JSONResponse(
                status_code=200,
                content={
                    "voice_id": voice_id,
                    "outcome": outcome,
                    "jobs": jobs,
                },
            )

    @router.get(
        "/singing-jobs/{singing_job_id}",
        dependencies=deps,
    )
    async def get_singing_job(
        singing_job_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        envelope = await cover_facade.get_signed_envelope(tenant_id, singing_job_id)
        return JSONResponse(status_code=200, content=envelope)

    return router
