"""Immutable voice release publisher with spoken consent gate (A13)."""

from __future__ import annotations

import json
from dataclasses import dataclass

from app.errors import ErrorCode, RawTTSError
from app.models import VoiceProfile, VoiceStatus, utc_now
from app.storage.blob_store import BlobStore
from app.storage.repository import VoiceRepository
from app.voices.service import VoiceService


@dataclass(frozen=True, slots=True)
class PublishResult:
    """Result returned when a voice profile is frozen into a PUBLISHED release."""

    voice: VoiceProfile
    release_version: int
    ref_audio_url: str
    manifest_key: str


class VoicePublisher:
    """Promote verified PREVIEW_READY voices into immutable PUBLISHED releases."""

    def __init__(
        self,
        voice_repo: VoiceRepository,
        blob_store: BlobStore,
        voice_service: VoiceService,
    ) -> None:
        self._repo = voice_repo
        self._blobs = blob_store
        self._voices = voice_service

    async def publish_voice(
        self,
        voice_id: str,
        tenant_id: str,
        *,
        ref_transcript: str | None = None,
        default_speed: float | None = None,
    ) -> PublishResult:
        """Verify spoken consent and freeze reference clip + dictionary into an immutable release."""
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice.status == VoiceStatus.ARCHIVED:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_PUBLISHED,
                f"Archived voice cannot be published: {voice_id}",
                http_status=409,
            )

        if not voice.ref_audio_key:
            raise RawTTSError(
                ErrorCode.CONSENT_MISSING,
                "Verified reference recording is required before publishing",
            )

        ref_meta = await self._blobs.head_blob(voice.ref_audio_key)
        if ref_meta is None:
            raise RawTTSError(
                ErrorCode.CONSENT_MISSING,
                "Verified reference audio blob is missing from storage",
            )

        if voice.consent_audio_key is not None:
            consent_meta = await self._blobs.head_blob(voice.consent_audio_key)
            if consent_meta is None or voice.consent_verified_at is None:
                raise RawTTSError(
                    ErrorCode.CONSENT_MISSING,
                    "Verified consent audio blob is missing from storage",
                )

        self._voices.assert_transition(voice.status, VoiceStatus.PUBLISHED)

        next_version = voice.release_version + 1
        release_ref_key = f"voices/{voice.voice_id}/releases/v{next_version}/ref.wav"
        manifest_key = f"voices/{voice.voice_id}/releases/v{next_version}/manifest.json"

        ref_bytes, _ = await self._blobs.get_blob(voice.ref_audio_key)
        await self._blobs.put_blob(
            release_ref_key,
            ref_bytes,
            content_type="audio/wav",
            expected_sha256=ref_meta.sha256,
        )

        final_transcript = (
            ref_transcript.strip()
            if ref_transcript is not None and ref_transcript.strip()
            else voice.ref_transcript
        )
        final_speed = default_speed if default_speed is not None else voice.default_speed
        published_at = utc_now()
        verified_at = voice.consent_verified_at or published_at

        manifest_payload = json.dumps(
            {
                "voice_id": voice.voice_id,
                "tenant_id": voice.tenant_id,
                "release_version": next_version,
                "ref_audio_key": release_ref_key,
                "ref_audio_sha256": ref_meta.sha256,
                "consent_audio_key": voice.consent_audio_key,
                "consent_verified_at": verified_at.isoformat(),
                "ref_transcript": final_transcript,
                "default_speed": final_speed,
                "pronunciation_dict": dict(voice.pronunciation_dict),
                "published_at": published_at.isoformat(),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        await self._blobs.put_blob(
            manifest_key,
            manifest_payload,
            content_type="application/json",
        )

        voice.release_version = next_version
        voice.ref_audio_key = release_ref_key
        voice.ref_transcript = final_transcript
        voice.default_speed = final_speed
        voice.consent_verified_at = verified_at
        voice.status = VoiceStatus.PUBLISHED
        voice.updated_at = published_at

        updated = await self._repo.update_voice(voice)
        return PublishResult(
            voice=updated,
            release_version=next_version,
            ref_audio_url=self._blobs.sign_url(release_ref_key, ttl_seconds=900),
            manifest_key=manifest_key,
        )
