"""FastAPI REST router for LoRA training jobs and checkpoint lifecycle (A31)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.models import ProviderName
from app.training.checkpoints import CheckpointRegistryService
from app.training.providers.router import TrainingHyperparams
from app.training.service import TrainingFacade


class TrainingHyperparamsBody(BaseModel):
    """Accepted LoRA hyperparameters supporting both lora_rank and lora_r aliases."""

    lora_rank: int | None = Field(default=None, ge=4, le=128)
    lora_r: int | None = Field(default=None, ge=4, le=128)
    lora_alpha: int = Field(default=32, ge=4, le=256)
    max_steps: int = Field(default=200, ge=1, le=50000)
    learning_rate: float = Field(default=1e-4, gt=0.0, le=1e-1)
    batch_size: int = Field(default=1, ge=1, le=32)
    grad_accum_steps: int = Field(default=8, ge=1, le=64)
    max_duration_secs: int = Field(default=3600, ge=60, le=86400)
    su_budget: float | None = Field(default=None, gt=0.0)

    def to_domain(self) -> TrainingHyperparams:
        resolved_rank = self.lora_rank if self.lora_rank is not None else (self.lora_r or 32)
        return TrainingHyperparams(
            lora_rank=resolved_rank,
            lora_alpha=self.lora_alpha,
            max_steps=self.max_steps,
            learning_rate=self.learning_rate,
            batch_size=self.batch_size,
            grad_accum_steps=self.grad_accum_steps,
            max_duration_secs=self.max_duration_secs,
            su_budget=self.su_budget,
        )


class SubmitTrainingJobBody(BaseModel):
    """POST /api/voices/{voice_id}/training-jobs request contract."""

    snapshot_id: str = Field(min_length=1, max_length=64)
    engine: str = Field(default="voxcpm2", min_length=1, max_length=32)
    provider: ProviderName | None = None
    allow_evict_pinned: bool = False
    auto_activate: bool = True
    hyperparams: TrainingHyperparamsBody = Field(default_factory=TrainingHyperparamsBody)


def create_training_router(
    *,
    training_facade: TrainingFacade,
    checkpoint_service: CheckpointRegistryService,
    default_tenant: str = "default",
    dependencies: list[Any] | None = None,
) -> APIRouter:
    """Build Phase 2B LoRA training and checkpoint REST router."""
    router = APIRouter(prefix="/api/voices", tags=["training"])
    deps = list(dependencies or [])

    def _resolve_tenant(header_val: str | None) -> str:
        return (header_val or default_tenant).strip() or default_tenant

    @router.post("/{voice_id}/training-jobs", dependencies=deps)
    async def submit_training_job(
        voice_id: str,
        body: SubmitTrainingJobBody,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        job, telemetry = await training_facade.submit_training(
            voice_id,
            tenant_id,
            snapshot_id=body.snapshot_id,
            engine=body.engine,
            provider=body.provider,
            allow_evict_pinned=body.allow_evict_pinned,
            hyperparams=body.hyperparams.to_domain(),
            auto_activate=body.auto_activate,
        )
        return JSONResponse(
            status_code=202,
            content={
                "job_id": job.job_id,
                "voice_id": job.voice_id,
                "provider": job.provider.value,
                "engine": telemetry.engine,
                "snapshot_id": telemetry.snapshot_id,
                "checkpoint_id": telemetry.checkpoint_id,
                "status": job.status.value,
                "progress_seq": job.progress_seq,
            },
        )

    @router.get("/{voice_id}/training-jobs", dependencies=deps)
    async def list_training_jobs(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        jobs, outcome = await training_facade.list_training_jobs(voice_id, tenant_id)
        return JSONResponse(
            status_code=200,
            content={
                "voice_id": voice_id,
                "outcome": outcome.value,
                "jobs": jobs,
            },
        )

    @router.post("/{voice_id}/training-jobs/{job_id}/cancel", dependencies=deps)
    async def cancel_training_job(
        voice_id: str,
        job_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        job = await training_facade.cancel_training_job(voice_id, tenant_id, job_id)
        return JSONResponse(
            status_code=200,
            content={
                "job_id": job.job_id,
                "status": job.status.value,
                "error_code": job.error_code,
            },
        )

    @router.get("/{voice_id}/checkpoints", dependencies=deps)
    async def list_checkpoints(
        voice_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        checkpoints, active_id, outcome = await checkpoint_service.list_checkpoints(
            tenant_id, voice_id
        )
        return JSONResponse(
            status_code=200,
            content={
                "voice_id": voice_id,
                "outcome": outcome.value,
                "active_checkpoint_id": active_id,
                "checkpoints": [c.model_dump(mode="json") for c in checkpoints],
            },
        )

    @router.post("/{voice_id}/checkpoints/{checkpoint_id}/activate", dependencies=deps)
    async def activate_checkpoint(
        voice_id: str,
        checkpoint_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        checkpoint, voice = await checkpoint_service.activate_checkpoint(
            tenant_id, voice_id, checkpoint_id
        )
        return JSONResponse(
            status_code=200,
            content={
                "checkpoint": checkpoint.model_dump(mode="json"),
                "voice": voice.model_dump(mode="json"),
            },
        )

    @router.delete("/{voice_id}/checkpoints/{checkpoint_id}", dependencies=deps)
    async def delete_checkpoint(
        voice_id: str,
        checkpoint_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = _resolve_tenant(x_tenant_id)
        await checkpoint_service.delete_checkpoint(tenant_id, voice_id, checkpoint_id)
        return JSONResponse(
            status_code=200,
            content={
                "deleted": True,
                "checkpoint_id": checkpoint_id,
            },
        )

    return router
