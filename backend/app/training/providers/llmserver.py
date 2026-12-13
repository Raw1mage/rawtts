"""LlmserverTrainingProvider targeting llmserver-rawtts-edge /train/jobs (A32 leaf)."""

from __future__ import annotations

import hashlib
import os
from typing import Any
from urllib.parse import urlparse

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


def _extract_error_detail(resp: httpx.Response) -> tuple[str, str]:
    """Parse structured error_code and message from an llmserver JSON/text error body."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            code = str(
                data.get("error_code")
                or data.get("code")
                or (data.get("detail", {}).get("error_code") if isinstance(data.get("detail"), dict) else "")
                or ""
            ).strip()
            msg = str(
                data.get("error_message")
                or data.get("message")
                or (data.get("detail", {}).get("message") if isinstance(data.get("detail"), dict) else data.get("detail"))
                or resp.text
            ).strip()
            return code, msg
    except ValueError:
        pass
    return "", (resp.text or f"HTTP {resp.status_code}").strip()


def _parse_poll_payload(remote_job_id: str, data: dict[str, Any]) -> TrainingPollStatus:
    """Normalize a GET/DELETE /train/jobs/{id} JSON response into TrainingPollStatus."""
    return TrainingPollStatus(
        remote_job_id=str(data.get("job_id") or remote_job_id),
        status=str(data.get("status") or "running").strip().lower(),
        stage=str(data.get("stage") or data.get("status") or "running"),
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
        inference_restored=bool(data.get("inference_restored", True)),
        pinned_restored=bool(data.get("pinned_restored", True)),
        updated_at=str(data["updated_at"]) if data.get("updated_at") else None,
    )


class LlmserverTrainingProvider:
    """HTTP adapter for llmserver-rawtts-edge RTX 3090 time-sharing /train/jobs API."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        control_token: str | None = None,
        timeout_sec: float = 60.0,
        artifact_timeout_sec: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        env_url = os.environ.get("RAWTTS_HTTP_WORKER_URL") or os.environ.get(
            "RAWTTS_WORKER_URL", ""
        )
        self._base_url = (base_url if base_url is not None else env_url).strip().rstrip("/")
        env_token = os.environ.get("RAWTTS_LLMSERVER_CONTROL_TOKEN", "")
        self._control_token = (
            control_token if control_token is not None else env_token
        ).strip()
        self._timeout_sec = timeout_sec
        self._artifact_timeout_sec = artifact_timeout_sec
        self._transport = transport
        self._submitted_meta: dict[str, TrainingRequest] = {}

    @property
    def name(self) -> ProviderName:
        return ProviderName.HTTP_WORKER

    def _require_url(self) -> str:
        if not self._base_url:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "RAWTTS_HTTP_WORKER_URL is not configured for llmserver training",
                outcome=OutcomeClass.NOT_RUN,
            )
        return self._base_url

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._control_token:
            headers["Authorization"] = f"Bearer {self._control_token}"
        return headers

    def _client(self, *, timeout_sec: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._require_url(),
            timeout=timeout_sec if timeout_sec is not None else self._timeout_sec,
            headers=self._headers(),
            transport=self._transport,
        )

    async def submit_job(self, req: TrainingRequest) -> TrainingSubmission:
        """Submit POST /train/jobs with exact llmserver-rawtts-edge contract (never /control/lease)."""
        url = self._require_url()
        if req.engine not in SUPPORTED_TRAINING_ENGINES:
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                f"Unsupported llmserver training engine '{req.engine}' "
                f"(supported: {', '.join(sorted(SUPPORTED_TRAINING_ENGINES))})",
                outcome=OutcomeClass.NOT_RUN,
            )

        payload: dict[str, Any] = {
            "model_family": req.engine,
            "checkpoint_id": req.checkpoint_id,
            "lora_rank": req.hyperparams.lora_rank,
            "max_steps": req.hyperparams.max_steps,
            "learning_rate": req.hyperparams.learning_rate,
            "batch_size": req.hyperparams.batch_size,
            "allow_evict_pinned": bool(req.allow_evict_pinned),
            "max_duration_secs": req.hyperparams.max_duration_secs,
        }
        if req.dataset_url:
            payload["dataset_url"] = req.dataset_url
        if req.dataset_manifest:
            payload["dataset_manifest"] = req.dataset_manifest
        if req.dataset_dir:
            payload["dataset_dir"] = req.dataset_dir

        try:
            async with self._client() as client:
                resp = await client.post("/train/jobs", json=payload)
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"llmserver POST /train/jobs timed out at {url}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver POST /train/jobs unreachable at {url}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        if resp.status_code == 409:
            err_code, detail = _extract_error_detail(resp)
            raise RawTTSError(
                ErrorCode.TRAINING_GPU_BUSY,
                f"RTX 3090 training mutex busy ({err_code or 'TRAIN_JOB_BUSY'}): {detail}",
                http_status=503,
                outcome=OutcomeClass.NOT_RUN,
                details={"upstream_code": err_code or "TRAIN_JOB_BUSY"},
            )
        if resp.status_code == 400:
            err_code, detail = _extract_error_detail(resp)
            if "ALLOW_EVICT_PINNED" in err_code.upper() or "allow_evict_pinned" in detail:
                raise RawTTSError(
                    ErrorCode.TRAINING_PINNED_EVICTION_REQUIRED,
                    f"llmserver requires explicit allow_evict_pinned=true: {detail}",
                    http_status=409,
                    outcome=OutcomeClass.NOT_RUN,
                    details={"upstream_code": err_code or "ALLOW_EVICT_PINNED_REQUIRED"},
                )
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver rejected POST /train/jobs (400): {detail}",
                http_status=422,
                outcome=OutcomeClass.NOT_RUN,
            )
        if resp.status_code in (401, 403):
            _, detail = _extract_error_detail(resp)
            raise RawTTSError(
                ErrorCode.AUTH_UNAUTHORIZED,
                f"llmserver control_auth rejected POST /train/jobs ({resp.status_code}): {detail}",
                http_status=401,
                outcome=OutcomeClass.NOT_RUN,
            )
        if resp.status_code in (404, 405, 501):
            _, detail = _extract_error_detail(resp)
            raise RawTTSError(
                ErrorCode.PROVIDER_BACKEND_UNSUPPORTED,
                f"llmserver /train/jobs not available at {url} ({resp.status_code}): {detail}",
                outcome=OutcomeClass.NOT_RUN,
            )
        if resp.status_code not in (200, 201, 202):
            _, detail = _extract_error_detail(resp)
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver POST /train/jobs failed ({resp.status_code}): {detail}",
                outcome=OutcomeClass.FAILED,
            )

        data = resp.json()
        remote_job_id = str(data.get("job_id") or req.job_id)
        checkpoint_id = str(data.get("checkpoint_id") or req.checkpoint_id)
        self._submitted_meta[remote_job_id] = req
        return TrainingSubmission(
            remote_job_id=remote_job_id,
            provider=self.name,
            checkpoint_id=checkpoint_id,
            status=str(data.get("status") or "queued").lower(),
            stage=str(data.get("stage") or data.get("status") or "queued"),
        )

    async def poll_status(self, remote_job_id: str) -> TrainingPollStatus:
        """Poll GET /train/jobs/{job_id} and surface restore/timeout guarantees faithfully."""
        url = self._require_url()
        try:
            async with self._client() as client:
                resp = await client.get(f"/train/jobs/{remote_job_id}")
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"llmserver GET /train/jobs/{remote_job_id} timed out at {url}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver GET /train/jobs/{remote_job_id} failed at {url}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc

        if resp.status_code == 404:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Remote training job not found on llmserver: {remote_job_id}",
                outcome=OutcomeClass.FAILED,
            )
        if resp.status_code >= 400:
            _, detail = _extract_error_detail(resp)
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver poll failed ({resp.status_code}): {detail}",
                outcome=OutcomeClass.INDETERMINATE,
            )
        return _parse_poll_payload(remote_job_id, resp.json())

    async def cancel_job(self, remote_job_id: str) -> TrainingPollStatus:
        """Abort training via DELETE /train/jobs/{job_id} triggering Snapshot+Guaranteed Restore."""
        url = self._require_url()
        try:
            async with self._client() as client:
                resp = await client.delete(f"/train/jobs/{remote_job_id}")
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"llmserver DELETE /train/jobs/{remote_job_id} timed out at {url}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver DELETE /train/jobs/{remote_job_id} failed at {url}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        if resp.status_code == 404:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Remote training job not found for cancel: {remote_job_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        if resp.status_code >= 400:
            _, detail = _extract_error_detail(resp)
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver DELETE /train/jobs/{remote_job_id} failed ({resp.status_code}): {detail}",
                outcome=OutcomeClass.FAILED,
            )
        data = resp.json() if resp.content else {"job_id": remote_job_id, "status": "cancelled"}
        return _parse_poll_payload(remote_job_id, data)

    def _resolve_artifact_path(self, remote_job_id: str, raw_url: str | None) -> str:
        """Guard artifact download URL to relative path or exact configured llmserver origin."""
        if not raw_url:
            return f"/train/jobs/{remote_job_id}/artifact"
        if raw_url.startswith("/") and not raw_url.startswith("//"):
            return raw_url
        parsed = urlparse(raw_url)
        base_parsed = urlparse(self._require_url())
        if parsed.scheme == base_parsed.scheme and parsed.netloc == base_parsed.netloc:
            path = parsed.path or f"/train/jobs/{remote_job_id}/artifact"
            return f"{path}?{parsed.query}" if parsed.query else path
        raise RawTTSError(
            ErrorCode.LORA_URL_SECURITY_VIOLATION,
            f"Refused cross-origin artifact_download_url from llmserver: {raw_url}",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )

    async def fetch_artifact(
        self, remote_job_id: str, poll: TrainingPollStatus
    ) -> TrainingArtifact:
        """Download GET /train/jobs/{job_id}/artifact and verify artifact_sha256."""
        url = self._require_url()
        artifact_path = self._resolve_artifact_path(remote_job_id, poll.artifact_download_url)
        try:
            async with self._client(timeout_sec=self._artifact_timeout_sec) as client:
                resp = await client.get(artifact_path)
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE,
                f"llmserver artifact download timed out at {url}{artifact_path}: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver artifact download failed at {url}{artifact_path}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        if resp.status_code >= 400:
            _, detail = _extract_error_detail(resp)
            raise RawTTSError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"llmserver artifact fetch returned {resp.status_code}: {detail}",
                outcome=OutcomeClass.FAILED,
            )

        raw_bytes = resp.content
        if not raw_bytes:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_CORRUPT,
                f"llmserver returned empty artifact for {remote_job_id}",
                outcome=OutcomeClass.FAILED,
            )
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if poll.artifact_sha256 and actual_sha != poll.artifact_sha256.lower():
            raise RawTTSError(
                ErrorCode.CHECKPOINT_CORRUPT,
                f"Artifact SHA-256 mismatch for {remote_job_id}: "
                f"expected {poll.artifact_sha256}, got {actual_sha}",
                outcome=OutcomeClass.FAILED,
            )

        req_meta = self._submitted_meta.get(remote_job_id)
        engine = req_meta.engine if req_meta is not None else "voxcpm2"
        checkpoint_id = req_meta.checkpoint_id if req_meta is not None else f"ckpt_{remote_job_id[:16]}"
        lora_r = req_meta.hyperparams.lora_rank if req_meta is not None else 32
        lora_alpha = req_meta.hyperparams.lora_alpha if req_meta is not None else 32
        steps = max(1, poll.step or (req_meta.hyperparams.max_steps if req_meta else 1))
        return TrainingArtifact(
            checkpoint_id=checkpoint_id,
            artifact_bytes=raw_bytes,
            artifact_sha256=actual_sha,
            base_model_id=DEFAULT_BASE_MODELS.get(engine, "openbmb/VoxCPM2"),
            engine=engine,
            metrics=VoiceCheckpointMetrics(
                final_loss=poll.loss,
                val_loss=poll.val_loss,
                steps=steps,
                lora_r=lora_r,
                lora_alpha=lora_alpha,
                train_duration_sec=0.0,
                vram_peak_mb=poll.vram_peak_mb,
            ),
        )
