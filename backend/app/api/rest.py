"""A41 REST API routes, Bearer auth, OpenAI /v1/audio/speech, signed /blobs/{token}, and SSE."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.errors import ErrorCode, RawTTSError
from app.models import JobStatus, ProviderName
from app.storage import BlobStore, JobRepository
from app.synthesis.deck_batch import SlideInput
from app.synthesis.providers.router import InferenceRouter
from app.synthesis.service import SynthesisFacade

api_router = APIRouter()


class SynthesizeBody(BaseModel):
    voice_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=20000)
    sample_id: str | None = Field(default=None, max_length=64)
    checkpoint_id: str | None = Field(default=None, max_length=64)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    provider: ProviderName | None = None
    dict_overrides: dict[str, str] | None = None
    engine: str | None = Field(default=None, max_length=64)
    temperature: float | None = Field(default=None, ge=0.05, le=1.5)
    top_p: float | None = Field(default=None, ge=0.1, le=1.0)
    repetition_penalty: float | None = Field(default=None, ge=1.0, le=2.0)
    chunk_length: int | None = Field(default=None, ge=50, le=500)
    seed: int | None = Field(default=None, ge=0, le=2147483647)


class DeckSlideBody(BaseModel):
    slide_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=20000)
    notes: str | None = None


class SynthesizeDeckBody(BaseModel):
    voice_id: str = Field(min_length=1)
    slides: list[DeckSlideBody] = Field(min_length=1, max_length=200)
    sample_id: str | None = Field(default=None, max_length=64)
    checkpoint_id: str | None = Field(default=None, max_length=64)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    provider: ProviderName | None = None
    dict_overrides: dict[str, str] | None = None
    engine: str | None = Field(default=None, max_length=64)
    temperature: float | None = Field(default=None, ge=0.05, le=1.5)
    top_p: float | None = Field(default=None, ge=0.1, le=1.0)
    repetition_penalty: float | None = Field(default=None, ge=1.0, le=2.0)
    chunk_length: int | None = Field(default=None, ge=50, le=500)
    seed: int | None = Field(default=None, ge=0, le=2147483647)


def _extract_quality_params(body: SynthesizeBody | SynthesizeDeckBody) -> dict[str, Any] | None:
    params: dict[str, Any] = {}
    for key in ("engine", "temperature", "top_p", "repetition_penalty", "chunk_length", "seed"):
        val = getattr(body, key, None)
        if val is not None:
            params[key] = val
    return params or None


class OpenAISpeechBody(BaseModel):
    model: str = Field(default="rawtts-v1")
    input: str = Field(min_length=1, max_length=20000)
    voice: str = Field(min_length=1)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    response_format: str = Field(default="wav")


class WarmupBody(BaseModel):
    provider: ProviderName | None = None


class EventBus:
    """In-process async pub-sub bus for SSE job and synthesis progress events."""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()
        self._max_queue_size = max_queue_size

    def subscribe(self) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[tuple[str, dict[str, Any]]]) -> None:
        self._subscribers.discard(q)

    async def publish(self, event_name: str, payload: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait((event_name, payload))
            except asyncio.QueueFull:
                pass


class MetricsRegistry:
    """Lightweight Prometheus text-format metrics collector per observability.md."""

    def __init__(self) -> None:
        self.http_requests: dict[tuple[str, str, int], int] = defaultdict(int)
        self.auth_rejected: dict[str, int] = defaultdict(int)
        self.synthesis_latency_sum: dict[tuple[str, str], float] = defaultdict(float)
        self.synthesis_latency_count: dict[tuple[str, str], int] = defaultdict(int)
        self.active_jobs: int = 0

    def inc_request(self, route: str, method: str, status: int) -> None:
        self.http_requests[(route, method, status)] += 1

    def inc_auth_rejected(self, surface: str) -> None:
        self.auth_rejected[surface] += 1

    def observe_synthesis(self, provider: str, kind: str, seconds: float) -> None:
        key = (provider, kind)
        self.synthesis_latency_sum[key] += max(0.0, seconds)
        self.synthesis_latency_count[key] += 1

    def render_prometheus(self, provider_health: dict[str, int] | None = None) -> str:
        lines: list[str] = [
            "# HELP rawtts_http_requests_total Total HTTP requests processed",
            "# TYPE rawtts_http_requests_total counter",
        ]
        for (route, method, status), count in sorted(self.http_requests.items()):
            lines.append(
                f'rawtts_http_requests_total{{route="{route}",method="{method}",status="{status}"}} {count}'
            )
        lines.extend(
            [
                "# HELP rawtts_auth_rejected_total Rejected auth or signature checks",
                "# TYPE rawtts_auth_rejected_total counter",
            ]
        )
        for surface, count in sorted(self.auth_rejected.items()):
            lines.append(f'rawtts_auth_rejected_total{{surface="{surface}"}} {count}')
        lines.extend(
            [
                "# HELP rawtts_synthesis_latency_seconds_sum Cumulative synthesis latency in seconds",
                "# TYPE rawtts_synthesis_latency_seconds_sum counter",
                "# HELP rawtts_synthesis_latency_seconds_count Count of completed syntheses",
                "# TYPE rawtts_synthesis_latency_seconds_count counter",
            ]
        )
        for (provider, kind), total in sorted(self.synthesis_latency_sum.items()):
            cnt = self.synthesis_latency_count[(provider, kind)]
            lines.append(
                f'rawtts_synthesis_latency_seconds_sum{{provider="{provider}",kind="{kind}"}} {total:.6f}'
            )
            lines.append(
                f'rawtts_synthesis_latency_seconds_count{{provider="{provider}",kind="{kind}"}} {cnt}'
            )
        lines.extend(
            [
                "# HELP rawtts_active_jobs_gauge Currently running synthesis jobs",
                "# TYPE rawtts_active_jobs_gauge gauge",
                f"rawtts_active_jobs_gauge {self.active_jobs}",
            ]
        )
        if provider_health:
            lines.extend(
                [
                    "# HELP rawtts_satellite_health_status Satellite readiness (1=ready, 0=unavailable, -1=unsupported)",
                    "# TYPE rawtts_satellite_health_status gauge",
                ]
            )
            for provider, state in sorted(provider_health.items()):
                lines.append(
                    f'rawtts_satellite_health_status{{provider="{provider}"}} {state}'
                )
        return "\n".join(lines) + "\n"


def _resolve_api_token(request: Request) -> str:
    configured = getattr(request.app.state, "api_token", None)
    if configured is not None:
        return str(configured)
    return os.environ.get("RAWTTS_API_TOKEN", "")


def _is_valid_bearer(authorization: str | None, expected_token: str) -> bool:
    if not expected_token or not authorization:
        return False
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    presented = parts[1].strip()
    if not presented:
        return False
    return hmac.compare_digest(
        presented.encode("utf-8"), expected_token.encode("utf-8")
    )


async def verify_bearer_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    """FastAPI dependency enforcing Bearer auth only when RAWTTS_API_TOKEN is non-empty."""
    expected = _resolve_api_token(request).strip()
    if not expected:
        return ""
    if not _is_valid_bearer(authorization, expected):
        metrics: MetricsRegistry | None = getattr(request.app.state, "metrics", None)
        if metrics is not None:
            metrics.inc_auth_rejected("rest")
        raise RawTTSError(
            ErrorCode.AUTH_UNAUTHORIZED,
            "Missing or invalid Bearer token.",
            http_status=401,
        )
    return authorization.split(" ", 1)[1].strip()  # type: ignore[union-attr]


class BearerAuthMiddleware:
    """Pure ASGI middleware enforcing Bearer auth on /mcp when RAWTTS_API_TOKEN is set."""

    def __init__(self, app: Any, protected_prefixes: tuple[str, ...] = ("/mcp",)) -> None:
        self.app = app
        self.protected_prefixes = protected_prefixes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        if any(path == p or path.startswith(f"{p}/") for p in self.protected_prefixes):
            app_ref = scope.get("app")
            expected = (
                getattr(getattr(app_ref, "state", None), "api_token", None)
                if app_ref is not None
                else None
            )
            if expected is None:
                expected = os.environ.get("RAWTTS_API_TOKEN", "")
            expected_str = str(expected).strip()
            if expected_str:
                headers = {
                    k.decode("latin1").lower(): v.decode("latin1")
                    for k, v in scope.get("headers", [])
                }
                if not _is_valid_bearer(headers.get("authorization"), expected_str):
                    metrics = (
                        getattr(getattr(app_ref, "state", None), "metrics", None)
                        if app_ref is not None
                        else None
                    )
                    if metrics is not None:
                        metrics.inc_auth_rejected("mcp")
                    err = RawTTSError(
                        ErrorCode.AUTH_UNAUTHORIZED,
                        "Missing or invalid Bearer token for /mcp.",
                        http_status=401,
                    )
                    body = json.dumps(err.to_dict()).encode("utf-8")
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 401,
                            "headers": [
                                (b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode("ascii")),
                            ],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                    return

        await self.app(scope, receive, send)


def _single_result_payload(result: Any) -> dict[str, Any]:
    job = result.job
    payload: dict[str, Any] = {
        "job_id": job.job_id,
        "status": job.status.value,
        "outcome": result.outcome.value,
        "provider": job.provider.value,
        "voice_id": job.voice_id,
        "audio_url": result.audio_url,
        "duration_sec": result.duration_sec,
        "sample_rate": result.sample_rate,
        "sha256": result.sha256,
    }
    if getattr(result, "sample_id", None):
        payload["sample_id"] = result.sample_id
    if getattr(result, "checkpoint_id", None):
        payload["checkpoint_id"] = result.checkpoint_id
    return payload


def _deck_result_payload(result: Any) -> dict[str, Any]:
    job = result.job
    total_duration = round(sum(item.duration_sec for item in job.items), 3)
    payload: dict[str, Any] = {
        "job_id": job.job_id,
        "status": job.status.value,
        "outcome": result.outcome.value,
        "provider": job.provider.value,
        "voice_id": job.voice_id,
        "archive_url": job.archive_url,
        "total_duration_sec": total_duration,
        "slide_count": len(job.items),
        "items": [item.model_dump(mode="json") for item in job.items],
    }
    if getattr(result, "sample_id", None):
        payload["sample_id"] = result.sample_id
    if getattr(result, "checkpoint_id", None):
        payload["checkpoint_id"] = result.checkpoint_id
    return payload


def _parse_single_byte_range(range_header: str, total: int) -> tuple[int, int] | None:
    """Parse an RFC 7233 single-range `bytes=...` header; return None if invalid/unsatisfiable."""
    if total <= 0:
        return None
    raw = range_header.strip()
    if not raw.lower().startswith("bytes="):
        return None
    spec = raw[6:].strip()
    if not spec or "," in spec or "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    start_s = start_s.strip()
    end_s = end_s.strip()
    if not start_s and not end_s:
        return None
    try:
        if not start_s:
            suffix = int(end_s)
            if suffix <= 0:
                return None
            return max(0, total - suffix), total - 1
        start = int(start_s)
        if start < 0 or start >= total:
            return None
        if not end_s:
            return start, total - 1
        end = int(end_s)
        if end < start:
            return None
        return start, min(end, total - 1)
    except ValueError:
        return None


def create_rest_router(
    *,
    synthesis_service: SynthesisFacade,
    inference_router: InferenceRouter,
    job_repo: JobRepository,
    blob_store: BlobStore,
    event_bus: EventBus,
    metrics: MetricsRegistry,
    default_tenant: str = "default",
) -> APIRouter:
    """Build unified REST router (protected synthesis/jobs/events + signed /blobs/{token})."""
    router = APIRouter()
    auth_deps = [Depends(verify_bearer_token)]

    async def _publish_job_progress(job: Any) -> None:
        await event_bus.publish(
            "job.progress",
            {
                "job_id": job.job_id,
                "voice_id": job.voice_id,
                "kind": job.kind.value,
                "status": job.status.value,
                "progress_seq": job.progress_seq,
                "completed_items": job.completed_items,
                "total_items": job.total_items,
            },
        )

    @router.post("/api/synthesize", dependencies=auth_deps)
    async def synthesize(
        body: SynthesizeBody,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        t0 = time.perf_counter()
        metrics.active_jobs += 1
        try:
            result = await synthesis_service.synthesize_single(
                body.voice_id,
                tenant_id,
                body.text,
                sample_id=body.sample_id,
                checkpoint_id=body.checkpoint_id,
                speed=body.speed,
                dict_overrides=body.dict_overrides,
                provider=body.provider,
                quality_params=_extract_quality_params(body),
                preview=False,
                on_progress=_publish_job_progress,
            )
            metrics.observe_synthesis(
                result.job.provider.value, "single", time.perf_counter() - t0
            )
            return JSONResponse(status_code=200, content=_single_result_payload(result))
        finally:
            metrics.active_jobs = max(0, metrics.active_jobs - 1)

    @router.post("/api/synthesize/preview", dependencies=auth_deps)
    async def synthesize_preview(
        body: SynthesizeBody,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        t0 = time.perf_counter()
        metrics.active_jobs += 1
        try:
            result = await synthesis_service.synthesize_single(
                body.voice_id,
                tenant_id,
                body.text,
                sample_id=body.sample_id,
                checkpoint_id=body.checkpoint_id,
                speed=body.speed,
                dict_overrides=body.dict_overrides,
                provider=body.provider,
                quality_params=_extract_quality_params(body),
                preview=True,
                on_progress=_publish_job_progress,
            )
            metrics.observe_synthesis(
                result.job.provider.value, "preview", time.perf_counter() - t0
            )
            return JSONResponse(status_code=200, content=_single_result_payload(result))
        finally:
            metrics.active_jobs = max(0, metrics.active_jobs - 1)

    @router.post("/api/synthesize/deck", dependencies=auth_deps)
    async def synthesize_deck(
        body: SynthesizeDeckBody,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        t0 = time.perf_counter()
        metrics.active_jobs += 1
        try:
            slides = [
                SlideInput(slide_id=s.slide_id, text=s.text)
                for s in body.slides
            ]
            result = await synthesis_service.synthesize_deck(
                body.voice_id,
                tenant_id,
                slides,
                sample_id=body.sample_id,
                checkpoint_id=body.checkpoint_id,
                speed=body.speed,
                dict_overrides=body.dict_overrides,
                provider=body.provider,
                quality_params=_extract_quality_params(body),
                on_progress=_publish_job_progress,
            )
            metrics.observe_synthesis(
                result.job.provider.value, "deck", time.perf_counter() - t0
            )
            return JSONResponse(status_code=200, content=_deck_result_payload(result))
        finally:
            metrics.active_jobs = max(0, metrics.active_jobs - 1)

    @router.get("/api/jobs", dependencies=auth_deps)
    async def list_jobs(
        status: JobStatus | None = None,
        voice_id: str | None = None,
        limit: int = 50,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        jobs = await job_repo.list_jobs(
            tenant_id=tenant_id,
            voice_id=voice_id,
            limit=max(1, min(limit, 200)),
        )
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        return JSONResponse(
            status_code=200,
            content={"jobs": [j.model_dump(mode="json") for j in jobs]},
        )

    @router.get("/api/jobs/{job_id}", dependencies=auth_deps)
    async def get_job(
        job_id: str,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        job = await job_repo.get_job(job_id, tenant_id=tenant_id)
        if job is None:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Job '{job_id}' not found.",
                http_status=404,
            )
        return JSONResponse(status_code=200, content=job.model_dump(mode="json"))

    @router.post("/api/providers/warmup", dependencies=auth_deps)
    async def warmup_provider(body: WarmupBody | None = None) -> JSONResponse:
        provider = body.provider if body is not None else None
        health = await inference_router.warmup(provider)
        return JSONResponse(
            status_code=200,
            content={
                "provider": health.provider.value,
                "ready": health.healthy,
                "detail": health.detail,
            },
        )

    @router.post("/v1/audio/speech", dependencies=auth_deps)
    async def openai_speech(
        body: OpenAISpeechBody,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> Response:
        if body.response_format.lower() != "wav":
            raise RawTTSError(
                ErrorCode.AUDIO_FORMAT_UNSUPPORTED,
                "Phase 1 supports response_format='wav' only.",
                http_status=400,
            )
        tenant_id = (x_tenant_id or default_tenant).strip() or default_tenant
        t0 = time.perf_counter()
        metrics.active_jobs += 1
        try:
            result = await synthesis_service.synthesize_single(
                body.voice,
                tenant_id,
                body.input,
                speed=body.speed,
                preview=False,
                on_progress=_publish_job_progress,
            )
            metrics.observe_synthesis(
                result.job.provider.value, "openai_speech", time.perf_counter() - t0
            )
            wav_key = f"jobs/{result.job.job_id}/single.wav"
            audio_bytes, _meta = await blob_store.get_blob(wav_key)
            return Response(
                content=audio_bytes,
                media_type="audio/wav",
                headers={
                    "X-Job-Id": result.job.job_id,
                    "X-Audio-SHA256": result.sha256,
                    "X-Audio-Duration": f"{result.duration_sec:.3f}",
                },
            )
        finally:
            metrics.active_jobs = max(0, metrics.active_jobs - 1)

    @router.get("/api/events", dependencies=auth_deps)
    async def sse_events(request: Request, once: bool = False) -> StreamingResponse:
        queue = event_bus.subscribe()

        async def _stream() -> AsyncIterator[str]:
            try:
                yield 'event: connected\ndata: {"status":"ok"}\n\n'
                if once:
                    return
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event_name, payload = await asyncio.wait_for(
                            queue.get(), timeout=15.0
                        )
                        yield f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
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

    @router.api_route("/blobs/{token:path}", methods=["GET", "HEAD"])
    async def download_blob(
        token: str,
        request: Request,
        range_header: Annotated[str | None, Header(alias="Range")] = None,
    ) -> Response:
        try:
            key = blob_store.verify_token(token)
        except RawTTSError as exc:
            metrics.inc_auth_rejected("blob")
            raise exc
        data, meta = await blob_store.get_blob(key)
        total = len(data)
        base_headers = {
            "Accept-Ranges": "bytes",
            "X-Blob-SHA256": meta.sha256,
            "Cache-Control": "private, max-age=300",
        }
        is_head = request.method.upper() == "HEAD"

        if range_header is not None:
            parsed = _parse_single_byte_range(range_header, total)
            if parsed is None:
                return Response(
                    content=b"",
                    status_code=416,
                    headers={
                        **base_headers,
                        "Content-Range": f"bytes */{total}",
                    },
                )
            start, end = parsed
            sliced = data[start : end + 1]
            return Response(
                content=b"" if is_head else sliced,
                status_code=206,
                media_type=meta.content_type,
                headers={
                    **base_headers,
                    "Content-Range": f"bytes {start}-{end}/{total}",
                    "Content-Length": str(len(sliced)),
                },
            )

        return Response(
            content=b"" if is_head else data,
            status_code=200,
            media_type=meta.content_type,
            headers={
                **base_headers,
                "Content-Length": str(total),
            },
        )

    return router
