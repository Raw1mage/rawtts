"""TrainingProvider protocol, non-fallback TrainingRouter, and MockTrainingProvider (A32)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import tarfile
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName, VoiceCheckpointMetrics, utc_now

SUPPORTED_TRAINING_ENGINES = frozenset({"voxcpm2", "voxcpm1.5"})
DEFAULT_BASE_MODELS: dict[str, str] = {
    "voxcpm2": "openbmb/VoxCPM2",
    "voxcpm1.5": "openbmb/VoxCPM1.5",
}


@dataclass(frozen=True, slots=True)
class TrainingHyperparams:
    """Validated LoRA training hyperparameters shared across satellite adapters."""

    lora_rank: int = 32
    lora_alpha: int = 32
    max_steps: int = 200
    learning_rate: float = 1e-4
    batch_size: int = 1
    grad_accum_steps: int = 8
    max_duration_secs: int = 3600
    su_budget: float | None = None


@dataclass(frozen=True, slots=True)
class TrainingRequest:
    """Normalized training job dispatch payload passed to a TrainingProvider."""

    job_id: str
    tenant_id: str
    voice_id: str
    snapshot_id: str
    checkpoint_id: str
    engine: str
    dataset_url: str | None = None
    dataset_manifest: str | None = None
    dataset_dir: str | None = None
    allow_evict_pinned: bool = False
    hyperparams: TrainingHyperparams = field(default_factory=TrainingHyperparams)


@dataclass(frozen=True, slots=True)
class TrainingSubmission:
    """Receipt returned immediately when a TrainingProvider accepts a training job."""

    remote_job_id: str
    provider: ProviderName
    checkpoint_id: str
    status: str = "queued"
    stage: str = "queued"


@dataclass(frozen=True, slots=True)
class TrainingPollStatus:
    """Point-in-time status snapshot returned by TrainingProvider.poll_status."""

    remote_job_id: str
    status: str  # queued|evicting|running|restoring|completed|failed|cancelled|timed_out
    stage: str = "running"
    step: int = 0
    total_steps: int = 0
    epoch: float | None = None
    loss: float | None = None
    val_loss: float | None = None
    vram_peak_mb: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    artifact_download_url: str | None = None
    artifact_sha256: str | None = None
    inference_restored: bool = True
    pinned_restored: bool = True
    updated_at: str | None = None


@dataclass(frozen=True, slots=True)
class TrainingArtifact:
    """Verified LoRA checkpoint artifact fetched from a completed training job."""

    checkpoint_id: str
    artifact_bytes: bytes
    artifact_sha256: str
    base_model_id: str
    engine: str
    metrics: VoiceCheckpointMetrics
    filename: str = "artifact.tar.gz"
    content_type: str = "application/gzip"


@runtime_checkable
class TrainingProvider(Protocol):
    """Protocol implemented by every pluggable GPU training satellite adapter."""

    @property
    def name(self) -> ProviderName: ...

    async def submit_job(self, req: TrainingRequest) -> TrainingSubmission: ...

    async def poll_status(self, remote_job_id: str) -> TrainingPollStatus: ...

    async def cancel_job(self, remote_job_id: str) -> TrainingPollStatus: ...

    async def fetch_artifact(
        self, remote_job_id: str, poll: TrainingPollStatus
    ) -> TrainingArtifact: ...


def _build_mock_artifact_tarball(req: TrainingRequest) -> bytes:
    """Build a deterministic synthetic VoxCPM LoRA tar.gz payload for offline tests."""
    buf = io.BytesIO()
    meta = {
        "checkpoint_id": req.checkpoint_id,
        "engine": req.engine,
        "base_model_id": DEFAULT_BASE_MODELS.get(req.engine, "openbmb/VoxCPM2"),
        "lora_rank": req.hyperparams.lora_rank,
        "lora_alpha": req.hyperparams.lora_alpha,
        "max_steps": req.hyperparams.max_steps,
    }
    weights_payload = (
        f"RAWTTS-MOCK-SAFETENSORS:{req.voice_id}:{req.checkpoint_id}:{req.snapshot_id}"
    ).encode("utf-8")
    meta_bytes = json.dumps(meta, sort_keys=True).encode("utf-8")
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in (
            ("lora_weights.safetensors", weights_payload),
            ("lora_config.json", meta_bytes),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@dataclass
class _MockJobRecord:
    req: TrainingRequest
    remote_job_id: str
    poll_count: int = 0
    cancelled: bool = False
    artifact_bytes: bytes = b""
    artifact_sha256: str = ""


class MockTrainingProvider:
    """Deterministic offline TrainingProvider for automated testing (never silent fallback)."""

    def __init__(
        self,
        *,
        polls_to_complete: int = 2,
        simulate_timeout: bool = False,
        simulate_oom: bool = False,
        corrupt_artifact_sha256: bool = False,
        simulate_restore_failed: bool = False,
        hold_running: bool = False,
    ) -> None:
        self._polls_to_complete = max(1, polls_to_complete)
        self._simulate_timeout = simulate_timeout
        self._simulate_oom = simulate_oom
        self._corrupt_artifact_sha256 = corrupt_artifact_sha256
        self._simulate_restore_failed = simulate_restore_failed
        self._hold_running = hold_running
        self._jobs: dict[str, _MockJobRecord] = {}

    @property
    def name(self) -> ProviderName:
        return ProviderName.MOCK

    async def submit_job(self, req: TrainingRequest) -> TrainingSubmission:
        remote_id = f"mock_tr_{secrets.token_hex(6)}"
        artifact = _build_mock_artifact_tarball(req)
        digest = hashlib.sha256(artifact).hexdigest()
        self._jobs[remote_id] = _MockJobRecord(
            req=req,
            remote_job_id=remote_id,
            artifact_bytes=artifact,
            artifact_sha256=digest,
        )
        return TrainingSubmission(
            remote_job_id=remote_id,
            provider=self.name,
            checkpoint_id=req.checkpoint_id,
            status="queued",
            stage="queued",
        )

    async def poll_status(self, remote_job_id: str) -> TrainingPollStatus:
        rec = self._jobs.get(remote_job_id)
        if rec is None:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Mock training job not found: {remote_job_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        if self._simulate_timeout:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"Mock training provider timed out polling {remote_job_id}",
                outcome=OutcomeClass.INDETERMINATE,
            )

        rec.poll_count += 1
        total_steps = rec.req.hyperparams.max_steps
        now_iso = utc_now().isoformat()

        if rec.cancelled:
            return TrainingPollStatus(
                remote_job_id=remote_job_id,
                status="cancelled",
                stage="cancelled",
                step=min(total_steps, rec.poll_count * max(1, total_steps // 4)),
                total_steps=total_steps,
                vram_peak_mb=14117,
                inference_restored=not self._simulate_restore_failed,
                pinned_restored=not self._simulate_restore_failed,
                updated_at=now_iso,
            )

        if self._simulate_oom:
            return TrainingPollStatus(
                remote_job_id=remote_job_id,
                status="failed",
                stage="training",
                step=max(1, total_steps // 4),
                total_steps=total_steps,
                vram_peak_mb=24500,
                error_code="CUDA_OUT_OF_MEMORY",
                error_message="Simulated CUDA out of memory during LoRA backward pass",
                inference_restored=True,
                pinned_restored=True,
                updated_at=now_iso,
            )

        if self._hold_running or rec.poll_count < self._polls_to_complete:
            frac = min(0.9, rec.poll_count / (self._polls_to_complete + 1))
            step = max(1, int(total_steps * frac))
            loss = round(0.70 - 0.15 * frac, 4)
            return TrainingPollStatus(
                remote_job_id=remote_job_id,
                status="running",
                stage="training",
                step=step,
                total_steps=total_steps,
                epoch=round(frac * 2.0, 2),
                loss=loss,
                val_loss=round(loss + 0.03, 4),
                vram_peak_mb=14117,
                updated_at=now_iso,
            )

        reported_sha = (
            "0" * 64 if self._corrupt_artifact_sha256 else rec.artifact_sha256
        )
        return TrainingPollStatus(
            remote_job_id=remote_job_id,
            status="completed",
            stage="completed",
            step=total_steps,
            total_steps=total_steps,
            epoch=2.0,
            loss=0.4215,
            val_loss=0.4580,
            vram_peak_mb=14117,
            artifact_download_url=f"/train/jobs/{remote_job_id}/artifact",
            artifact_sha256=reported_sha,
            inference_restored=not self._simulate_restore_failed,
            pinned_restored=not self._simulate_restore_failed,
            updated_at=now_iso,
        )

    async def cancel_job(self, remote_job_id: str) -> TrainingPollStatus:
        rec = self._jobs.get(remote_job_id)
        if rec is None:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Mock training job not found: {remote_job_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        rec.cancelled = True
        return TrainingPollStatus(
            remote_job_id=remote_job_id,
            status="cancelled",
            stage="cancelled",
            step=0,
            total_steps=rec.req.hyperparams.max_steps,
            inference_restored=not self._simulate_restore_failed,
            pinned_restored=not self._simulate_restore_failed,
            updated_at=utc_now().isoformat(),
        )

    async def fetch_artifact(
        self, remote_job_id: str, poll: TrainingPollStatus
    ) -> TrainingArtifact:
        rec = self._jobs.get(remote_job_id)
        if rec is None:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Mock training job not found: {remote_job_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        expected_sha = poll.artifact_sha256 or rec.artifact_sha256
        actual_sha = hashlib.sha256(rec.artifact_bytes).hexdigest()
        if actual_sha != expected_sha:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_CORRUPT,
                f"Artifact SHA-256 mismatch for {remote_job_id}: "
                f"expected {expected_sha}, got {actual_sha}",
                outcome=OutcomeClass.FAILED,
            )
        return TrainingArtifact(
            checkpoint_id=rec.req.checkpoint_id,
            artifact_bytes=rec.artifact_bytes,
            artifact_sha256=actual_sha,
            base_model_id=DEFAULT_BASE_MODELS.get(rec.req.engine, "openbmb/VoxCPM2"),
            engine=rec.req.engine,
            metrics=VoiceCheckpointMetrics(
                final_loss=poll.loss,
                val_loss=poll.val_loss,
                steps=max(1, poll.step or rec.req.hyperparams.max_steps),
                lora_r=rec.req.hyperparams.lora_rank,
                lora_alpha=rec.req.hyperparams.lora_alpha,
                train_duration_sec=1.5,
                vram_peak_mb=poll.vram_peak_mb,
            ),
        )


class TrainingRouter:
    """Non-fallback router dispatching LoRA training across pluggable TrainingProviders (A32)."""

    def __init__(
        self,
        *,
        default_provider: ProviderName | None = None,
        providers: dict[ProviderName, TrainingProvider] | None = None,
    ) -> None:
        if default_provider is not None:
            self._default = default_provider
        else:
            raw = (
                os.environ.get("RAWTTS_DEFAULT_TRAINING_PROVIDER")
                or os.environ.get("RAWTTS_DEFAULT_PROVIDER")
                or ProviderName.MOCK.value
            ).strip()
            try:
                self._default = ProviderName(raw)
            except ValueError as exc:
                raise RawTTSError(
                    ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                    f"Unsupported default training provider: {raw}",
                    outcome=OutcomeClass.NOT_RUN,
                ) from exc

        if providers is not None:
            self._providers = dict(providers)
        else:
            from app.training.providers.dginfra import DginfraBatchTrainingProvider
            from app.training.providers.llmserver import LlmserverTrainingProvider

            self._providers = {
                ProviderName.MOCK: MockTrainingProvider(),
                ProviderName.HTTP_WORKER: LlmserverTrainingProvider(),
                ProviderName.DG_INFRA_BATCH: DginfraBatchTrainingProvider(),
            }

    @property
    def default_provider(self) -> ProviderName:
        return self._default

    def get_provider(self, provider: ProviderName | None = None) -> TrainingProvider:
        """Resolve an explicitly requested or default TrainingProvider (zero silent fallback)."""
        target = provider or self._default
        impl = self._providers.get(target)
        if impl is None:
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                f"Training provider '{target.value}' is not supported (zero silent fallback)",
                outcome=OutcomeClass.NOT_RUN,
            )
        return impl

    async def submit_job(
        self,
        req: TrainingRequest,
        *,
        provider: ProviderName | None = None,
    ) -> TrainingSubmission:
        return await self.get_provider(provider).submit_job(req)

    async def poll_status(
        self,
        remote_job_id: str,
        *,
        provider: ProviderName | None = None,
    ) -> TrainingPollStatus:
        return await self.get_provider(provider).poll_status(remote_job_id)

    async def cancel_job(
        self,
        remote_job_id: str,
        *,
        provider: ProviderName | None = None,
    ) -> TrainingPollStatus:
        return await self.get_provider(provider).cancel_job(remote_job_id)

    async def fetch_artifact(
        self,
        remote_job_id: str,
        poll: TrainingPollStatus,
        *,
        provider: ProviderName | None = None,
    ) -> TrainingArtifact:
        return await self.get_provider(provider).fetch_artifact(remote_job_id, poll)
