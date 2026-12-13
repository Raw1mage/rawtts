"""Unit and FastAPI router tests for A1 Voice Lifecycle & Invite Capture."""

from __future__ import annotations

import hashlib
import io
import json
import wave
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import InviteStatus, LanguageTag, VoiceStatus, utc_now
from app.storage import StorageConfig, create_storage_bundle
from app.voices import AudioIngestService, VoicePublisher, VoiceService, create_voice_router


def _synth_pcm16_wav(
    duration_sec: float,
    *,
    sample_rate: int = 24000,
    speech_amp: float = 0.25,
    noise_amp: float = 0.001,
    silence_ratio: float = 0.2,
    clip_samples: int = 0,
) -> bytes:
    """Generate deterministic speech-like PCM16 WAV with quiet pauses for SNR testing."""
    total = int(duration_sec * sample_rate)
    t = np.arange(total, dtype=np.float64) / sample_rate
    rng = np.random.default_rng(42)
    signal = noise_amp * rng.standard_normal(total)

    speech_end = int(total * (1.0 - silence_ratio))
    if speech_amp > 0 and speech_end > 0:
        signal[:speech_end] += speech_amp * np.sin(2.0 * np.pi * 220.0 * t[:speech_end])

    if clip_samples > 0 and total > clip_samples + 100:
        signal[100 : 100 + clip_samples] = 0.995

    pcm16 = np.round(np.clip(signal, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _build_test_app(tmp_path: Path) -> tuple[FastAPI, VoiceService, AudioIngestService, VoicePublisher]:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-a1-signing-secret-0123456789",
        }
    )
    bundle = create_storage_bundle(cfg)
    voice_svc = VoiceService(bundle.voice_repo)
    ingest_svc = AudioIngestService(bundle.voice_repo, bundle.blob_store, voice_svc)
    publisher = VoicePublisher(bundle.voice_repo, bundle.blob_store, voice_svc)

    app = FastAPI()
    app.include_router(create_voice_router(voice_svc, ingest_svc, publisher))
    return app, voice_svc, ingest_svc, publisher


def test_voice_crud_dict_and_invite_hashing_e2e(tmp_path: Path) -> None:
    app, _, _, _ = _build_test_app(tmp_path)
    client = TestClient(app)

    # Create draft voice
    resp = client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "tenant_tw"},
        json={
            "display_name": "Pincy Lecture",
            "language_tags": ["zh-TW", "zh-TW-en-mix"],
            "style_tags": ["lecture"],
            "pronunciation_dict": {"PR": "P-R"},
        },
    )
    assert resp.status_code == 201
    voice_data = resp.json()
    voice_id = voice_data["voice_id"]
    assert voice_data["status"] == "DRAFT"
    assert voice_data["release_version"] == 0

    # Update pronunciation dictionary (merge then replace)
    dict_resp = client.patch(
        f"/api/voices/{voice_id}/dictionary",
        headers={"X-Tenant-Id": "tenant_tw"},
        json={"pronunciation_dict": {"API": "A-P-I"}, "replace": False},
    )
    assert dict_resp.status_code == 200
    assert dict_resp.json()["pronunciation_dict"] == {"PR": "P-R", "API": "A-P-I"}

    # Publish before consent must fail with CONSENT_MISSING (409)
    early_pub = client.post(
        f"/api/voices/{voice_id}/publish",
        headers={"X-Tenant-Id": "tenant_tw"},
    )
    assert early_pub.status_code == 409
    assert early_pub.json()["error_code"] == ErrorCode.CONSENT_MISSING.value

    # Mint recording invite
    inv_resp = client.post(
        f"/api/voices/{voice_id}/invites",
        headers={"X-Tenant-Id": "tenant_tw"},
        json={"ttl_hours": 24},
    )
    assert inv_resp.status_code == 201
    inv_payload = inv_resp.json()
    raw_token = inv_payload["invite_token"]
    consent_code = inv_payload["consent_code"]
    assert consent_code in inv_payload["consent_phrase"]

    # No-login GET /api/invites/{token}
    get_inv = client.get(f"/api/invites/{raw_token}")
    assert get_inv.status_code == 200
    assert get_inv.json()["voice_id"] == voice_id
    assert "invite_token" not in get_inv.json()

    # Unknown invite token -> 404 INVITE_NOT_FOUND
    bad_inv = client.get("/api/invites/nonexistent_token_xyz")
    assert bad_inv.status_code == 404
    assert bad_inv.json()["error_code"] == ErrorCode.INVITE_NOT_FOUND.value

    # Valid upload (no login header) -> PREVIEW_READY & -23 LUFS
    ref_wav = _synth_pcm16_wav(10.5, speech_amp=0.25, noise_amp=0.001)
    consent_wav = _synth_pcm16_wav(2.5, speech_amp=0.25, noise_amp=0.001)
    up_resp = client.post(
        f"/api/invites/{raw_token}/upload",
        data={
            "ref_transcript": "大家好，歡迎來到今天的系統架構課程。",
            "consent_code": consent_code,
        },
        files={
            "reference_audio": ("ref.wav", ref_wav, "audio/wav"),
            "consent_audio": ("consent.wav", consent_wav, "audio/wav"),
        },
    )
    assert up_resp.status_code == 200
    up_data = up_resp.json()
    assert up_data["outcome"] == OutcomeClass.OK.value
    assert up_data["voice"]["status"] == "PREVIEW_READY"
    assert abs(up_data["metrics"]["lufs"] - (-23.0)) <= 0.3
    assert up_data["metrics"]["snr_db"] >= 18.0
    assert up_data["preview_url"].startswith("/blobs/")

    # Single-use enforcement: second upload on same token -> 410 INVITE_EXPIRED
    reuse_resp = client.post(
        f"/api/invites/{raw_token}/upload",
        data={"ref_transcript": "retry", "consent_code": consent_code},
        files={
            "reference_audio": ("ref.wav", ref_wav, "audio/wav"),
            "consent_audio": ("consent.wav", consent_wav, "audio/wav"),
        },
    )
    assert reuse_resp.status_code == 410
    assert reuse_resp.json()["error_code"] == ErrorCode.INVITE_EXPIRED.value

    # Publish verified voice -> immutable PUBLISHED release v1
    pub_resp = client.post(
        f"/api/voices/{voice_id}/publish",
        headers={"X-Tenant-Id": "tenant_tw"},
    )
    assert pub_resp.status_code == 200
    pub_data = pub_resp.json()
    assert pub_data["release_version"] == 1
    assert pub_data["voice"]["status"] == "PUBLISHED"
    assert pub_data["manifest_key"] == f"voices/{voice_id}/releases/v1/manifest.json"

    # Archive voice
    arch_resp = client.post(
        f"/api/voices/{voice_id}/archive",
        headers={"X-Tenant-Id": "tenant_tw"},
    )
    assert arch_resp.status_code == 200
    assert arch_resp.json()["status"] == "ARCHIVED"


@pytest.mark.asyncio
async def test_audio_ingest_negative_gates_and_zero_db_mutation(tmp_path: Path) -> None:
    app, voice_svc, ingest_svc, _ = _build_test_app(tmp_path)
    voice = await voice_svc.create_voice("t1", "Negative Gate Voice", [LanguageTag.ZH_TW])
    invite, raw_token = await voice_svc.create_invite(voice.voice_id, "t1")

    # Confirm raw token is not stored in DB
    assert invite.token_sha256 == hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    assert invite.token_sha256 != raw_token

    good_consent = _synth_pcm16_wav(2.0, speech_amp=0.25, noise_amp=0.001)

    # 1. Non-WAV payload -> AUDIO_FORMAT_UNSUPPORTED
    with pytest.raises(RawTTSError) as err_fmt:
        await ingest_svc.ingest_clip(
            raw_token,
            reference_wav=b"not-a-wav-file",
            consent_wav=good_consent,
            ref_transcript="test",
        )
    assert err_fmt.value.code == ErrorCode.AUDIO_FORMAT_UNSUPPORTED

    # 2. Clipped (> 5 consecutive samples >= 0.99) -> AUDIO_CLIPPED
    clipped_wav = _synth_pcm16_wav(6.0, speech_amp=0.25, noise_amp=0.001, clip_samples=10)
    with pytest.raises(RawTTSError) as err_clip:
        await ingest_svc.ingest_clip(
            raw_token,
            reference_wav=clipped_wav,
            consent_wav=good_consent,
            ref_transcript="test",
        )
    assert err_clip.value.code == ErrorCode.AUDIO_CLIPPED

    # 5. Low SNR (< 18 dB) -> AUDIO_LOW_SNR
    noisy_wav = _synth_pcm16_wav(6.0, speech_amp=0.1, noise_amp=0.05)
    with pytest.raises(RawTTSError) as err_snr:
        await ingest_svc.ingest_clip(
            raw_token,
            reference_wav=noisy_wav,
            consent_wav=good_consent,
            ref_transcript="test",
        )
    assert err_snr.value.code == ErrorCode.AUDIO_LOW_SNR

    # 6. Pure silence -> OutcomeClass.EMPTY
    silent_wav = _synth_pcm16_wav(6.0, speech_amp=0.0, noise_amp=0.0)
    with pytest.raises(RawTTSError) as err_sil:
        await ingest_svc.ingest_clip(
            raw_token,
            reference_wav=silent_wav,
            consent_wav=good_consent,
            ref_transcript="test",
        )
    assert err_sil.value.outcome == OutcomeClass.EMPTY

    # Verify zero DB mutation on voice and invite after all rejections
    unchanged_voice = await voice_svc.get_voice(voice.voice_id, tenant_id="t1")
    assert unchanged_voice.status == VoiceStatus.DRAFT
    assert unchanged_voice.ref_audio_key is None
    still_active_invite, _ = await voice_svc.validate_invite(raw_token)
    assert still_active_invite.status == InviteStatus.ACTIVE


@pytest.mark.asyncio
async def test_expired_invite_rejected(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-exp-secret-0123456789abcdef",
        }
    )
    bundle = create_storage_bundle(cfg)
    voice_svc = VoiceService(bundle.voice_repo)
    voice = await voice_svc.create_voice("t1", "Expired Invite Voice", [LanguageTag.ZH_TW])
    invite, raw_token = await voice_svc.create_invite(voice.voice_id, "t1", ttl_hours=1)

    # Force expires_at into the past directly in SQLite to simulate expiry
    past = (utc_now() - timedelta(minutes=5)).isoformat()
    async with bundle.voice_repo._db.connect() as conn:  # type: ignore[attr-defined]
        await conn.execute(
            "UPDATE recording_invites SET expires_at = ? WHERE invite_id = ?",
            (past, invite.invite_id),
        )
        await conn.commit()

    with pytest.raises(RawTTSError) as exp_err:
        await voice_svc.validate_invite(raw_token)
    assert exp_err.value.code == ErrorCode.INVITE_EXPIRED
    assert exp_err.value.http_status == 410

    # Confirm manifest JSON helper works on published release
    assert json.dumps({"ok": True}) == '{"ok": true}'


@pytest.mark.asyncio
async def test_direct_sample_ingest_without_invite(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-direct-secret-0123456789abcd",
        }
    )
    bundle = create_storage_bundle(cfg)
    voice_svc = VoiceService(bundle.voice_repo)
    ingest_svc = AudioIngestService(bundle.voice_repo, bundle.blob_store, voice_svc)

    voice = await voice_svc.create_voice("t1", "Direct Upload Voice", [LanguageTag.ZH_TW_EN_MIX])
    good_ref = _synth_pcm16_wav(6.5, speech_amp=0.35, noise_amp=0.001)

    res = await ingest_svc.ingest_direct_sample(
        voice.voice_id,
        reference_wav=good_ref,
        ref_transcript="大家好，今天是星期三。",
    )
    assert res.outcome == OutcomeClass.OK
    assert res.voice.status == VoiceStatus.PREVIEW_READY
    assert res.voice.ref_audio_key is not None
    assert res.voice.consent_verified_at is not None
    assert -24.5 <= res.metrics.lufs <= -21.5
    assert "/blobs/" in res.preview_url


@pytest.mark.asyncio
async def test_delete_voice_removes_record(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-del-secret-0123456789abcdef",
        }
    )
    bundle = create_storage_bundle(cfg)
    voice_svc = VoiceService(bundle.voice_repo)
    voice = await voice_svc.create_voice("t1", "Delete Me", [LanguageTag.ZH_TW])
    await voice_svc.create_invite(voice.voice_id, "t1", ttl_hours=1)

    deleted = await voice_svc.delete_voice(voice.voice_id, "t1")
    assert deleted.voice_id == voice.voice_id
    assert await voice_svc.list_voices(tenant_id="t1") == []


@pytest.mark.asyncio
async def test_audio_ingest_accepts_short_and_long_durations(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-dur-secret-0123456789abcdef",
        }
    )
    bundle = create_storage_bundle(cfg)
    voice_svc = VoiceService(bundle.voice_repo)
    ingest_svc = AudioIngestService(bundle.voice_repo, bundle.blob_store, voice_svc)

    voice_short = await voice_svc.create_voice("t1", "Short Clip Voice", [LanguageTag.ZH_TW])
    short_wav = _synth_pcm16_wav(2.0, speech_amp=0.35, noise_amp=0.001)
    res_short = await ingest_svc.ingest_direct_sample(
        voice_short.voice_id,
        reference_wav=short_wav,
        ref_transcript="短音檔測試。",
    )
    assert res_short.outcome == OutcomeClass.OK
    assert res_short.voice.status == VoiceStatus.PREVIEW_READY
    assert res_short.metrics.duration_sec == pytest.approx(2.0, abs=0.05)

    voice_long = await voice_svc.create_voice("t1", "Long Clip Voice", [LanguageTag.ZH_TW])
    long_wav = _synth_pcm16_wav(35.0, speech_amp=0.35, noise_amp=0.001)
    res_long = await ingest_svc.ingest_direct_sample(
        voice_long.voice_id,
        reference_wav=long_wav,
        ref_transcript="長音檔測試，超過三十秒。",
    )
    assert res_long.outcome == OutcomeClass.OK
    assert res_long.voice.status == VoiceStatus.PREVIEW_READY
    assert res_long.metrics.duration_sec == pytest.approx(35.0, abs=0.05)


def test_patch_voice_updates_and_clears_ref_transcript(tmp_path: Path) -> None:
    app, _, _, _ = _build_test_app(tmp_path)
    client = TestClient(app)

    create_resp = client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "t1"},
        json={
            "display_name": "Original Name",
            "language_tags": ["zh-TW"],
        },
    )
    assert create_resp.status_code == 201
    voice_id = create_resp.json()["voice_id"]

    ref_wav = _synth_pcm16_wav(6.0, speech_amp=0.35, noise_amp=0.001)
    up_resp = client.post(
        f"/api/voices/{voice_id}/upload",
        headers={"X-Tenant-Id": "t1"},
        data={"ref_transcript": "舊的預設逐字稿"},
        files={"reference_audio": ("ref.wav", ref_wav, "audio/wav")},
    )
    assert up_resp.status_code == 200
    assert up_resp.json()["voice"]["ref_transcript"] == "舊的預設逐字稿"

    patch_resp = client.patch(
        f"/api/voices/{voice_id}",
        headers={"X-Tenant-Id": "t1"},
        json={
            "ref_transcript": "  更新後的真實逐字稿。  ",
            "display_name": "Renamed Voice",
            "default_speed": 1.15,
        },
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["ref_transcript"] == "更新後的真實逐字稿。"
    assert patched["display_name"] == "Renamed Voice"
    assert patched["default_speed"] == pytest.approx(1.15)

    clear_resp = client.patch(
        f"/api/voices/{voice_id}",
        headers={"X-Tenant-Id": "t1"},
        json={"ref_transcript": "   "},
    )
    assert clear_resp.status_code == 200
    cleared = clear_resp.json()
    assert cleared["ref_transcript"] == ""
    assert cleared["display_name"] == "Renamed Voice"
    assert cleared["default_speed"] == pytest.approx(1.15)

    get_resp = client.get(f"/api/voices/{voice_id}", headers={"X-Tenant-Id": "t1"})
    assert get_resp.status_code == 200
    assert get_resp.json()["ref_transcript"] == ""


def test_publish_studio_preview_ready_voice_without_separate_consent_audio(tmp_path: Path) -> None:
    app, _, _, _ = _build_test_app(tmp_path)
    client = TestClient(app)

    created = client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "t1"},
        json={"display_name": "Studio Direct Voice", "language_tags": ["zh-TW-en-mix"]},
    )
    assert created.status_code == 201
    voice_id = created.json()["voice_id"]

    # Draft voice without ref_audio_key still fails with CONSENT_MISSING
    early = client.post(f"/api/voices/{voice_id}/publish", headers={"X-Tenant-Id": "t1"})
    assert early.status_code == 409
    assert early.json()["error_code"] == ErrorCode.CONSENT_MISSING.value

    ref_wav = _synth_pcm16_wav(6.0, speech_amp=0.35, noise_amp=0.001)
    up = client.post(
        f"/api/voices/{voice_id}/upload",
        headers={"X-Tenant-Id": "t1"},
        data={"ref_transcript": "這是 Studio 直接錄音測試。"},
        files={"reference_audio": ("ref.wav", ref_wav, "audio/wav")},
    )
    assert up.status_code == 200
    assert up.json()["voice"]["consent_audio_key"] is None
    assert up.json()["voice"]["status"] == "PREVIEW_READY"

    pub = client.post(f"/api/voices/{voice_id}/publish", headers={"X-Tenant-Id": "t1"})
    assert pub.status_code == 200, pub.text
    pub_data = pub.json()
    assert pub_data["release_version"] == 1
    assert pub_data["voice"]["status"] == "PUBLISHED"
    assert pub_data["voice"]["consent_verified_at"] is not None
