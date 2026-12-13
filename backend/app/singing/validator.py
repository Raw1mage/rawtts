"""Song upload validation, spoken-consent hard gate, and voice prompt/checkpoint resolution (A11 leaf)."""

from __future__ import annotations

import io
import ipaddress
import os
import re
import wave
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import VoiceProfile
from app.storage.blob_store import BlobStore
from app.storage.repository import VoiceRepository
from app.storage.training_repo import TrainingRepository

DEFAULT_MAX_SONG_BYTES = 100 * 1024 * 1024  # 100 MiB explicit cap
DEFAULT_MAX_SONG_DURATION_SEC = 600.0
CHECKPOINT_ID_PATTERN = re.compile(r"^ckpt_[a-z0-9]{8,32}$")

ALLOWED_SONG_MIME_TO_EXT: dict[str, str] = {
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav",
    "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
    "audio/flac": ".flac", "audio/x-flac": ".flac", "audio/ogg": ".ogg",
}
ALLOWED_SONG_EXT_TO_MIME: dict[str, str] = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/x-m4a",
    ".flac": "audio/flac", ".ogg": "audio/ogg",
}
_BLOCKED_SSRF_HOSTS = frozenset({
    "169.254.169.254", "metadata.google.internal", "metadata.goog",
    "metadata", "localhost", "localhost.localdomain", "0.0.0.0",
})


@dataclass(frozen=True, slots=True)
class ValidatedSingingInput:
    """Preflight-verified singing cover input ready for BlobStore & GPU dispatch."""

    voice: VoiceProfile
    mime_type: str
    ext: str
    size_bytes: int
    duration_sec: float | None
    reference_audio_key: str
    reference_sample_id: str | None
    checkpoint_id: str | None
    checkpoint_engine: str | None
    pitch_shift_mode: str
    semi_tone_shift: int
    vocal_gain_db: float
    instrumental_gain_db: float


def _reject(code: ErrorCode, msg: str, *, http_status: int | None = None) -> RawTTSError:
    return RawTTSError(code, msg, http_status=http_status, outcome=OutcomeClass.NOT_RUN)


def validate_source_audio_url(url: str, *, allowed_hosts: set[str] | None = None) -> str:
    """Enforce anti-SSRF rules on MCP source_audio_url (same-origin /blobs/ or allowlisted http/https)."""
    clean = (url or "").strip()
    if not clean:
        raise _reject(ErrorCode.SINGING_URL_SECURITY_VIOLATION, "source_audio_url must not be empty")
    if clean.startswith("/") and not clean.startswith("//"):
        if ".." in clean or "\\" in clean:
            raise _reject(ErrorCode.SINGING_URL_SECURITY_VIOLATION, f"Forbidden traversal in source_audio_url: {clean!r}")
        return clean

    parsed = urlparse(clean)
    if parsed.scheme.lower() not in ("http", "https"):
        raise _reject(ErrorCode.SINGING_URL_SECURITY_VIOLATION, f"Unsupported scheme '{parsed.scheme}'; only http/https allowed")
    if parsed.username or parsed.password or not parsed.hostname:
        raise _reject(ErrorCode.SINGING_URL_SECURITY_VIOLATION, f"Malformed source_audio_url authority: {clean!r}")

    host = parsed.hostname.lower()
    allow = {h.strip().lower() for h in os.environ.get("RAWTTS_SINGING_URL_ALLOWLIST", "").split(",") if h.strip()}
    pub_host = urlparse(os.environ.get("RAWTTS_PUBLIC_BASE_URL", "").strip()).hostname
    if pub_host:
        allow.add(pub_host.lower())
    if allowed_hosts:
        allow.update(h.strip().lower() for h in allowed_hosts if h.strip())

    if host in _BLOCKED_SSRF_HOSTS and host not in allow:
        raise _reject(ErrorCode.SINGING_URL_SECURITY_VIOLATION, f"Blocked internal/metadata host: {host}")
    try:
        ip = ipaddress.ip_address(host)
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved) and host not in allow:
            raise _reject(ErrorCode.SINGING_URL_SECURITY_VIOLATION, f"Blocked non-public IP in source_audio_url: {host}")
    except ValueError:
        pass
    if allow and host not in allow:
        raise _reject(ErrorCode.SINGING_URL_SECURITY_VIOLATION, f"source_audio_url host '{host}' not in allowlist")
    return clean


def _quick_wav_duration_sec(raw_bytes: bytes) -> float | None:
    if len(raw_bytes) < 44 or raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WAVE":
        return None
    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            rate = wf.getframerate()
            return (wf.getnframes() / float(rate)) if rate > 0 else None
    except wave.Error:
        return None


class SingingRequestValidator:
    """Enforces consent, media bounds, pitch/gain ranges, and voice reference checks (A11)."""

    def __init__(
        self,
        *,
        voice_repo: VoiceRepository,
        blob_store: BlobStore,
        training_repo: TrainingRepository | None = None,
        max_song_bytes: int | None = None,
        max_song_duration_sec: float | None = None,
    ) -> None:
        self._voices = voice_repo
        self._blobs = blob_store
        self._training = training_repo
        self._max_song_bytes = (
            max_song_bytes if max_song_bytes is not None
            else int(os.environ.get("RAWTTS_MAX_SONG_BYTES", str(DEFAULT_MAX_SONG_BYTES)))
        )
        self._max_song_duration_sec = (
            max_song_duration_sec if max_song_duration_sec is not None
            else float(os.environ.get("RAWTTS_MAX_SONG_DURATION_SEC", str(DEFAULT_MAX_SONG_DURATION_SEC)))
        )

    def validate_mix_and_pitch(
        self, *, pitch_shift_mode: str, semi_tone_shift: int, vocal_gain_db: float, instrumental_gain_db: float
    ) -> None:
        if pitch_shift_mode not in ("auto", "manual"):
            raise _reject(ErrorCode.INVALID_PITCH_SHIFT, f"pitch_shift_mode must be 'auto' or 'manual', got {pitch_shift_mode!r}")
        if not (-12 <= semi_tone_shift <= 12):
            raise _reject(ErrorCode.INVALID_PITCH_SHIFT, f"semi_tone_shift must be within [-12, +12], got {semi_tone_shift}")
        if not (-12.0 <= vocal_gain_db <= 12.0):
            raise _reject(ErrorCode.INVALID_PITCH_SHIFT, f"vocal_gain_db must be within [-12.0, +12.0], got {vocal_gain_db}")
        if not (-18.0 <= instrumental_gain_db <= 6.0):
            raise _reject(ErrorCode.INVALID_PITCH_SHIFT, f"instrumental_gain_db must be within [-18.0, +6.0], got {instrumental_gain_db}")

    def validate_media_upload(
        self, *, filename: str, content_type: str | None, size_bytes: int, raw_bytes: bytes | None = None
    ) -> tuple[str, str, float | None]:
        if size_bytes <= 0:
            raise _reject(ErrorCode.SINGING_UNSUPPORTED_MEDIA, "Uploaded song audio is empty")
        if size_bytes > self._max_song_bytes:
            raise _reject(ErrorCode.SINGING_FILE_TOO_LARGE, f"Song upload ({size_bytes} bytes) exceeds cap ({self._max_song_bytes} bytes)")
        norm_mime = (content_type or "").split(";", 1)[0].strip().lower()
        suffix = Path(filename or "").suffix.lower()
        if norm_mime in ALLOWED_SONG_MIME_TO_EXT:
            mime, ext = norm_mime, ALLOWED_SONG_MIME_TO_EXT[norm_mime]
        elif norm_mime in ("", "application/octet-stream") and suffix in ALLOWED_SONG_EXT_TO_MIME:
            mime, ext = ALLOWED_SONG_EXT_TO_MIME[suffix], suffix
        else:
            raise _reject(ErrorCode.SINGING_UNSUPPORTED_MEDIA, f"Unsupported song media type '{content_type}' / extension '{suffix}'")
        dur = _quick_wav_duration_sec(raw_bytes) if raw_bytes is not None else None
        if dur is not None and dur > self._max_song_duration_sec:
            raise _reject(ErrorCode.SINGING_DURATION_OUT_OF_RANGE, f"Song duration {dur:.1f}s exceeds limit ({self._max_song_duration_sec:.0f}s)")
        return mime, ext, dur

    async def validate_cover(
        self,
        *,
        tenant_id: str,
        voice_id: str,
        filename: str,
        content_type: str | None,
        raw_bytes: bytes,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        pitch_shift_mode: str = "auto",
        semi_tone_shift: int = 0,
        vocal_gain_db: float = 0.0,
        instrumental_gain_db: float = 0.0,
    ) -> ValidatedSingingInput:
        """Run all preflight gates before creating any DB job row or invoking GPU."""
        self.validate_mix_and_pitch(
            pitch_shift_mode=pitch_shift_mode, semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db, instrumental_gain_db=instrumental_gain_db,
        )
        mime_type, ext, dur = self.validate_media_upload(
            filename=filename, content_type=content_type, size_bytes=len(raw_bytes), raw_bytes=raw_bytes
        )
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise _reject(ErrorCode.VOICE_NOT_FOUND, f"Voice not found: {voice_id}")
        if voice.consent_verified_at is None:
            raise _reject(ErrorCode.CONSENT_MISSING, f"Voice '{voice_id}' lacks verified spoken consent")

        ckpt_id, ckpt_engine = await self._resolve_checkpoint(tenant_id, voice_id, checkpoint_id)
        ref_key, ref_sample_id = await self._resolve_voice_reference(tenant_id, voice, sample_id)
        return ValidatedSingingInput(
            voice=voice, mime_type=mime_type, ext=ext, size_bytes=len(raw_bytes), duration_sec=dur,
            reference_audio_key=ref_key, reference_sample_id=ref_sample_id,
            checkpoint_id=ckpt_id, checkpoint_engine=ckpt_engine,
            pitch_shift_mode=pitch_shift_mode, semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db, instrumental_gain_db=instrumental_gain_db,
        )

    async def _resolve_checkpoint(self, tenant_id: str, voice_id: str, checkpoint_id: str | None) -> tuple[str | None, str | None]:
        if not checkpoint_id or not checkpoint_id.strip():
            return None, None
        clean = checkpoint_id.strip()
        if not CHECKPOINT_ID_PATTERN.match(clean):
            raise _reject(ErrorCode.CHECKPOINT_NOT_FOUND, f"Invalid checkpoint_id format: {clean!r}", http_status=422)
        ckpt = await self._training.get_checkpoint(tenant_id, voice_id, clean) if self._training is not None else None
        if ckpt is None:
            raise _reject(ErrorCode.CHECKPOINT_NOT_FOUND, f"Checkpoint '{clean}' not found for voice '{voice_id}'")
        if ckpt.engine == "rvc-v2":
            raise _reject(ErrorCode.SINGING_ENGINE_NOT_IMPLEMENTED, "Phase 3C engine 'rvc-v2' is not implemented in Phase 3A/3B; omit checkpoint_id for Zero-Shot SoulX-Singer-SVC")
        return ckpt.checkpoint_id, ckpt.engine

    async def _resolve_voice_reference(self, tenant_id: str, voice: VoiceProfile, sample_id: str | None) -> tuple[str, str | None]:
        samples = await self._voices.list_samples(tenant_id, voice.voice_id)
        chosen_key, chosen_id = None, None
        if sample_id and sample_id.strip():
            target = next((s for s in samples if s.sample_id == sample_id.strip()), None)
            if target is None:
                raise _reject(ErrorCode.SAMPLE_NOT_FOUND, f"Voice sample '{sample_id}' not found for voice '{voice.voice_id}'")
            chosen_key, chosen_id = target.audio_key, target.sample_id
        else:
            primary = next((s for s in samples if s.is_primary), None) or (samples[0] if samples else None)
            if primary is not None:
                chosen_key, chosen_id = primary.audio_key, primary.sample_id
            elif voice.ref_audio_key:
                chosen_key = voice.ref_audio_key
        if not chosen_key or await self._blobs.head_blob(chosen_key) is None:
            raise _reject(ErrorCode.VOICE_REFERENCE_MISSING, f"Voice '{voice.voice_id}' has no usable reference audio sample")
        return chosen_key, chosen_id
