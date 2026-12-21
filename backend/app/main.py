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
from app.corpus.asr import AsrProvider, AsrRouter
from app.corpus.exporter import CorpusSnapshotExporter
from app.corpus.importer import LongAudioImporter
from app.corpus.pipeline import CorpusPrepFacade
from app.corpus.qc import CorpusClipScorer
from app.corpus.router import create_corpus_router
from app.corpus.slicer import SpeechSlicer, VadSpeechSlicer
from app.errors import RawTTSError
from app.mcp.server import create_mcp_server
from app.meeting.asr_router import StreamingAsrRouter
from app.meeting.cmsgw_client import AgentSlideProvider
from app.meeting.coalescer import CoalescerConfig
from app.meeting.orchestrator import MeetingOrchestratorFacade
from app.meeting.router import create_meeting_router
from app.models import ProviderName
from app.singing.cover_service import SingingCoverFacade
from app.singing.lyrics import LyricsPromptValidator
from app.singing.mixer import StemRemixMaster
from app.singing.pipeline_bridge import SongVoiceSwapBridge
from app.singing.pitch_align import VocalPitchAligner
from app.singing.providers.composer import ComposerRouter
from app.singing.providers.separator import SeparatorRouter
from app.singing.router import create_singing_router
from app.singing.song_service import SongGenerationFacade
from app.singing.svc_router import SingingConversionFacade, SingingProviderRouter
from app.singing.validator import SingingRequestValidator
from app.storage.factory import StorageConfig, create_storage_bundle
from app.synthesis.providers.router import InferenceRouter
from app.synthesis.service import SynthesisFacade
from app.training.checkpoints import CheckpointRegistryService
from app.training.monitor import TrainingJobMonitor
from app.training.providers.router import TrainingRouter
from app.training.router import create_training_router
from app.training.service import TrainingFacade
from app.voices.auto_asr import resolve_default_voice_asr_provider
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
    asr_router: AsrRouter | None = None,
    voice_asr_provider: AsrProvider | None = None,
    speech_slicer: SpeechSlicer | None = None,
    max_import_bytes: int | None = None,
    min_import_duration_sec: float | None = None,
    max_import_duration_sec: float | None = None,
    min_snapshot_duration_sec: float | None = None,
    training_router: TrainingRouter | None = None,
    inference_router: InferenceRouter | None = None,
    training_poll_interval_sec: float = 2.0,
    training_heartbeat_timeout_sec: float = 120.0,
    separator_router: SeparatorRouter | None = None,
    svc_router: SingingProviderRouter | None = None,
    composer_router: ComposerRouter | None = None,
    max_song_bytes: int | None = None,
    meeting_asr_router: StreamingAsrRouter | None = None,
    meeting_agent_providers: dict[str, AgentSlideProvider] | None = None,
    meeting_coalescer_config: CoalescerConfig | None = None,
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

    resolved_asr = asr_router if asr_router is not None else AsrRouter()
    resolved_voice_asr = (
        voice_asr_provider
        if voice_asr_provider is not None
        else resolve_default_voice_asr_provider(
            default_provider=resolved_provider,
            asr_router=resolved_asr,
        )
    )
    voice_service = VoiceService(bundle.voice_repo)
    ingest_service = AudioIngestService(
        bundle.voice_repo,
        bundle.blob_store,
        voice_service,
        auto_asr_provider=resolved_voice_asr,
    )
    publisher = VoicePublisher(bundle.voice_repo, bundle.blob_store, voice_service)
    resolved_inference_router = (
        inference_router
        if inference_router is not None
        else InferenceRouter(default_provider=resolved_provider)
    )

    synthesis_service = SynthesisFacade(
        bundle.voice_repo,
        bundle.job_repo,
        bundle.blob_store,
        training_repo=bundle.training_repo,
        router=resolved_inference_router,
    )

    resolved_training_router = (
        training_router
        if training_router is not None
        else TrainingRouter(default_provider=resolved_provider)
    )
    checkpoint_service = CheckpointRegistryService(
        voice_repo=bundle.voice_repo,
        training_repo=bundle.training_repo,
        blob_store=bundle.blob_store,
    )
    training_monitor = TrainingJobMonitor(
        job_repo=bundle.job_repo,
        training_router=resolved_training_router,
        checkpoint_service=checkpoint_service,
        event_bus=event_bus,
        poll_interval_sec=training_poll_interval_sec,
        heartbeat_timeout_sec=training_heartbeat_timeout_sec,
    )
    training_facade = TrainingFacade(
        voice_repo=bundle.voice_repo,
        job_repo=bundle.job_repo,
        training_repo=bundle.training_repo,
        blob_store=bundle.blob_store,
        training_router=resolved_training_router,
        monitor=training_monitor,
    )

    corpus_importer = LongAudioImporter(
        bundle.blob_store,
        max_import_bytes=max_import_bytes,
        min_duration_sec=min_import_duration_sec,
        max_duration_sec=max_import_duration_sec,
    )
    corpus_slicer = VadSpeechSlicer(backend=speech_slicer)
    corpus_scorer = CorpusClipScorer()
    corpus_pipeline = CorpusPrepFacade(
        voice_repo=bundle.voice_repo,
        job_repo=bundle.job_repo,
        training_repo=bundle.training_repo,
        blob_store=bundle.blob_store,
        importer=corpus_importer,
        slicer=corpus_slicer,
        scorer=corpus_scorer,
        asr_router=resolved_asr,
        event_bus=event_bus,
    )
    corpus_exporter = CorpusSnapshotExporter(
        voice_repo=bundle.voice_repo,
        training_repo=bundle.training_repo,
        blob_store=bundle.blob_store,
        min_duration_sec=min_snapshot_duration_sec,
    )

    resolved_separator_router = (
        separator_router
        if separator_router is not None
        else SeparatorRouter(default_provider=resolved_provider)
    )
    resolved_svc_router = (
        svc_router
        if svc_router is not None
        else SingingProviderRouter(default_provider=resolved_provider)
    )
    resolved_composer_router = (
        composer_router
        if composer_router is not None
        else ComposerRouter(default_provider=resolved_provider)
    )
    singing_validator = SingingRequestValidator(
        voice_repo=bundle.voice_repo,
        blob_store=bundle.blob_store,
        training_repo=bundle.training_repo,
        max_song_bytes=max_song_bytes,
    )
    pitch_aligner = VocalPitchAligner()
    singing_svc_facade = SingingConversionFacade(
        router=resolved_svc_router,
        mixer=StemRemixMaster(),
    )
    singing_cover_facade = SingingCoverFacade(
        validator=singing_validator,
        separator_router=resolved_separator_router,
        pitch_aligner=pitch_aligner,
        svc_facade=singing_svc_facade,
        job_repo=bundle.job_repo,
        singing_repo=bundle.singing_repo,
        blob_store=bundle.blob_store,
        event_bus=event_bus,
    )
    lyrics_validator = LyricsPromptValidator(
        voice_repo=bundle.voice_repo,
        blob_store=bundle.blob_store,
        training_repo=bundle.training_repo,
        singing_validator=singing_validator,
    )
    song_swap_bridge = SongVoiceSwapBridge(
        separator_router=resolved_separator_router,
        pitch_aligner=pitch_aligner,
        svc_facade=singing_svc_facade,
        blob_store=bundle.blob_store,
    )
    singing_song_facade = SongGenerationFacade(
        lyrics_validator=lyrics_validator,
        composer_router=resolved_composer_router,
        swap_bridge=song_swap_bridge,
        job_repo=bundle.job_repo,
        singing_repo=bundle.singing_repo,
        blob_store=bundle.blob_store,
        event_bus=event_bus,
    )

    resolved_meeting_asr = (
        meeting_asr_router if meeting_asr_router is not None else StreamingAsrRouter()
    )
    meeting_orchestrator = MeetingOrchestratorFacade(
        meeting_repo=bundle.meeting_repo,
        blob_store=bundle.blob_store,
        asr_router=resolved_meeting_asr,
        agent_providers=meeting_agent_providers,
        coalescer_config=meeting_coalescer_config,
    )

    mcp_server, mcp_http_app = create_mcp_server(
        voice_service=voice_service,
        synthesis_service=synthesis_service,
        voice_repo=bundle.voice_repo,
        job_repo=bundle.job_repo,
        default_tenant=default_tenant,
        streamable_http_path="/mcp",
        singing_cover_facade=singing_cover_facade,
        singing_song_facade=singing_song_facade,
        blob_store=bundle.blob_store,
    )

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        await bundle.voice_repo.initialize()
        await bundle.job_repo.initialize()
        await bundle.training_repo.initialize()
        await bundle.singing_repo.initialize()
        await bundle.meeting_repo.initialize()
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
    fastapi_app.state.inference_router = resolved_inference_router
    fastapi_app.state.corpus_pipeline = corpus_pipeline
    fastapi_app.state.corpus_exporter = corpus_exporter
    fastapi_app.state.training_router = resolved_training_router
    fastapi_app.state.checkpoint_service = checkpoint_service
    fastapi_app.state.training_monitor = training_monitor
    fastapi_app.state.training_facade = training_facade
    fastapi_app.state.singing_cover_facade = singing_cover_facade
    fastapi_app.state.singing_song_facade = singing_song_facade
    fastapi_app.state.meeting_orchestrator = meeting_orchestrator

    if resolved_origins:
        fastapi_app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=[
                "Mcp-Session-Id",
                "X-Blob-SHA256",
                "X-Job-Id",
                "X-Audio-SHA256",
                "X-Audio-Duration",
            ],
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
            warmup = await resolved_inference_router.warmup()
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
        create_corpus_router(
            voice_repo=bundle.voice_repo,
            job_repo=bundle.job_repo,
            training_repo=bundle.training_repo,
            blob_store=bundle.blob_store,
            pipeline=corpus_pipeline,
            exporter=corpus_exporter,
            event_bus=event_bus,
            default_tenant=default_tenant,
            dependencies=[Depends(verify_bearer_token)],
        )
    )
    fastapi_app.include_router(
        create_training_router(
            training_facade=training_facade,
            checkpoint_service=checkpoint_service,
            default_tenant=default_tenant,
            dependencies=[Depends(verify_bearer_token)],
        )
    )
    fastapi_app.include_router(
        create_singing_router(
            cover_facade=singing_cover_facade,
            song_facade=singing_song_facade,
            default_tenant=default_tenant,
            dependencies=[Depends(verify_bearer_token)],
        )
    )
    fastapi_app.include_router(
        create_meeting_router(
            orchestrator=meeting_orchestrator,
            default_tenant=default_tenant,
            dependencies=[Depends(verify_bearer_token)],
        )
    )
    fastapi_app.include_router(
        create_rest_router(
            synthesis_service=synthesis_service,
            inference_router=resolved_inference_router,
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
