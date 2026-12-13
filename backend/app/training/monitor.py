"""TrainingJobMonitor for monotonic SSE progress, timeout reconciliation, and settlement (A33)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.api.rest import EventBus
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import JobStatus, ProviderName, SynthesisJob, utc_now
from app.storage.repository import JobRepository
from app.training.checkpoints import CheckpointRegistryService
from app.training.providers.router import TrainingPollStatus, TrainingRouter

SettleCallback = Callable[[str, JobStatus], Awaitable[None]]


@dataclass
class TrainingJobTelemetry:
    """In-memory live training telemetry merged into GET /training-jobs and SSE events."""

    job_id: str
    tenant_id: str
    voice_id: str
    snapshot_id: str
    engine: str
    provider: ProviderName
    remote_job_id: str
    checkpoint_id: str
    stage: str = "queued"
    step: int = 0
    total_steps: int = 0
    epoch: float | None = None
    loss: float | None = None
    val_loss: float | None = None
    vram_peak_mb: int | None = None
    inference_restored: bool | None = None
    pinned_restored: bool | None = None
    auto_activate: bool = True
    last_heartbeat_monotonic: float = 0.0

    def to_metadata_dict(self) -> dict[str, Any]:
        """Serialize extra training metadata for REST/SSE consumers."""
        return {
            "snapshot_id": self.snapshot_id,
            "engine": self.engine,
            "checkpoint_id": self.checkpoint_id,
            "remote_job_id": self.remote_job_id,
            "stage": self.stage,
            "step": self.step,
            "total_steps": self.total_steps,
            "epoch": self.epoch,
            "loss": self.loss,
            "val_loss": self.val_loss,
            "vram_peak_mb": self.vram_peak_mb,
            "inference_restored": self.inference_restored,
            "pinned_restored": self.pinned_restored,
        }


def _classify_terminal_error(poll: TrainingPollStatus) -> tuple[JobStatus, str, str]:
    """Map satellite terminal failure/cancel/timeout status to RawTTS error taxonomy."""
    if not poll.inference_restored or not poll.pinned_restored:
        return (
            JobStatus.FAILED,
            ErrorCode.TRAINING_INFERENCE_RESTORE_FAILED.value,
            (
                f"Training settled ({poll.status}) but llmserver Snapshot+Restore did not "
                f"confirm recovery (inference_restored={poll.inference_restored}, "
                f"pinned_restored={poll.pinned_restored})"
            ),
        )
    combined = f"{poll.error_code or ''} {poll.error_message or ''}".upper()
    if "OOM" in combined or "OUT_OF_MEMORY" in combined or "OUT OF MEMORY" in combined:
        return (
            JobStatus.FAILED,
            ErrorCode.TRAINING_CUDA_OOM.value,
            poll.error_message or "Satellite training aborted with CUDA out-of-memory",
        )
    if poll.status == "timed_out":
        return (
            JobStatus.INDETERMINATE,
            ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE.value,
            poll.error_message or "Satellite training watchdog timed out",
        )
    if poll.status == "cancelled":
        return (
            JobStatus.FAILED,
            "TRAINING_CANCELLED",
            poll.error_message or "Training job cancelled by operator",
        )
    return (
        JobStatus.FAILED,
        poll.error_code or "TRAINING_FAILED",
        poll.error_message or f"Satellite training failed (status={poll.status})",
    )


class TrainingJobMonitor:
    """Polls active training jobs, enforces monotonic progress_seq, and handles heartbeat timeouts."""

    def __init__(
        self,
        job_repo: JobRepository,
        training_router: TrainingRouter,
        checkpoint_service: CheckpointRegistryService,
        *,
        event_bus: EventBus | None = None,
        poll_interval_sec: float = 2.0,
        heartbeat_timeout_sec: float = 120.0,
    ) -> None:
        self._jobs = job_repo
        self._router = training_router
        self._checkpoints = checkpoint_service
        self._event_bus = event_bus
        self._poll_interval_sec = max(0.01, poll_interval_sec)
        self._heartbeat_timeout_sec = max(0.05, heartbeat_timeout_sec)
        self._telemetry: dict[str, TrainingJobTelemetry] = {}

    def register(self, telemetry: TrainingJobTelemetry) -> None:
        """Record live telemetry metadata for an accepted training job."""
        telemetry.last_heartbeat_monotonic = time.monotonic()
        self._telemetry[telemetry.job_id] = telemetry

    def get_telemetry(self, job_id: str) -> TrainingJobTelemetry | None:
        return self._telemetry.get(job_id)

    async def emit_progress(
        self, job: SynthesisJob, telemetry: TrainingJobTelemetry | None = None
    ) -> None:
        """Publish a structured SSE job_progress event with monotonic progress_seq."""
        if self._event_bus is None:
            return
        payload: dict[str, Any] = {
            "job_id": job.job_id,
            "voice_id": job.voice_id,
            "kind": job.kind.value,
            "provider": job.provider.value,
            "status": job.status.value,
            "progress_seq": job.progress_seq,
            "completed_items": job.completed_items,
            "total_items": job.total_items,
            "error_code": job.error_code,
            "error_message": job.error_message,
            "updated_at": job.updated_at.isoformat(),
        }
        if telemetry is not None:
            payload.update(telemetry.to_metadata_dict())
        await self._event_bus.publish("job_progress", payload)

    async def settle_indeterminate(
        self,
        job: SynthesisJob,
        telemetry: TrainingJobTelemetry,
        reason: str,
        *,
        on_settled: SettleCallback | None = None,
    ) -> SynthesisJob:
        """Freeze progress_seq and mark job indeterminate on lost heartbeat/timeout (no retry)."""
        job.status = JobStatus.INDETERMINATE
        job.error_code = ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE.value
        job.error_message = reason
        job.updated_at = utc_now()
        telemetry.stage = "indeterminate"
        await self._jobs.update_job(job)
        await self.emit_progress(job, telemetry)
        if on_settled is not None:
            await on_settled(job.job_id, job.status)
        return job

    async def reconcile(
        self,
        job: SynthesisJob,
        telemetry: TrainingJobTelemetry,
        *,
        on_settled: SettleCallback | None = None,
    ) -> bool:
        """Execute one poll/reconcile tick. Returns True once the job reaches a terminal state."""
        elapsed_since_hb = time.monotonic() - telemetry.last_heartbeat_monotonic
        if elapsed_since_hb > self._heartbeat_timeout_sec:
            await self.settle_indeterminate(
                job,
                telemetry,
                f"Training satellite lost heartbeat for {elapsed_since_hb:.1f}s "
                f"(limit {self._heartbeat_timeout_sec:.1f}s); reconcile remotely before retry",
                on_settled=on_settled,
            )
            return True

        try:
            poll = await self._router.poll_status(
                telemetry.remote_job_id, provider=telemetry.provider
            )
        except RawTTSError as exc:
            if exc.outcome == OutcomeClass.INDETERMINATE:
                await self.settle_indeterminate(
                    job, telemetry, exc.message, on_settled=on_settled
                )
                return True
            job.status = JobStatus.FAILED
            job.error_code = exc.code.value
            job.error_message = exc.message
            job.progress_seq += 1
            job.updated_at = utc_now()
            telemetry.stage = "failed"
            await self._jobs.update_job(job)
            await self.emit_progress(job, telemetry)
            if on_settled is not None:
                await on_settled(job.job_id, job.status)
            return True

        telemetry.last_heartbeat_monotonic = time.monotonic()
        telemetry.stage = poll.stage
        telemetry.step = poll.step
        telemetry.total_steps = poll.total_steps or telemetry.total_steps
        telemetry.epoch = poll.epoch
        telemetry.loss = poll.loss
        telemetry.val_loss = poll.val_loss
        telemetry.vram_peak_mb = poll.vram_peak_mb
        telemetry.inference_restored = poll.inference_restored
        telemetry.pinned_restored = poll.pinned_restored

        if poll.status in ("queued", "evicting", "running", "restoring"):
            job.status = JobStatus.QUEUED if poll.status == "queued" else JobStatus.RUNNING
            job.completed_items = poll.step
            job.total_items = poll.total_steps or job.total_items
            job.progress_seq += 1
            job.updated_at = utc_now()
            await self._jobs.update_job(job)
            await self.emit_progress(job, telemetry)
            return False

        if poll.status == "completed":
            if not poll.inference_restored or not poll.pinned_restored:
                st, code, msg = _classify_terminal_error(poll)
                job.status = st
                job.error_code = code
                job.error_message = msg
                job.progress_seq += 1
                job.updated_at = utc_now()
                telemetry.stage = "restore_failed"
                await self._jobs.update_job(job)
                await self.emit_progress(job, telemetry)
                if on_settled is not None:
                    await on_settled(job.job_id, job.status)
                return True

            try:
                artifact = await self._router.fetch_artifact(
                    telemetry.remote_job_id, poll, provider=telemetry.provider
                )
                ckpt = await self._checkpoints.register_checkpoint(
                    tenant_id=telemetry.tenant_id,
                    voice_id=telemetry.voice_id,
                    job_id=job.job_id,
                    snapshot_id=telemetry.snapshot_id,
                    artifact=artifact,
                    auto_activate=telemetry.auto_activate,
                )
                telemetry.checkpoint_id = ckpt.checkpoint_id
            except RawTTSError as exc:
                job.status = (
                    JobStatus.INDETERMINATE
                    if exc.outcome == OutcomeClass.INDETERMINATE
                    else JobStatus.FAILED
                )
                job.error_code = exc.code.value
                job.error_message = exc.message
                if job.status != JobStatus.INDETERMINATE:
                    job.progress_seq += 1
                job.updated_at = utc_now()
                telemetry.stage = "artifact_failed"
                await self._jobs.update_job(job)
                await self.emit_progress(job, telemetry)
                if on_settled is not None:
                    await on_settled(job.job_id, job.status)
                return True

            job.status = JobStatus.OK
            job.completed_items = poll.total_steps or poll.step or job.total_items
            job.total_items = poll.total_steps or job.total_items
            job.progress_seq += 1
            job.updated_at = utc_now()
            telemetry.stage = "completed"
            await self._jobs.update_job(job)
            await self.emit_progress(job, telemetry)
            if on_settled is not None:
                await on_settled(job.job_id, job.status)
            return True

        # failed | cancelled | timed_out
        term_status, err_code, err_msg = _classify_terminal_error(poll)
        job.status = term_status
        job.error_code = err_code
        job.error_message = err_msg
        if term_status != JobStatus.INDETERMINATE:
            job.progress_seq += 1
        job.updated_at = utc_now()
        telemetry.stage = poll.status
        await self._jobs.update_job(job)
        await self.emit_progress(job, telemetry)
        if on_settled is not None:
            await on_settled(job.job_id, job.status)
        return True

    async def monitor_until_settled(
        self,
        job: SynthesisJob,
        telemetry: TrainingJobTelemetry,
        *,
        on_settled: SettleCallback | None = None,
    ) -> SynthesisJob:
        """Continuously reconcile until the job settles (ok/failed/indeterminate)."""
        while True:
            settled = await self.reconcile(job, telemetry, on_settled=on_settled)
            if settled:
                return job
            await asyncio.sleep(self._poll_interval_sec)
