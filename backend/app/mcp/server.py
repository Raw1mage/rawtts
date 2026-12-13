"""A42 Streamable-HTTP MCP tool server returning signed audio URLs without Base64 bloat."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from app.errors import ErrorCode, RawTTSError
from app.mcp.singing_tools import register_singing_mcp_tools
from app.models import ProviderName, VoiceStatus
from app.storage import JobRepository, VoiceRepository
from app.synthesis.deck_batch import SlideInput
from app.synthesis.service import SynthesisFacade
from app.voices.service import VoiceService

mcp_app = MCPServer(
    name="RawTTS",
    instructions=(
        "RawTTS Taiwanese Mandarin voice cloning and synthesis MCP server. "
        "Call tts_list_voices first to discover published voice_id values and optional "
        "style sample_id choices, then call tts_synthesize or tts_synthesize_deck. "
        "All audio outputs are returned as signed download URLs with SHA-256 and duration "
        "metadata; raw Base64 audio is never returned."
    ),
)


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def register_mcp_tools(
    server: MCPServer,
    *,
    voice_service: VoiceService,
    synthesis_service: SynthesisFacade,
    voice_repo: VoiceRepository,
    job_repo: JobRepository,
    default_tenant: str = "default",
) -> None:
    """Register the 5 canonical Phase 1 MCP tools onto an MCPServer instance."""

    @server.tool(
        name="tts_list_voices",
        description=(
            "List voices available for synthesis (defaults to 'PUBLISHED'; pass status='ALL' "
            "or a specific VoiceStatus such as 'PREVIEW_READY' or 'DRAFT' to inspect others), "
            "including recorded style samples."
        ),
    )
    async def tts_list_voices(
        tenant_id: str | None = None,
        status: str | None = "PUBLISHED",
    ) -> dict[str, Any]:
        resolved_tenant = (tenant_id or default_tenant).strip() or default_tenant
        clean_status = _clean_optional_str(status)
        if clean_status is None:
            parsed_status: VoiceStatus | None = VoiceStatus.PUBLISHED
        elif clean_status.upper() == "ALL":
            parsed_status = None
        else:
            parsed_status = VoiceStatus(clean_status.upper())
        voices = await voice_repo.list_voices(tenant_id=resolved_tenant, status=parsed_status)
        voice_payloads: list[dict[str, Any]] = []
        for v in voices:
            samples = await voice_repo.list_samples(resolved_tenant, v.voice_id)
            voice_payloads.append(
                {
                    "voice_id": v.voice_id,
                    "display_name": v.display_name,
                    "status": v.status.value,
                    "language_tags": [tag.value for tag in v.language_tags],
                    "style_tags": v.style_tags,
                    "default_speed": v.default_speed,
                    "release_version": v.release_version,
                    "samples": [
                        {
                            "sample_id": s.sample_id,
                            "prompt_id": s.prompt_id,
                            "style_tag": s.style_tag,
                            "title": s.title,
                            "duration_sec": round(s.duration_sec, 3),
                            "is_primary": s.is_primary,
                        }
                        for s in samples
                    ],
                }
            )
        return {
            "tenant_id": resolved_tenant,
            "count": len(voice_payloads),
            "voices": voice_payloads,
        }

    @server.tool(
        name="tts_synthesize",
        description=(
            "Synthesize Taiwanese Mandarin / code-switched speech using a published voice_id "
            "(and optional style sample_id from tts_list_voices) and return a signed WAV "
            "download URL with duration, sample rate, and SHA-256 metadata."
        ),
    )
    async def tts_synthesize(
        voice_id: str,
        text: str,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        speed: float | None = None,
        provider: str | None = None,
        engine: str | None = None,
        dict_overrides: dict[str, str] | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_tenant = (tenant_id or default_tenant).strip() or default_tenant
        clean_provider = _clean_optional_str(provider)
        resolved_provider = ProviderName(clean_provider) if clean_provider else None
        clean_sample_id = _clean_optional_str(sample_id)
        clean_checkpoint_id = _clean_optional_str(checkpoint_id)
        clean_engine = _clean_optional_str(engine)
        quality_params = {"engine": clean_engine} if clean_engine else None
        result = await synthesis_service.synthesize_single(
            voice_id,
            resolved_tenant,
            text,
            sample_id=clean_sample_id,
            checkpoint_id=clean_checkpoint_id,
            speed=speed,
            dict_overrides=dict_overrides,
            provider=resolved_provider,
            quality_params=quality_params,
            preview=False,
        )
        job = result.job
        payload: dict[str, Any] = {
            "job_id": job.job_id,
            "status": job.status.value,
            "outcome": result.outcome.value,
            "voice_id": job.voice_id,
            "provider": job.provider.value,
            "audio_url": result.audio_url,
            "duration_sec": result.duration_sec,
            "sample_rate": result.sample_rate,
            "sha256": result.sha256,
        }
        if result.sample_id:
            payload["sample_id"] = result.sample_id
        if result.checkpoint_id:
            payload["checkpoint_id"] = result.checkpoint_id
        return payload

    @server.tool(
        name="tts_synthesize_deck",
        description=(
            "Synthesize slide narration in parallel using a published voice_id (and optional "
            "style sample_id) and return signed .zip archive, .srt subtitle, and audio URLs."
        ),
    )
    async def tts_synthesize_deck(
        voice_id: str,
        slides: list[dict[str, Any]],
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        speed: float | None = None,
        provider: str | None = None,
        engine: str | None = None,
        dict_overrides: dict[str, str] | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_tenant = (tenant_id or default_tenant).strip() or default_tenant
        clean_provider = _clean_optional_str(provider)
        resolved_provider = ProviderName(clean_provider) if clean_provider else None
        clean_sample_id = _clean_optional_str(sample_id)
        clean_checkpoint_id = _clean_optional_str(checkpoint_id)
        clean_engine = _clean_optional_str(engine)
        quality_params = {"engine": clean_engine} if clean_engine else None
        slide_inputs = [
            SlideInput(
                slide_id=str(item["slide_id"]),
                text=str(item["text"]),
                pause_after_ms=int(item.get("pause_after_ms", 400)),
            )
            for item in slides
        ]
        result = await synthesis_service.synthesize_deck(
            voice_id,
            resolved_tenant,
            slide_inputs,
            sample_id=clean_sample_id,
            checkpoint_id=clean_checkpoint_id,
            speed=speed,
            dict_overrides=dict_overrides,
            provider=resolved_provider,
            quality_params=quality_params,
        )
        job = result.job
        payload: dict[str, Any] = {
            "job_id": job.job_id,
            "status": job.status.value,
            "outcome": result.outcome.value,
            "voice_id": job.voice_id,
            "provider": job.provider.value,
            "archive_url": job.archive_url,
            "total_duration_sec": round(
                sum(item.duration_sec for item in job.items), 3
            ),
            "slide_count": len(job.items),
            "items": [
                {
                    "slide_id": item.item_id,
                    "audio_url": item.audio_url,
                    "srt_url": item.srt_url,
                    "duration_sec": item.duration_sec,
                    "sample_rate": item.sample_rate,
                    "sha256": item.sha256,
                }
                for item in job.items
            ],
        }
        if result.sample_id:
            payload["sample_id"] = result.sample_id
        if result.checkpoint_id:
            payload["checkpoint_id"] = result.checkpoint_id
        return payload

    @server.tool(
        name="tts_job_status",
        description="Check status, progress, and signed result URLs for a synthesis job.",
    )
    async def tts_job_status(
        job_id: str,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_tenant = (tenant_id or default_tenant).strip() or default_tenant
        job = await job_repo.get_job(job_id, tenant_id=resolved_tenant)
        if job is None:
            raise RawTTSError(
                ErrorCode.JOB_NOT_FOUND,
                f"Job '{job_id}' not found.",
                http_status=404,
            )
        return {
            "job_id": job.job_id,
            "tenant_id": job.tenant_id,
            "kind": job.kind.value,
            "status": job.status.value,
            "provider": job.provider.value,
            "voice_id": job.voice_id,
            "progress_seq": job.progress_seq,
            "completed_items": job.completed_items,
            "total_items": job.total_items,
            "archive_url": job.archive_url,
            "error_code": job.error_code,
            "error_message": job.error_message,
            "items": [
                {
                    "item_id": item.item_id,
                    "audio_url": item.audio_url,
                    "srt_url": item.srt_url,
                    "duration_sec": item.duration_sec,
                    "sha256": item.sha256,
                }
                for item in job.items
            ],
        }

    @server.tool(
        name="tts_pronunciation_dict",
        description="Read or update per-voice Taiwanese Mandarin pronunciation overrides.",
    )
    async def tts_pronunciation_dict(
        voice_id: str,
        updates: dict[str, str] | None = None,
        replace: bool = False,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_tenant = (tenant_id or default_tenant).strip() or default_tenant
        if updates is not None:
            voice = await voice_service.update_pronunciation_dict(
                voice_id,
                resolved_tenant,
                updates,
                replace=replace,
            )
        else:
            voice = await voice_service.get_voice(voice_id, resolved_tenant)
        return {
            "voice_id": voice.voice_id,
            "status": voice.status.value,
            "release_version": voice.release_version,
            "pronunciation_dict": voice.pronunciation_dict,
        }


def create_mcp_server(
    *,
    voice_service: VoiceService,
    synthesis_service: SynthesisFacade,
    voice_repo: VoiceRepository,
    job_repo: JobRepository,
    default_tenant: str = "default",
    streamable_http_path: str = "/mcp",
    singing_cover_facade: Any | None = None,
    singing_song_facade: Any | None = None,
    blob_store: Any | None = None,
) -> tuple[MCPServer, Starlette]:
    """Create a fresh MCPServer instance with tools registered and return its HTTP sub-app."""
    server = MCPServer(
        name="RawTTS",
        instructions=mcp_app.instructions,
    )
    register_mcp_tools(
        server,
        voice_service=voice_service,
        synthesis_service=synthesis_service,
        voice_repo=voice_repo,
        job_repo=job_repo,
        default_tenant=default_tenant,
    )
    if singing_cover_facade is not None and blob_store is not None:
        register_singing_mcp_tools(
            server,
            cover_facade=singing_cover_facade,
            song_facade=singing_song_facade,
            blob_store=blob_store,
            default_tenant=default_tenant,
        )
    http_app = server.streamable_http_app(
        streamable_http_path=streamable_http_path,
        json_response=True,
        stateless_http=False,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return server, http_app
