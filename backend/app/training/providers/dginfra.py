"""DginfraBatchTrainingProvider for non-disruptive daytime ModaOne GPU batch training (A32 leaf)."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName, VoiceCheckpointMetrics
from app.training.providers.router import (
    DEFAULT_BASE_MODELS,
    SUPPORTED_TRAINING_ENGINES,
    TrainingArtifact,
    TrainingPollStatus,
    TrainingRequest,
    TrainingSubmission,
)

TeardownHook = Callable[[str], Awaitable[None]]

# Conservative SU-per-step estimate for preflight budget enforcement (dginfra-discipline).
DEFAULT_ESTIMATED_SU_PER_100_STEPS = 0.5


class DginfraBatchTrainingProvider:
    """ModaOne dginfra-batch cloud GPU adapter with SU cap, heartbeat, and deadman teardown."""

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        s3_bucket: str | None = None,
        api_token: str | None = None,
        max_su_budget: float | None = None,
        timeout_sec: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._endpoint = (
            endpoint if endpoint is not None else os.environ.get("RAWTTS_DGINFRA_ENDPOINT", "")
        ).strip().rstrip("/")
        self._s3_bucket = (
            s3_bucket if s3_bucket is not None else os.environ.get("RAWTTS_DGINFRA_S3_BUCKET", "")
        ).strip()
        self._api_token = (
            api_token if api_token is not None else os.environ.get("RAWTTS_DGINFRA_API_TOKEN", "")
        ).strip()
        if max_su_budget is not None:
            self._max_su_budget = max_su_budget
        else:
            raw_su = os.environ.get("RAWTTS_DGINFRA_MAX_SU", "10.0").strip()
            self._max_su_budget = float(raw_su) if raw_su else 10.0
        self._timeout_sec = timeout_sec
        self._transport = transport
        self._teardown_hooks: list[TeardownHook] = []
        self._submitted_meta: dict[str, TrainingRequest] = {}

    @property
    def name(self) -> ProviderName:
        return ProviderName.DG_INFRA_BATCH

    def register_teardown_hook(self, hook: TeardownHook) -> None:
        """Register a deadman teardown callback executed on cancel or terminal failure."""
        self._teardown_hooks.append(hook)

    async def run_teardowns(self, remote_job_id: str) -> None:
        """Execute all registered deadman teardown hooks cleanly."""
        for hook in self._teardown_hooks:
            await hook(remote_job_id)

    def _require_configured(self) -> str:
        if not self._endpoint or not self._s3_bucket:
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                "dginfra-batch training requires RAWTTS_DGINFRA_ENDPOINT and "
                "RAWTTS_DGINFRA_S3_BUCKET (zero silent fallback)",
                outcome=OutcomeClass.NOT_RUN,
            )
        return self._endpoint

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._api_token:
            headers["Authorization"] = f"Bearer {self._api_token}"
        return headers

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._require_configured(),
            timeout=self._timeout_sec,
            headers=self._headers(),
            transport=self._transport,
        )

    def estimate_su(self, req: TrainingRequest) -> float:
        """Estimate ModaOne SU spend for preflight cap enforcement."""
        return round((req.hyperparams.max_steps / 100.0) * DEFAULT_ESTIMATED_SU_PER_100_STEPS, 4)

    async def submit_job(self, req: TrainingRequest) -> TrainingSubmission:
        """Validate configuration + SU budget cap and dispatch batch job to ModaOne."""
        endpoint = self._require_configured()
        if req.engine not in SUPPORTED_TRAINING_ENGINES:
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                f"Unsupported dginfra-batch engine '{req.engine}'",
                outcome=OutcomeClass.NOT_RUN,
            )

        cap = req.hyperparams.su_budget if req.hyperparams.su_budget is not None else self._max_su_budget
        estimated_su = self.estimate_su(req)
        if estimated_su > cap:
            raise RawTTSError(
                ErrorCode.TRAINING_SU_BUDGET_EXCEEDED,
                f"Estimated SU ({estimated_su:.2f}) exceeds configured cap ({cap:.2f})",
                http_status=402,
                outcome=OutcomeClass.NOT_RUN,
                details={"estimated_su": estimated_su, "su_budget_cap": cap},
            )

        payload: dict[str, Any] = {
            "job_id": req.job_id,
            "checkpoint_id": req.checkpoint_id,
            "model_family": req.engine,
            "s3_bucket": self._s3_bucket,
            "dataset_url": req.dataset_url,
            "lora_rank": req.hyperparams.lora_rank,
            "max_steps": req.hyperparams.max_steps,
            "learning_rate": req.hyperparams.learning_rate,
            "batch_size": req.hyperparams.batch_size,
            "max_duration_secs": req.hyperparams.max_duration_secs,
            "su_budget_cap": cap,
            "deadman_teardown": True,
        }
        try:
            async with self._client() as client:
                resp = await client.post("/batch/train", json=payload)
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"dginfra-batch submit timed out at {endpoint}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"dginfra-batch endpoint unreachable at {endpoint}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        if resp.status_code == 402:
            raise RawTTSError(
                ErrorCode.TRAINING_SU_BUDGET_EXCEEDED,
                f"dginfra-batch rejected job due to SU budget cap: {resp.text}",
                http_status=402,
                outcome=OutcomeClass.NOT_RUN,
            )
        if resp.status_code >= 400:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"dginfra-batch submit failed ({resp.status_code}): {resp.text}",
                outcome=OutcomeClass.FAILED,
            )

        data = resp.json()
        remote_id = str(data.get("job_id") or req.job_id)
        self._submitted_meta[remote_id] = req
        return TrainingSubmission(
            remote_job_id=remote_id,
            provider=self.name,
            checkpoint_id=req.checkpoint_id,
            status=str(data.get("status") or "queued").lower(),
            stage=str(data.get("stage") or "staging_s3"),
        )

    async def poll_status(self, remote_job_id: str) -> TrainingPollStatus:
        """Poll batch job heartbeat and SU metrics from ModaOne."""
        endpoint = self._require_configured()
        try:
            async with self._client() as client:
                resp = await client.get(f"/batch/train/{remote_job_id}")
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"dginfra-batch heartbeat timed out at {endpoint}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"dginfra-batch poll failed at {endpoint}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc

        if resp.status_code >= 400:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"dginfra-batch poll returned {resp.status_code}: {resp.text}",
                outcome=OutcomeClass.INDETERMINATE,
            )
        data = resp.json()
        return TrainingPollStatus(
            remote_job_id=str(data.get("job_id") or remote_job_id),
            status=str(data.get("status") or "running").lower(),
            stage=str(data.get("stage") or "running"),
            step=int(data.get("step") or 0),
            total_steps=int(data.get("total_steps") or 0),
            epoch=float(data["epoch"]) if data.get("epoch") is not None else None,
            loss=float(data["loss"]) if data.get("loss") is not None else None,
            val_loss=float(data["val_loss"]) if data.get("val_loss") is not None else None,
            vram_peak_mb=int(data["vram_peak_mb"]) if data.get("vram_peak_mb") is not None else None,
            error_code=str(data["error_code"]) if data.get("error_code") else None,
            error_message=str(data["error_message"]) if data.get("error_message") else None,
            artifact_download_url=(
                str(data["artifact_download_url"]) if data.get("artifact_download_url") else None
            ),
            artifact_sha256=(
                str(data["artifact_sha256"]).lower() if data.get("artifact_sha256") else None
            ),
            inference_restored=True,
            pinned_restored=True,
            updated_at=str(data["updated_at"]) if data.get("updated_at") else None,
        )

    async def cancel_job(self, remote_job_id: str) -> TrainingPollStatus:
        """Issue deadman teardown on ModaOne batch job and execute local teardown hooks."""
        endpoint = self._require_configured()
        try:
            async with self._client() as client:
                resp = await client.delete(f"/batch/train/{remote_job_id}")
        except httpx.TimeoutException as exc:
            await self.run_teardowns(remote_job_id)
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"dginfra-batch teardown timed out at {endpoint}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            await self.run_teardowns(remote_job_id)
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"dginfra-batch teardown failed at {endpoint}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        await self.run_teardowns(remote_job_id)
        if resp.status_code >= 400:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"dginfra-batch teardown returned {resp.status_code}: {resp.text}",
                outcome=OutcomeClass.FAILED,
            )
        return TrainingPollStatus(
            remote_job_id=remote_job_id,
            status="cancelled",
            stage="torn_down",
            inference_restored=True,
            pinned_restored=True,
        )

    async def fetch_artifact(
        self, remote_job_id: str, poll: TrainingPollStatus
    ) -> TrainingArtifact:
        """Fetch staged S3/batch artifact and enforce SHA-256 integrity."""
        endpoint = self._require_configured()
        path = poll.artifact_download_url or f"/batch/train/{remote_job_id}/artifact"
        try:
            async with self._client() as client:
                resp = await client.get(path)
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"dginfra-batch artifact fetch failed at {endpoint}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc
        if resp.status_code >= 400 or not resp.content:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_CORRUPT,
                f"dginfra-batch returned invalid artifact ({resp.status_code})",
                outcome=OutcomeClass.FAILED,
            )
        actual_sha = hashlib.sha256(resp.content).hexdigest()
        if poll.artifact_sha256 and actual_sha != poll.artifact_sha256.lower():
            raise RawTTSError(
                ErrorCode.CHECKPOINT_CORRUPT,
                f"dginfra-batch artifact SHA-256 mismatch: expected {poll.artifact_sha256}, got {actual_sha}",
                outcome=OutcomeClass.FAILED,
            )
        req_meta = self._submitted_meta.get(remote_job_id)
        engine = req_meta.engine if req_meta is not None else "voxcpm2"
        checkpoint_id = req_meta.checkpoint_id if req_meta is not None else f"ckpt_{remote_job_id[:16]}"
        return TrainingArtifact(
            checkpoint_id=checkpoint_id,
            artifact_bytes=resp.content,
            artifact_sha256=actual_sha,
            base_model_id=DEFAULT_BASE_MODELS.get(engine, "openbmb/VoxCPM2"),
            engine=engine,
            metrics=VoiceCheckpointMetrics(
                final_loss=poll.loss,
                val_loss=poll.val_loss,
                steps=max(1, poll.step or (req_meta.hyperparams.max_steps if req_meta else 1)),
                lora_r=req_meta.hyperparams.lora_rank if req_meta else 32,
                lora_alpha=req_meta.hyperparams.lora_alpha if req_meta else 32,
                vram_peak_mb=poll.vram_peak_mb,
            ),
        )
