"""Best-effort auto-ASR helper for short voice reference uploads (A12 leaf)."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from pathlib import Path

from app.corpus.asr import (
    ZH_TW_INITIAL_PROMPT,
    AsrProvider,
    AsrRouter,
    FasterWhisperAsrProvider,
)
from app.models import ProviderName

logger = logging.getLogger(__name__)

DEFAULT_VOICE_ASR_TIMEOUT_SEC = 30.0
_FALSY_FLAGS = frozenset({"0", "false", "off", "disabled", "none", "no"})
_TRUTHY_FLAGS = frozenset({"1", "true", "on", "enabled", "yes"})


def _create_asr_scratch_file() -> Path:
    """Create a 0700 scratch WAV path under $XDG_CACHE_HOME/scratch/rawtts-voice-asr/ (zero /tmp)."""
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    cache_root = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    scratch_dir = cache_root / "scratch" / "rawtts-voice-asr"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(scratch_dir, 0o700)
    except OSError:
        pass
    return scratch_dir / f"ref_{secrets.token_hex(8)}.wav"


def resolve_default_voice_asr_provider(
    *,
    default_provider: ProviderName | None = None,
    asr_router: AsrRouter | None = None,
) -> AsrProvider | None:
    """Resolve optional default faster-whisper provider while staying offline-safe in tests/mock mode."""
    auto_flag = os.environ.get("RAWTTS_VOICE_AUTO_ASR", "").strip().lower()
    if auto_flag in _FALSY_FLAGS:
        return None
    force_enabled = auto_flag in _TRUTHY_FLAGS

    asr_env = os.environ.get("RAWTTS_ASR_PROVIDER", "").strip().lower()
    if asr_env in (_FALSY_FLAGS | {"mock"}):
        return None

    if not force_enabled:
        if default_provider == ProviderName.MOCK:
            return None
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return None

    if asr_router is not None:
        try:
            provider_key = asr_env or asr_router.default_provider
            if provider_key == "mock":
                return None
            return asr_router.resolve(provider_key)
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Failed to resolve default voice auto-ASR from AsrRouter: %s", exc)
            return None

    return FasterWhisperAsrProvider()


def _resolve_timeout_sec(timeout_sec: float | None) -> float:
    if timeout_sec is not None and timeout_sec > 0:
        return float(timeout_sec)
    raw = os.environ.get("RAWTTS_VOICE_ASR_TIMEOUT_SEC", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_VOICE_ASR_TIMEOUT_SEC


async def auto_transcribe_wav_bytes(
    wav_bytes: bytes,
    *,
    asr_provider: AsrProvider | None,
    timeout_sec: float | None = None,
) -> tuple[str, bool]:
    """Best-effort non-blocking ASR backfill on normalized WAV bytes. Never raises."""
    if asr_provider is None or not wav_bytes:
        return "", False

    bounded_timeout = _resolve_timeout_sec(timeout_sec)
    wav_path: Path | None = None
    try:
        wav_path = _create_asr_scratch_file()
        wav_path.write_bytes(wav_bytes)
        result = await asyncio.wait_for(
            asr_provider.transcribe_clip(
                wav_path,
                initial_prompt=ZH_TW_INITIAL_PROMPT,
                enable_diarization=False,
            ),
            timeout=bounded_timeout,
        )
        transcript = (result.transcript or "").strip()
        if transcript:
            return transcript, True
        return "", False
    except asyncio.TimeoutError:
        logger.warning(
            "Best-effort voice auto-ASR timed out after %.1fs (provider=%s); continuing with empty transcript",
            bounded_timeout,
            getattr(asr_provider, "name", "unknown"),
        )
        return "", False
    except Exception as exc:
        logger.warning(
            "Best-effort voice auto-ASR failed (provider=%s): %s; continuing with empty transcript",
            getattr(asr_provider, "name", "unknown"),
            exc,
        )
        return "", False
    finally:
        if wav_path is not None:
            try:
                wav_path.unlink(missing_ok=True)
            except OSError:
                pass
