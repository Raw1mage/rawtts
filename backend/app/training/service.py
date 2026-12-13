"""TrainingFacade enforcing consent gate, active-job lock, and voice lifecycle (A3)."""

from __future__ import annotations

import asyncio
import os
import secrets
from pathlib import Path
from typing import Any

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import (
    JobKind,
    JobStatus,
    ProviderName,
    SynthesisJob,
    VoiceStatus,
    utc_now,
)
from app.storage.blob_store import BlobStore
from app.storage.repository import JobRepository, VoiceRepository
from app.storage.training_repo import TrainingRepository
from app.training.monitor import TrainingJobMonitor, TrainingJobTelemetry
from app.training.providers.router import (
    SUPPORTED_TRAINING_ENGINES,
    TrainingHyperparams,
    TrainingRequest,
    TrainingRouter,
)


def resolve_training_scratch_root() -> Path:
    """Resolve training scratch dir strictly under $XDG_CACHE_HOME/scratch/rawtts-training."""
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    root = (base / "scratch" / "rawtts-training").resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


class TrainingFacade:
    """Orchestrates LoRA training preflight gates, dispatch, monitoring, and cancellation (A3)."""

    def __init__(
        self,
        *,
        voice_repo: VoiceRepository,
        job_repo: JobRepository,
        training_repo: TrainingRepository,
        blob_store: BlobStore,
        training_router: TrainingRouter,
        monitor: TrainingJobMonitor,
    ) -> None:
        self._voices = voice_repo
        self._jobs = job_repo
        self._training = training_repo
        self._blobs = blob_store
        self._router = training_router
        self._monitor = monitor
        self._active_voice_jobs: dict[tuple[str, str], str] = {}
        self._prior_voice_status: dict[str, VoiceStatus] = {}
        self._tasks: dict[str, asyncio.Task[SynthesisJob]] = {}
        self._submit_lock = asyncio.Lock()

    async def _restore_voice_after_job(
        self, tenant_id: str, voice_id: str, job_id: str
    ) -> None:
        """Restore VoiceProfile.status after training settles without breaking Zero-Shot."""
        prior = self._prior_voice_status.pop(job_id, None)
        if self._active_voice_jobs.get((tenant_id, voice_id)) == job_id:
            self._active_voice_jobs.pop((tenant_id, voice_id), None)
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            return
        if voice.status == VoiceStatus.TRAINING and prior is not None:
            voice.status = prior
            voice.updated_at = utc_now()
            await self._voices.update_voice(voice)

    async def submit_training(
        self,
        voice_id: str,
        tenant_id: str,
        *,
        snapshot_id: str,
        engine: str = "voxcpm2",
        provider: ProviderName | None = None,
        allow_evict_pinned: bool = False,
        hyperparams: TrainingHyperparams | None = None,
        auto_activate: bool = True,
    ) -> tuple[SynthesisJob, TrainingJobTelemetry]:
        """Validate consent, active-job lock, and snapshot; dispatch and launch background monitor."""
        async with self._submit_lock:
            voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
            if voice is None:
                raise RawTTSError(
                    ErrorCode.VOICE_NOT_FOUND,
                    f"Voice not found: {voice_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )

            if voice.consent_verified_at is None:
                raise RawTTSError(
                    ErrorCode.CONSENT_MISSING,
                    f"Voice {voice_id} lacks verified spoken consent; training blocked",
                    http_status=409,
                    outcome=OutcomeClass.NOT_RUN,
                )

            lock_key = (tenant_id, voice_id)
            if lock_key in self._active_voice_jobs:
                raise RawTTSError(
                    ErrorCode.TRAINING_JOB_ALREADY_ACTIVE,
                    f"Active training job {self._active_voice_jobs[lock_key]} already exists for {voice_id}",
                    http_status=409,
                    outcome=OutcomeClass.NOT_RUN,
                )
            existing_jobs = await self._jobs.list_jobs(
                tenant_id=tenant_id, voice_id=voice_id, limit=50
            )
            for existing in existing_jobs:
                if existing.kind == JobKind.LORA_TRAIN and existing.status in (
                    JobStatus.QUEUED,
                    JobStatus.RUNNING,
                ):
                    raise RawTTSError(
                        ErrorCode.TRAINING_JOB_ALREADY_ACTIVE,
                        f"Active training job {existing.job_id} already exists for {voice_id}",
                        http_status=409,
                        outcome=OutcomeClass.NOT_RUN,
                    )

            clean_engine = engine.strip().lower()
            if clean_engine not in SUPPORTED_TRAINING_ENGINES:
                raise RawTTSError(
                    ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                    f"Unsupported training engine '{engine}' "
                    f"(supported: {', '.join(sorted(SUPPORTED_TRAINING_ENGINES))})",
                    outcome=OutcomeClass.NOT_RUN,
                )

            snapshot = await self._training.get_snapshot(tenant_id, voice_id, snapshot_id)
            if snapshot is None:
                raise RawTTSError(
                    ErrorCode.SNAPSHOT_NOT_FOUND,
                    f"Corpus snapshot not found: {snapshot_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )

            selected_provider = provider or self._router.default_provider
            # Resolve provider up front so unsupported providers fail before DB mutation.
            self._router.get_provider(selected_provider)

            eff_hp = hyperparams or TrainingHyperparams()
            job_id = f"job_{secrets.token_hex(8)}"
            checkpoint_id = f"ckpt_{secrets.token_hex(8)}"
            dataset_ttl = max(3600, eff_hp.max_duration_secs + 600)
            dataset_url = self._blobs.sign_url(
                snapshot.exporters.voxcpm_train_jsonl, ttl_seconds=dataset_ttl
            )

            req = TrainingRequest(
                job_id=job_id,
                tenant_id=tenant_id,
                voice_id=voice_id,
                snapshot_id=snapshot_id,
                checkpoint_id=checkpoint_id,
                engine=clean_engine,
                dataset_url=dataset_url,
                dataset_manifest=snapshot.manifest_blob_key,
                allow_evict_pinned=allow_evict_pinned,
                hyperparams=eff_hp,
            )

            submission = await self._router.submit_job(req, provider=selected_provider)

            now = utc_now()
            job = SynthesisJob(
                job_id=job_id,
                tenant_id=tenant_id,
                voice_id=voice_id,
                kind=JobKind.LORA_TRAIN,
                provider=selected_provider,
                status=JobStatus.QUEUED,
                progress_seq=0,
                completed_items=0,
                total_items=eff_hp.max_steps,
                created_at=now,
                updated_at=now,
            )
            await self._jobs.create_job(job)

            prior_status = voice.status
            self._prior_voice_status[job_id] = prior_status
            self._active_voice_jobs[lock_key] = job_id

            voice.status = VoiceStatus.TRAINING
            voice.phase2_training_job_id = job_id
            voice.updated_at = utc_now()
            await self._voices.update_voice(voice)

            telemetry = TrainingJobTelemetry(
                job_id=job_id,
                tenant_id=tenant_id,
                voice_id=voice_id,
                snapshot_id=snapshot_id,
                engine=clean_engine,
                provider=selected_provider,
                remote_job_id=submission.remote_job_id,
                checkpoint_id=submission.checkpoint_id,
                stage=submission.stage,
                total_steps=eff_hp.max_steps,
                auto_activate=auto_activate,
            )
            self._monitor.register(telemetry)
            await self._monitor.emit_progress(job, telemetry)

            async def _on_settled(settled_job_id: str, _status: JobStatus) -> None:
                await self._restore_voice_after_job(tenant_id, voice_id, settled_job_id)

            task = asyncio.create_task(
                self._monitor.monitor_until_settled(job, telemetry, on_settled=_on_settled),
                name=f"rawtts-train-{job_id}",
            )
            self._tasks[job_id] = task
            task.add_done_callback(lambda _t, jid=job_id: self._tasks.pop(jid, None))
            return job, telemetry

    async def wait_for_job(self, job_id: str, *, timeout: float = 15.0) -> SynthesisJob | None:
        """Await an active background training monitor task (used in deterministic tests)."""
        task = self._tasks.get(job_id)
        if task is not None:
            return await asyncio.wait_for(task, timeout=timeout)
        return None

    async def list_training_jobs(
        self, voice_id: str, tenant_id: str
    ) -> tuple[list[dict[str, Any]], OutcomeClass]:
        """List LORA_TRAIN jobs for a voice merged with live telemetry."""
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice not found: {voice_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        all_jobs = await self._jobs.list_jobs(tenant_id=tenant_id, voice_id=voice_id, limit=50)
        train_jobs = [j for j in all_jobs if j.kind == JobKind.LORA_TRAIN]
        if not train_jobs:
            return [], OutcomeClass.EMPTY

        serialized: list[dict[str, Any]] = []
        for job in train_jobs:
            row = job.model_dump(mode="json")
            tele = self._monitor.get_telemetry(job.job_id)
            if tele is not None:
                row.update(tele.to_metadata_dict())
            serialized.append(row)
        return serialized, OutcomeClass.OK

    async def cancel_training_job(
        self, voice_id: str, tenant_id: str, job_id: str
    ) -> SynthesisJob:
        """Cancel an active training job via provider DELETE and restore voice status."""
        job = await self._jobs.get_job(job_id, tenant_id=tenant_id)
        if job is None or job.voice_id != voice_id or job.kind != JobKind.LORA_TRAIN:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Training job not found: {job_id}",
                outcome=OutcomeClass.NOT_RUN,
            )

        task = self._tasks.pop(job_id, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        tele = self._monitor.get_telemetry(job_id)
        restore_ok = True
        if tele is not None:
            poll = await self._router.cancel_job(
                tele.remote_job_id, provider=tele.provider
            )
            tele.inference_restored = poll.inference_restored
            tele.pinned_restored = poll.pinned_restored
            tele.stage = "cancelled"
            restore_ok = poll.inference_restored and poll.pinned_restored

        job.status = JobStatus.FAILED
        job.error_code = (
            "TRAINING_CANCELLED"
            if restore_ok
            else ErrorCode.TRAINING_INFERENCE_RESTORE_FAILED.value
        )
        job.error_message = (
            "Training job cancelled by operator"
            if restore_ok
            else "Training cancelled but llmserver Snapshot+Restore did not confirm recovery"
        )
        job.progress_seq += 1
        job.updated_at = utc_now()
        await self._jobs.update_job(job)
        await self._monitor.emit_progress(job, tele)
        await self._restore_voice_after_job(tenant_id, voice_id, job_id)
        return job
