"""Voice CRUD, state transitions, and hashed recording invites (A11)."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import (
    AudioMetrics,
    InviteStatus,
    LanguageTag,
    RecordingInvite,
    VoiceProfile,
    VoiceSample,
    VoiceStatus,
    utc_now,
)
from app.storage.repository import VoiceRepository

DEFAULT_PROMPT_SCRIPT: list[str] = [
    "大家好，今天是星期三，氣溫大約二十四度，非常適合在安靜的室內測試麥克風與語音品質。",
    "我們正在測試 RawTTS 的 Voice Cloning 系統，支援 API 串接、即時 SSE 串流，以及簡報批次輸出。",
    "請保持自然、穩定的說話速度，不要太快也不要太慢；如果有需要，可以在句尾稍微停頓半秒鐘。",
]

_ALLOWED_TRANSITIONS: dict[VoiceStatus, set[VoiceStatus]] = {
    VoiceStatus.DRAFT: {VoiceStatus.PREVIEW_READY, VoiceStatus.ARCHIVED},
    VoiceStatus.PREVIEW_READY: {
        VoiceStatus.PREVIEW_READY,
        VoiceStatus.TRAINING,
        VoiceStatus.PUBLISHED,
        VoiceStatus.ARCHIVED,
    },
    VoiceStatus.TRAINING: {
        VoiceStatus.EVALUATING,
        VoiceStatus.PREVIEW_READY,
        VoiceStatus.ARCHIVED,
    },
    VoiceStatus.EVALUATING: {
        VoiceStatus.PUBLISHED,
        VoiceStatus.PREVIEW_READY,
        VoiceStatus.ARCHIVED,
    },
    VoiceStatus.PUBLISHED: {
        VoiceStatus.PREVIEW_READY,
        VoiceStatus.PUBLISHED,
        VoiceStatus.ARCHIVED,
    },
    VoiceStatus.ARCHIVED: set(),
}


def _slugify_voice_id(display_name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", display_name.lower()).strip("_-")
    if len(slug) < 3:
        slug = "custom"
    suffix = secrets.token_hex(4)
    candidate = f"voice_{slug[:36]}_{suffix}"
    return candidate[:54]


def hash_invite_token(raw_token: str) -> str:
    """Return SHA-256 hex digest of a raw recording invite token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class VoiceService:
    """Domain service for VoiceProfile CRUD and time-limited invite tokens."""

    def __init__(self, voice_repo: VoiceRepository) -> None:
        self._repo = voice_repo

    async def create_voice(
        self,
        tenant_id: str,
        display_name: str,
        language_tags: list[LanguageTag],
        *,
        style_tags: list[str] | None = None,
        default_speed: float = 1.0,
        pronunciation_dict: dict[str, str] | None = None,
        voice_id: str | None = None,
    ) -> VoiceProfile:
        """Create a new VoiceProfile in DRAFT state."""
        now = utc_now()
        vid = voice_id or _slugify_voice_id(display_name)
        voice = VoiceProfile(
            voice_id=vid,
            tenant_id=tenant_id,
            display_name=display_name,
            language_tags=language_tags,
            style_tags=style_tags or [],
            status=VoiceStatus.DRAFT,
            release_version=0,
            default_speed=default_speed,
            pronunciation_dict=pronunciation_dict or {},
            created_at=now,
            updated_at=now,
        )
        return await self._repo.create_voice(voice)

    async def get_voice(self, voice_id: str, *, tenant_id: str | None = None) -> VoiceProfile:
        """Fetch a VoiceProfile or raise VOICE_NOT_FOUND."""
        voice = await self._repo.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice not found: {voice_id}",
            )
        return voice

    async def list_voices(
        self, *, tenant_id: str | None = None, status: VoiceStatus | None = None
    ) -> list[VoiceProfile]:
        """List voices filtered by tenant and/or status."""
        return await self._repo.list_voices(tenant_id=tenant_id, status=status)

    def assert_transition(self, current: VoiceStatus, target: VoiceStatus) -> None:
        """Validate lifecycle status transition."""
        allowed = _ALLOWED_TRANSITIONS.get(current, set())
        if target not in allowed:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_PUBLISHED,
                f"Invalid voice status transition: {current.value} -> {target.value}",
                http_status=409,
            )

    async def update_pronunciation_dict(
        self,
        voice_id: str,
        tenant_id: str,
        pronunciation_dict: dict[str, str],
        *,
        replace: bool = False,
    ) -> VoiceProfile:
        """Merge or replace per-voice pronunciation dictionary."""
        voice = await self.get_voice(voice_id, tenant_id=tenant_id)
        if replace:
            voice.pronunciation_dict = dict(pronunciation_dict)
        else:
            merged = dict(voice.pronunciation_dict)
            merged.update(pronunciation_dict)
            voice.pronunciation_dict = merged
        voice.updated_at = utc_now()
        return await self._repo.update_voice(voice)

    async def update_voice(
        self,
        voice_id: str,
        tenant_id: str,
        *,
        ref_transcript: str | None = None,
        display_name: str | None = None,
        default_speed: float | None = None,
    ) -> VoiceProfile:
        """Update mutable voice metadata (ref_transcript, display_name, default_speed)."""
        voice = await self.get_voice(voice_id, tenant_id=tenant_id)
        if ref_transcript is not None:
            voice.ref_transcript = ref_transcript.strip()
        if display_name is not None:
            trimmed_name = display_name.strip()
            if not trimmed_name:
                raise RawTTSError(
                    ErrorCode.AUDIO_FORMAT_UNSUPPORTED,
                    "display_name must not be blank",
                    http_status=422,
                )
            voice.display_name = trimmed_name
        if default_speed is not None:
            voice.default_speed = float(default_speed)
        voice.updated_at = utc_now()
        return await self._repo.update_voice(voice)

    async def archive_voice(self, voice_id: str, tenant_id: str) -> VoiceProfile:
        """Archive a voice profile."""
        voice = await self.get_voice(voice_id, tenant_id=tenant_id)
        if voice.status == VoiceStatus.ARCHIVED:
            return voice
        self.assert_transition(voice.status, VoiceStatus.ARCHIVED)
        voice.status = VoiceStatus.ARCHIVED
        voice.updated_at = utc_now()
        return await self._repo.update_voice(voice)

    async def delete_voice(self, voice_id: str, tenant_id: str) -> VoiceProfile:
        """Permanently delete a voice profile and its dependent records."""
        return await self._repo.delete_voice(voice_id, tenant_id=tenant_id)

    async def create_invite(
        self,
        voice_id: str,
        tenant_id: str,
        *,
        ttl_hours: int = 24,
        prompt_script: list[str] | None = None,
    ) -> tuple[RecordingInvite, str]:
        """Mint a cryptographically random invite token and persist only its SHA-256 hash."""
        if ttl_hours <= 0:
            raise ValueError("ttl_hours must be positive")
        voice = await self.get_voice(voice_id, tenant_id=tenant_id)
        if voice.status == VoiceStatus.ARCHIVED:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_PUBLISHED,
                "Cannot create invite for an archived voice",
                http_status=409,
            )

        raw_token = secrets.token_urlsafe(32)
        token_sha256 = hash_invite_token(raw_token)
        consent_code = f"{secrets.randbelow(9000) + 1000}"
        consent_phrase = f"我同意授權 RawTTS 建立我的語音聲線，驗證碼 {consent_code}"

        invite = RecordingInvite(
            invite_id=f"inv_{secrets.token_hex(8)}",
            voice_id=voice.voice_id,
            token_sha256=token_sha256,
            consent_phrase=consent_phrase,
            consent_code=consent_code,
            prompt_script=prompt_script or list(DEFAULT_PROMPT_SCRIPT),
            expires_at=utc_now() + timedelta(hours=ttl_hours),
            status=InviteStatus.ACTIVE,
        )
        saved = await self._repo.create_invite(invite)
        return saved, raw_token

    async def validate_invite(self, raw_token: str) -> tuple[RecordingInvite, VoiceProfile]:
        """Validate raw invite token without login; reject unknown, expired, or used tokens."""
        if not raw_token or not raw_token.strip():
            raise RawTTSError(
                ErrorCode.INVITE_NOT_FOUND,
                "Missing recording invite token",
                outcome=OutcomeClass.NOT_RUN,
            )
        token_sha256 = hash_invite_token(raw_token.strip())
        invite = await self._repo.get_invite_by_token_hash(token_sha256)
        if invite is None:
            raise RawTTSError(
                ErrorCode.INVITE_NOT_FOUND,
                "Unknown recording invite token",
                outcome=OutcomeClass.NOT_RUN,
            )

        if invite.status in (InviteStatus.REVOKED, InviteStatus.EXPIRED, InviteStatus.SUBMITTED):
            raise RawTTSError(
                ErrorCode.INVITE_EXPIRED,
                f"Recording invite is no longer active (status={invite.status.value})",
                outcome=OutcomeClass.NOT_RUN,
            )

        if utc_now() > invite.expires_at:
            invite.status = InviteStatus.EXPIRED
            await self._repo.update_invite(invite)
            raise RawTTSError(
                ErrorCode.INVITE_EXPIRED,
                "Recording invite has expired",
                outcome=OutcomeClass.NOT_RUN,
            )

        voice = await self.get_voice(invite.voice_id)
        return invite, voice

    async def consume_invite(self, invite: RecordingInvite) -> RecordingInvite:
        """Mark an active invite as single-use SUBMITTED."""
        invite.status = InviteStatus.SUBMITTED
        invite.used_at = utc_now()
        return await self._repo.update_invite(invite)

    async def revoke_invite(self, invite: RecordingInvite) -> RecordingInvite:
        """Explicitly revoke an invite."""
        invite.status = InviteStatus.REVOKED
        return await self._repo.update_invite(invite)

    async def list_samples(self, voice_id: str, tenant_id: str) -> list[VoiceSample]:
        """List all recorded VoiceSample rows for an existing voice."""
        await self.get_voice(voice_id, tenant_id=tenant_id)
        return await self._repo.list_samples(tenant_id, voice_id)

    async def set_primary_sample(
        self, voice_id: str, tenant_id: str, sample_id: str
    ) -> tuple[VoiceSample, VoiceProfile]:
        """Promote a sample to primary and sync voice reference fields."""
        voice = await self.get_voice(voice_id, tenant_id=tenant_id)
        sample = await self._repo.set_primary_sample(tenant_id, voice_id, sample_id)
        if voice.status.value in ("DRAFT", "PENDING_CONSENT"):
            voice.status = VoiceStatus.PREVIEW_READY
        voice.ref_audio_key = sample.audio_key
        voice.ref_transcript = sample.transcript
        voice.audio_metrics = AudioMetrics(
            duration_sec=sample.duration_sec,
            sample_rate=sample.sample_rate,
            snr_db=sample.snr_db,
            lufs=sample.lufs,
            peak_dbfs=sample.peak_dbfs,
        )
        voice.updated_at = utc_now()
        updated_voice = await self._repo.update_voice(voice)
        return sample, updated_voice

    async def delete_sample(
        self, voice_id: str, tenant_id: str, sample_id: str
    ) -> int:
        """Delete a sample; if it was primary and others remain, auto-promote fallback."""
        await self.get_voice(voice_id, tenant_id=tenant_id)
        deleted = await self._repo.delete_sample(tenant_id, voice_id, sample_id)
        remaining = await self._repo.list_samples(tenant_id, voice_id)
        if deleted.is_primary and remaining:
            fallback = next(
                (s for s in remaining if s.prompt_id == "p01_neutral"),
                min(remaining, key=lambda s: s.created_at),
            )
            await self.set_primary_sample(voice_id, tenant_id, fallback.sample_id)
        return len(remaining)
