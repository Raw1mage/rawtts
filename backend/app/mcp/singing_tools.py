"""Zero-Base64 MCP tool registrations for Phase 3A & 3B singing synthesis (A42 leaf)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from mcp.server.mcpserver import MCPServer

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.singing.cover_service import SingingCoverFacade
from app.singing.song_service import SongGenerationFacade
from app.singing.validator import DEFAULT_MAX_SONG_BYTES, validate_source_audio_url
from app.storage.blob_store import BlobStore


def _clean_opt(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _parse_provider(provider: str | None) -> ProviderName | None:
    clean = _clean_opt(provider)
    if not clean:
        return None
    try:
        return ProviderName(clean)
    except ValueError as exc:
        raise RawTTSError(
            ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
            f"Unsupported singing provider '{clean}'",
            outcome=OutcomeClass.NOT_RUN,
        ) from exc


def _extract_blob_token(path_str: str) -> str | None:
    """Extract signed blob token from /blobs/{token} or /rawtts/blobs/{token}."""
    parts = [p for p in path_str.split("/") if p]
    if len(parts) >= 2 and parts[-2] == "blobs":
        return parts[-1]
    return None


async def _fetch_source_audio(
    source_audio_url: str,
    *,
    blob_store: BlobStore,
    max_bytes: int = DEFAULT_MAX_SONG_BYTES,
) -> tuple[bytes, str, str]:
    """Resolve source_audio_url safely (anti-SSRF + 100 MiB cap + zero redirects)."""
    safe_url = validate_source_audio_url(source_audio_url)
    parsed = urlparse(safe_url)
    token = _extract_blob_token(parsed.path)
    if safe_url.startswith("/") and token:
        blob_key = blob_store.verify_token(token)
        raw_bytes, meta = await blob_store.get_blob(blob_key)
        if len(raw_bytes) > max_bytes:
            raise RawTTSError(
                ErrorCode.SINGING_FILE_TOO_LARGE,
                f"Source blob ({len(raw_bytes)} bytes) exceeds {max_bytes} bytes cap",
                outcome=OutcomeClass.NOT_RUN,
            )
        filename = Path(blob_key).name or "song.wav"
        return raw_bytes, filename, meta.content_type or "audio/wav"

    if safe_url.startswith("/"):
        raise RawTTSError(
            ErrorCode.SINGING_URL_SECURITY_VIOLATION,
            f"Relative source_audio_url must target a signed /blobs/{{token}} path: {safe_url!r}",
            outcome=OutcomeClass.NOT_RUN,
        )

    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            async with client.stream("GET", safe_url) as resp:
                if resp.status_code >= 400:
                    raise RawTTSError(
                        ErrorCode.SINGING_UNSUPPORTED_MEDIA,
                        f"Failed to download source_audio_url (HTTP {resp.status_code})",
                        outcome=OutcomeClass.NOT_RUN,
                    )
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise RawTTSError(
                            ErrorCode.SINGING_FILE_TOO_LARGE,
                            f"Downloaded source_audio_url exceeds {max_bytes} bytes cap",
                            outcome=OutcomeClass.NOT_RUN,
                        )
                    chunks.append(chunk)
                ctype = resp.headers.get("content-type", "audio/wav").split(";", 1)[0].strip()
                filename = Path(parsed.path).name or "song.wav"
                return b"".join(chunks), filename, ctype
    except httpx.HTTPError as exc:
        raise RawTTSError(
            ErrorCode.SINGING_UNSUPPORTED_MEDIA,
            f"Unable to fetch source_audio_url: {exc}",
            outcome=OutcomeClass.NOT_RUN,
        ) from exc


def register_singing_mcp_tools(
    server: MCPServer,
    *,
    cover_facade: SingingCoverFacade,
    blob_store: BlobStore,
    song_facade: SongGenerationFacade | None = None,
    default_tenant: str = "default",
) -> None:
    """Register zero-Base64 Phase 3A & 3B singing MCP tools onto MCPServer."""

    @server.tool(
        name="tts_sing_cover",
        description=(
            "Synthesize a Zero-Shot AI singing cover using a consented RawTTS voice_id and "
            "an authorized source_audio_url (signed /blobs/{token} or allowlisted https URL). "
            "Returns signed /blobs/{token} URLs (mix_url, vocals_url, instrumental_url) with "
            "SHA-256, sample_rate, and duration_sec — never raw Base64 audio."
        ),
    )
    async def tts_sing_cover(
        voice_id: str,
        source_audio_url: str,
        pitch_shift_mode: str = "auto",
        semi_tone_shift: int = 0,
        vocal_gain_db: float = 0.0,
        instrumental_gain_db: float = 0.0,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        provider: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        resolved_tenant = (tenant_id or default_tenant).strip() or default_tenant
        resolved_provider = _parse_provider(provider)
        raw_bytes, filename, mime_type = await _fetch_source_audio(
            source_audio_url, blob_store=blob_store
        )
        singing_job, _synth = await cover_facade.submit_cover(
            tenant_id=resolved_tenant,
            voice_id=voice_id,
            filename=filename,
            content_type=mime_type,
            raw_bytes=raw_bytes,
            sample_id=_clean_opt(sample_id),
            checkpoint_id=_clean_opt(checkpoint_id),
            pitch_shift_mode=pitch_shift_mode,
            semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db,
            instrumental_gain_db=instrumental_gain_db,
            provider=resolved_provider,
        )
        await cover_facade.await_job(singing_job.singing_job_id, timeout_sec=180.0)
        return await cover_facade.get_signed_envelope(resolved_tenant, singing_job.singing_job_id)

    if song_facade is not None:

        @server.tool(
            name="tts_compose_song",
            description=(
                "Compose an original zh-TW/EN song from lyrics and style_prompt (mode='voice_cloned' "
                "or 'base_only') using ACE-Step-1.5 and optional two-stage voice swap. Returns signed "
                "/blobs/{token} URLs (mix_url, vocals_url, instrumental_url, base_song_url) with "
                "SHA-256, sample_rate, and duration_sec — never raw Base64 audio."
            ),
        )
        async def tts_compose_song(
            voice_id: str,
            lyrics: str,
            style_prompt: str,
            duration_sec: int = 90,
            mode: str = "voice_cloned",
            composer_tier: str = "2b-turbo",
            language: str = "zh-TW",
            pitch_shift_mode: str = "auto",
            semi_tone_shift: int = 0,
            vocal_gain_db: float = 0.0,
            instrumental_gain_db: float = 0.0,
            seed: int | None = None,
            sample_id: str | None = None,
            checkpoint_id: str | None = None,
            provider: str | None = None,
            tenant_id: str | None = None,
        ) -> dict[str, Any]:
            resolved_tenant = (tenant_id or default_tenant).strip() or default_tenant
            resolved_provider = _parse_provider(provider)
            singing_job, _synth = await song_facade.submit_song(
                tenant_id=resolved_tenant,
                voice_id=voice_id,
                lyrics=lyrics,
                style_prompt=style_prompt,
                language=language,
                duration_sec=duration_sec,
                mode=mode,
                composer_tier=composer_tier,
                seed=seed,
                sample_id=_clean_opt(sample_id),
                checkpoint_id=_clean_opt(checkpoint_id),
                pitch_shift_mode=pitch_shift_mode,
                semi_tone_shift=semi_tone_shift,
                vocal_gain_db=vocal_gain_db,
                instrumental_gain_db=instrumental_gain_db,
                provider=resolved_provider,
            )
            await song_facade.await_job(singing_job.singing_job_id, timeout_sec=180.0)
            return await song_facade.get_signed_envelope(resolved_tenant, singing_job.singing_job_id)
