"""A4 Unified FastAPI + Streamable-HTTP MCP application entrypoint."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app.api.rest import (
    BearerAuthMiddleware,
    EventBus,
    MetricsRegistry,
    create_rest_router,
    verify_bearer_token,
)
from app.errors import RawTTSError
from app.mcp.server import create_mcp_server
from app.models import ProviderName
from app.storage.factory import StorageConfig, create_storage_bundle
from app.synthesis.providers.router import InferenceRouter
from app.synthesis.service import SynthesisFacade
from app.voices.ingest import AudioIngestService
from app.voices.publisher import VoicePublisher
from app.voices.router import create_voice_router
from app.voices.service import VoiceService


def _parse_cors_origins(raw: str | None) -> list[str]:
    if not raw:
        return ["http://localhost:3000", "http://127.0.0.1:3000"]
    return [item.strip() for item in raw.split(",") if item.strip()]


def create_app(
    *,
    storage_config: StorageConfig | None = None,
    api_token: str | None = None,
    default_provider: ProviderName | None = None,
    cors_origins: list[str] | None = None,
    default_tenant: str = "default",
) -> FastAPI:
    """Create and wire the unified RawTTS FastAPI + Streamable-HTTP MCP app."""
    cfg = storage_config or StorageConfig.from_env()
    bundle = create_storage_bundle(cfg)

    resolved_token = (
        api_token if api_token is not None else os.environ.get("RAWTTS_API_TOKEN", "")
    )
    resolved_provider = ProviderName(
        default_provider
        if default_provider is not None
        else os.environ.get("RAWTTS_DEFAULT_PROVIDER", ProviderName.MOCK.value)
    )
    resolved_origins = (
        cors_origins
        if cors_origins is not None
        else _parse_cors_origins(os.environ.get("RAWTTS_CORS_ORIGINS"))
    )

    event_bus = EventBus()
    metrics = MetricsRegistry()

    voice_service = VoiceService(bundle.voice_repo)
    ingest_service = AudioIngestService(bundle.voice_repo, bundle.blob_store, voice_service)
    publisher = VoicePublisher(bundle.voice_repo, bundle.blob_store, voice_service)
    inference_router = InferenceRouter(default_provider=resolved_provider)

    synthesis_service = SynthesisFacade(
        bundle.voice_repo,
        bundle.job_repo,
        bundle.blob_store,
        router=inference_router,
    )

    mcp_server, mcp_http_app = create_mcp_server(
        voice_service=voice_service,
        synthesis_service=synthesis_service,
        voice_repo=bundle.voice_repo,
        job_repo=bundle.job_repo,
        default_tenant=default_tenant,
        streamable_http_path="/mcp",
    )

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        await bundle.voice_repo.initialize()
        await bundle.job_repo.initialize()
        async with mcp_server.session_manager.run():
            yield

    fastapi_app = FastAPI(
        title="RawTTS Control Plane & MCP",
        version="0.1.0",
        lifespan=lifespan,
    )
    fastapi_app.state.api_token = resolved_token
    fastapi_app.state.metrics = metrics
    fastapi_app.state.event_bus = event_bus
    fastapi_app.state.storage_bundle = bundle
    fastapi_app.state.inference_router = inference_router

    if resolved_origins:
        fastapi_app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    fastapi_app.add_middleware(BearerAuthMiddleware, protected_prefixes=("/mcp",))

    @fastapi_app.middleware("http")
    async def _metrics_middleware(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        metrics.inc_request(request.url.path, request.method, response.status_code)
        return response

    @fastapi_app.exception_handler(RawTTSError)
    async def _rawtts_error_handler(
        _request: Request, exc: RawTTSError
    ) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    async def _probe_default_provider() -> dict[str, Any]:
        try:
            warmup = await inference_router.warmup()
            payload: dict[str, Any] = {
                "provider": resolved_provider.value,
                "ready": warmup.healthy,
                "detail": warmup.detail,
            }
            if warmup.default_engine is not None:
                payload["default_engine"] = warmup.default_engine
            if warmup.available_engines is not None:
                payload["available_engines"] = warmup.available_engines
            if warmup.engine is not None:
                payload["engine"] = warmup.engine
            return payload
        except RawTTSError as exc:
            return {
                "provider": resolved_provider.value,
                "ready": False,
                "detail": exc.message,
            }

    @fastapi_app.get("/health")
    async def health() -> JSONResponse:
        provider_health = await _probe_default_provider()
        return JSONResponse(
            status_code=200,
            content={
                "status": "ok",
                "storage": cfg.db_backend,
                "default_provider": resolved_provider.value,
                "provider_health": provider_health,
            },
        )

    @fastapi_app.get("/metrics")
    async def get_metrics() -> PlainTextResponse:
        provider_health = await _probe_default_provider()
        health_map = {resolved_provider.value: 1 if provider_health["ready"] else 0}
        return PlainTextResponse(
            content=metrics.render_prometheus(provider_health=health_map),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    fastapi_app.include_router(
        create_voice_router(
            voice_service,
            ingest_service,
            publisher,
            default_tenant=default_tenant,
            voice_dependencies=[Depends(verify_bearer_token)],
        )
    )
    fastapi_app.include_router(
        create_rest_router(
            synthesis_service=synthesis_service,
            inference_router=inference_router,
            job_repo=bundle.job_repo,
            blob_store=bundle.blob_store,
            event_bus=event_bus,
            metrics=metrics,
            default_tenant=default_tenant,
        )
    )
    fastapi_app.mount("/", mcp_http_app)

    return fastapi_app


app = create_app()
