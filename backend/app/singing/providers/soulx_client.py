"""LlmserverSoulXSvcProvider HTTP adapter targeting :8110 /singing/svc/* (:7737 soulx_singer) (A22 leaf)."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.singing.pitch_align import probe_wav_info
from app.singing.providers.svc import (
    SingingConversionRequest,
    SingingConversionResult,
    enforce_supported_svc_engine,
)


def _extract_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = data.get("detail")
            code = str(
                data.get("error_code")
                or data.get("code")
                or (detail.get("error_code") if isinstance(detail, dict) else "")
                or ""
            ).strip()
            msg = str(
                data.get("error_message")
                or data.get("message")
                or (detail.get("message") if isinstance(detail, dict) else detail)
                or resp.text
            ).strip()
            return code, msg
    except ValueError:
        pass
    return "", (resp.text or f"HTTP {resp.status_code}").strip()


def _raise_for_upstream_status(resp: httpx.Response, *, context: str) -> None:
    if resp.status_code < 400:
        return
    code, msg = _extract_error(resp)
    if resp.status_code in (409, 503) or code in ("WORKLOAD_INFLIGHT", "SINGING_VRAM_BUSY"):
        raise RawTTSError(
            ErrorCode.SINGING_GPU_BUSY,
            f"SoulX-Singer-SVC GPU busy during {context} (HTTP {resp.status_code} {code}): {msg}",
            http_status=503,
            outcome=OutcomeClass.FAILED,
            details={"upstream_status": resp.status_code, "upstream_code": code},
        )
    raise RawTTSError(
        ErrorCode.SINGING_SVC_FAILED,
        f"SoulX-Singer-SVC failed during {context} (HTTP {resp.status_code}): {msg}",
        http_status=502,
        outcome=OutcomeClass.FAILED,
    )


class LlmserverSoulXSvcProvider:
    """Async multipart HTTP adapter for llmserver :8110 /singing/svc/* (:7737 soulx_singer)."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        request_timeout_sec: float = 60.0,
        poll_interval_sec: float = 0.5,
        poll_timeout_sec: float = 360.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        env_url = os.environ.get("RAWTTS_HTTP_WORKER_URL") or os.environ.get("RAWTTS_WORKER_URL", "")
        self._base_url = (base_url if base_url is not None else env_url).strip().rstrip("/")
        self._request_timeout_sec = request_timeout_sec
        self._poll_interval_sec = poll_interval_sec
        self._poll_timeout_sec = poll_timeout_sec
        self._transport = transport

    @property
    def name(self) -> ProviderName:
        return ProviderName.HTTP_WORKER

    def _require_url(self) -> str:
        if not self._base_url:
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                "RAWTTS_HTTP_WORKER_URL is not configured for llmserver soulx_singer SVC",
                outcome=OutcomeClass.NOT_RUN,
            )
        return self._base_url

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._require_url(),
            timeout=self._request_timeout_sec,
            transport=self._transport,
        )

    async def convert(self, request: SingingConversionRequest) -> SingingConversionResult:
        enforce_supported_svc_engine(request.checkpoint_engine)
        auto_shift = request.pitch_shift_mode == "auto"
        try:
            async with self._client() as client:
                submit = await client.post(
                    "/singing/svc/jobs",
                    files={
                        "source_vocal": ("raw_vocals.wav", request.dry_vocal_wav, "audio/wav"),
                        "reference_voice": ("reference.wav", request.reference_voice_wav, "audio/wav"),
                    },
                    data={
                        "auto_shift": "true" if auto_shift else "false",
                        "pitch_shift": str(request.semi_tone_shift),
                    },
                )
                _raise_for_upstream_status(submit, context="submit")
                sdata = submit.json()
                remote_id = str(sdata.get("job_id") or "").strip()
                if not remote_id:
                    raise RawTTSError(
                        ErrorCode.SINGING_SVC_FAILED,
                        "SoulX-Singer-SVC submit response missing job_id",
                        outcome=OutcomeClass.FAILED,
                    )

                deadline = time.monotonic() + self._poll_timeout_sec
                vram_peak: int | None = None
                applied_shift = request.semi_tone_shift
                while True:
                    poll = await client.get(f"/singing/svc/jobs/{remote_id}")
                    _raise_for_upstream_status(poll, context="poll")
                    pdata = poll.json()
                    status = str(pdata.get("status") or "").strip().lower()
                    if pdata.get("vram_peak_mb") is not None:
                        vram_peak = int(pdata["vram_peak_mb"])
                    if pdata.get("pitch_shift_applied") is not None:
                        applied_shift = int(pdata["pitch_shift_applied"])
                    if status == "completed":
                        break
                    if status == "failed":
                        err_code = str(pdata.get("error_code") or "")
                        err_msg = str(pdata.get("error_message") or "remote SVC failed")
                        if err_code in ("WORKLOAD_INFLIGHT", "SINGING_VRAM_BUSY"):
                            raise RawTTSError(
                                ErrorCode.SINGING_GPU_BUSY,
                                err_msg,
                                http_status=503,
                                outcome=OutcomeClass.FAILED,
                            )
                        raise RawTTSError(
                            ErrorCode.SINGING_SVC_FAILED,
                            f"SoulX-Singer-SVC job {remote_id} failed ({err_code}): {err_msg}",
                            outcome=OutcomeClass.FAILED,
                        )
                    if time.monotonic() >= deadline:
                        raise RawTTSError(
                            ErrorCode.SINGING_UPSTREAM_TIMEOUT,
                            f"SoulX-Singer-SVC job {remote_id} timed out after {self._poll_timeout_sec:.0f}s",
                            outcome=OutcomeClass.INDETERMINATE,
                        )
                    await asyncio.sleep(self._poll_interval_sec)

                res = await client.get(f"/singing/svc/jobs/{remote_id}/result")
                _raise_for_upstream_status(res, context="result")
                wav_bytes = res.content
                try:
                    info = probe_wav_info(wav_bytes)
                except RawTTSError as exc:
                    raise RawTTSError(
                        ErrorCode.SINGING_SVC_FAILED,
                        f"SoulX-Singer-SVC returned invalid PCM WAV: {exc.message}",
                        http_status=502,
                        outcome=OutcomeClass.FAILED,
                    ) from exc

                hdr_rate = res.headers.get("x-singing-sample-rate")
                hdr_shift = res.headers.get("x-pitch-shift-applied")
                sample_rate = int(hdr_rate) if (hdr_rate and hdr_rate.isdigit()) else info.sample_rate
                if hdr_shift is not None:
                    try:
                        applied_shift = int(hdr_shift)
                    except ValueError:
                        pass

                return SingingConversionResult(
                    converted_vocal_wav=wav_bytes,
                    sample_rate=sample_rate,
                    pitch_shift_applied=applied_shift,
                    driver_id="soulx_singer",
                    vram_peak_mb=vram_peak,
                )
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.SINGING_UPSTREAM_TIMEOUT,
                f"SoulX-Singer-SVC upstream request timed out: {exc}",
                outcome=OutcomeClass.INDETERMINATE,
            ) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(
                ErrorCode.SINGING_SVC_FAILED,
                f"SoulX-Singer-SVC upstream transport error: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc

    async def health(self) -> dict[str, Any]:
        if not self._base_url:
            return {"ready": False, "driver": "soulx_singer", "detail": "unconfigured"}
        try:
            async with self._client() as client:
                resp = await client.get("/singing/svc/health")
                return {"ready": resp.status_code == 200, "driver": "soulx_singer", "status_code": resp.status_code}
        except httpx.HTTPError as exc:
            return {"ready": False, "driver": "soulx_singer", "detail": str(exc)}
