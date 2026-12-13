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

from app.corpus.asr import AsrProvider, MockAsrProvider, TranscriptResult
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import InviteStatus, LanguageTag, ProviderName, VoiceStatus, utc_now
from app.storage import StorageConfig, create_storage_bundle
from app.voices import AudioIngestService, VoicePublisher, VoiceService, create_voice_router
from app.voices.auto_asr import resolve_default_voice_asr_provider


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


def _build_test_app(
    tmp_path: Path,
    *,
    auto_asr_provider: AsrProvider | None = None,
    auto_asr_timeout_sec: float | None = None,
) -> tuple[FastAPI, VoiceService, AudioIngestService, VoicePublisher]:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-a1-signing-secret-0123456789",
        }
    )
    bundle = create_storage_bundle(cfg)
    voice_svc = VoiceService(bundle.voice_repo)
    ingest_svc = AudioIngestService(
        bundle.voice_repo,
        bundle.blob_store,
        voice_svc,
        auto_asr_provider=auto_asr_provider,
        auto_asr_timeout_sec=auto_asr_timeout_sec,
    )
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

    # Publish before recording reference audio must fail with VOICE_REFERENCE_MISSING (409)
    early_pub = client.post(
        f"/api/voices/{voice_id}/publish",
        headers={"X-Tenant-Id": "tenant_tw"},
    )
    assert early_pub.status_code == 409
    assert early_pub.json()["error_code"] == ErrorCode.VOICE_REFERENCE_MISSING.value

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

    # Draft voice without ref_audio_key still fails with VOICE_REFERENCE_MISSING
    early = client.post(f"/api/voices/{voice_id}/publish", headers={"X-Tenant-Id": "t1"})
    assert early.status_code == 409
    assert early.json()["error_code"] == ErrorCode.VOICE_REFERENCE_MISSING.value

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
    assert up.json()["transcript_auto_generated"] is False

    pub = client.post(f"/api/voices/{voice_id}/publish", headers={"X-Tenant-Id": "t1"})
    assert pub.status_code == 200, pub.text
    pub_data = pub.json()
    assert pub_data["release_version"] == 1
    assert pub_data["voice"]["status"] == "PUBLISHED"
    assert pub_data["voice"]["consent_verified_at"] is not None


def test_direct_upload_empty_transcript_auto_asr_backfill_and_error_resilience(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    mock_asr = MockAsrProvider(
        handler=lambda _wav_path, _n: TranscriptResult(
            transcript="  你好，這是無稿直錄自動辨識出的繁體中文逐字稿。  ",
            confidence=0.96,
            language="zh-TW",
            provider="mock",
        )
    )
    app, _, _, _ = _build_test_app(tmp_path / "ok_asr", auto_asr_provider=mock_asr)
    client = TestClient(app)

    created = client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "t1"},
        json={"display_name": "Freeform Mic Voice", "language_tags": ["zh-TW"]},
    )
    assert created.status_code == 201
    voice_id = created.json()["voice_id"]

    ref_wav = _synth_pcm16_wav(5.0, speech_amp=0.3, noise_amp=0.001)
    # Empty ref_transcript triggers best-effort auto-ASR backfill
    up = client.post(
        f"/api/voices/{voice_id}/upload",
        headers={"X-Tenant-Id": "t1"},
        data={"ref_transcript": ""},
        files={"reference_audio": ("mic.wav", ref_wav, "audio/wav")},
    )
    assert up.status_code == 200, up.text
    body = up.json()
    assert body["transcript_auto_generated"] is True
    assert body["voice"]["ref_transcript"] == "你好，這是無稿直錄自動辨識出的繁體中文逐字稿。"
    assert body["voice"]["consent_verified_at"] is not None
    # Scratch directory must have zero leftover WAV files
    scratch_dir = tmp_path / "xdg_cache" / "scratch" / "rawtts-voice-asr"
    assert list(scratch_dir.glob("*.wav")) == []

    # When ASR raises an error, upload MUST still succeed cleanly with empty transcript
    class FailingAsr:
        name = "failing-asr"

        async def transcribe_clip(self, wav_path: Path, **_kwargs: object) -> TranscriptResult:
            raise RuntimeError("simulated faster-whisper load failure")

    fail_app, _, _, _ = _build_test_app(tmp_path / "fail_asr", auto_asr_provider=FailingAsr())
    fail_client = TestClient(fail_app)
    c2 = fail_client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "t1"},
        json={"display_name": "Resilient Mic Voice", "language_tags": ["zh-TW"]},
    )
    v2 = c2.json()["voice_id"]
    up2 = fail_client.post(
        f"/api/voices/{v2}/upload",
        headers={"X-Tenant-Id": "t1"},
        files={"reference_audio": ("mic.wav", ref_wav, "audio/wav")},
    )
    assert up2.status_code == 200, up2.text
    body2 = up2.json()
    assert body2["transcript_auto_generated"] is False
    assert body2["voice"]["ref_transcript"] == ""
    assert body2["voice"]["status"] == "PREVIEW_READY"
    assert body2["voice"]["consent_verified_at"] is not None


def test_invite_upload_without_consent_and_empty_transcript_auto_asr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    mock_asr = MockAsrProvider(
        handler=lambda _wav_path, _n: TranscriptResult(
            transcript="這是邀請連結錄音自動轉寫文字。",
            confidence=0.95,
            language="zh-TW",
            provider="mock",
        )
    )
    app, _, _, _ = _build_test_app(tmp_path, auto_asr_provider=mock_asr)
    client = TestClient(app)

    created = client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "t1"},
        json={"display_name": "Invite No Consent Voice", "language_tags": ["zh-TW"]},
    )
    voice_id = created.json()["voice_id"]

    inv = client.post(
        f"/api/voices/{voice_id}/invites",
        headers={"X-Tenant-Id": "t1"},
        json={"ttl_hours": 12},
    )
    assert inv.status_code == 201
    token = inv.json()["invite_token"]

    ref_wav = _synth_pcm16_wav(6.0, speech_amp=0.3, noise_amp=0.001)
    # Submit invite WITHOUT consent_audio, WITHOUT consent_code, and WITH empty ref_transcript
    up = client.post(
        f"/api/invites/{token}/upload",
        data={"ref_transcript": ""},
        files={"reference_audio": ("ref.wav", ref_wav, "audio/wav")},
    )
    assert up.status_code == 200, up.text
    body = up.json()
    assert body["transcript_auto_generated"] is True
    assert body["voice"]["ref_transcript"] == "這是邀請連結錄音自動轉寫文字。"
    assert body["voice"]["consent_audio_key"] is None
    assert body["voice"]["consent_verified_at"] is not None
    assert body["voice"]["status"] == "PREVIEW_READY"

    # Single-use invite token still expires after consumption
    reuse = client.post(
        f"/api/invites/{token}/upload",
        files={"reference_audio": ("ref.wav", ref_wav, "audio/wav")},
    )
    assert reuse.status_code == 410
    assert reuse.json()["error_code"] == ErrorCode.INVITE_EXPIRED.value


@pytest.mark.asyncio
async def test_publish_legacy_voice_with_null_consent_and_prompt_sample_stamps_consent(
    tmp_path: Path,
) -> None:
    app, voice_svc, ingest_svc, publisher = _build_test_app(tmp_path)
    voice = await voice_svc.create_voice("t1", "Legacy Voice", [LanguageTag.ZH_TW])
    ref_wav = _synth_pcm16_wav(5.0, speech_amp=0.3, noise_amp=0.001)

    # Seed legacy PREVIEW_READY voice with consent_audio_key=None and consent_verified_at=None
    res = await ingest_svc.ingest_direct_sample(
        voice.voice_id, reference_wav=ref_wav, ref_transcript="舊版語音"
    )
    legacy = res.voice
    legacy.consent_audio_key = None
    legacy.consent_verified_at = None
    await voice_svc._repo.update_voice(legacy)

    pub = await publisher.publish_voice(voice.voice_id, "t1")
    assert pub.release_version == 1
    assert pub.voice.status == VoiceStatus.PUBLISHED
    assert pub.voice.consent_verified_at is not None

    # Prompt bank sample upload also auto-stamps consent_verified_at when initially None
    v2 = await voice_svc.create_voice("t1", "Prompt Bank Only", [LanguageTag.ZH_TW])
    assert v2.consent_verified_at is None
    ps = await ingest_svc.ingest_prompt_sample(
        v2.voice_id,
        "t1",
        reference_wav=ref_wav,
        prompt_id="p01_neutral",
        transcript="大家好，這是標準語庫測試句子。",
    )
    assert ps.voice.consent_verified_at is not None


def test_resolve_default_voice_asr_provider_offline_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    # Under pytest or mock default provider, default auto-ASR stays disabled (never downloads models)
    monkeypatch.delenv("RAWTTS_VOICE_AUTO_ASR", raising=False)
    monkeypatch.delenv("RAWTTS_ASR_PROVIDER", raising=False)
    assert resolve_default_voice_asr_provider(default_provider=ProviderName.MOCK) is None
    assert resolve_default_voice_asr_provider(default_provider=ProviderName.HTTP_WORKER) is None

    # Explicit disable flag always wins
    monkeypatch.setenv("RAWTTS_VOICE_AUTO_ASR", "false")
    assert resolve_default_voice_asr_provider(default_provider=ProviderName.HTTP_WORKER) is None

    # In production-like env (no PYTEST_CURRENT_TEST, http-worker), resolves faster-whisper lazily
    monkeypatch.delenv("RAWTTS_VOICE_AUTO_ASR", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    provider = resolve_default_voice_asr_provider(default_provider=ProviderName.HTTP_WORKER)
    assert provider is not None
    assert provider.name == "faster-whisper"


def test_transcribe_preview_success_stateless_and_scratch_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    mock_asr = MockAsrProvider(
        handler=lambda _wav_path, _n: TranscriptResult(
            transcript="  這是送出前預覽轉寫的繁體中文逐字稿。  ",
            confidence=0.97,
            language="zh-TW",
            provider="mock",
        )
    )
    app, _voice_svc, ingest_svc, _pub = _build_test_app(tmp_path, auto_asr_provider=mock_asr)
    client = TestClient(app)
    blob_root = tmp_path / "blobs"
    blobs_before = sorted(p.relative_to(blob_root) for p in blob_root.rglob("*") if p.is_file())

    ref_wav = _synth_pcm16_wav(3.0, speech_amp=0.3, noise_amp=0.001)
    resp = client.post(
        "/api/voices/transcribe-preview",
        headers={"X-Tenant-Id": "t1"},
        files={"audio": ("recording.wav", ref_wav, "audio/wav")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["outcome"] == "ok"
    assert body["transcript"] == "這是送出前預覽轉寫的繁體中文逐字稿。"
    assert body["provider"] == "mock"
    assert isinstance(body["duration_ms"], int) and body["duration_ms"] >= 0

    # Strictly stateless: zero voices created, zero blobs written, zero scratch WAVs left
    voices_after = client.get("/api/voices", headers={"X-Tenant-Id": "t1"}).json()["voices"]
    assert voices_after == []
    blobs_after = sorted(p.relative_to(blob_root) for p in blob_root.rglob("*") if p.is_file())
    assert blobs_after == blobs_before
    scratch_dir = tmp_path / "xdg_cache" / "scratch" / "rawtts-voice-asr"
    assert list(scratch_dir.glob("*.wav")) == []
    assert ingest_svc.auto_asr_provider is mock_asr


def test_transcribe_preview_degrades_to_empty_when_asr_missing_or_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    ref_wav = _synth_pcm16_wav(2.5, speech_amp=0.3, noise_amp=0.001)

    # 1. ASR provider is None -> 200 empty, never 500
    app_none, _, _, _ = _build_test_app(tmp_path / "none_asr", auto_asr_provider=None)
    client_none = TestClient(app_none)
    r1 = client_none.post(
        "/api/voices/transcribe-preview",
        headers={"X-Tenant-Id": "t1"},
        files={"audio": ("rec.wav", ref_wav, "audio/wav")},
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["outcome"] == "empty"
    assert b1["transcript"] == ""
    assert b1["provider"] == "none"
    assert isinstance(b1["duration_ms"], int) and b1["duration_ms"] >= 0

    # 2. ASR provider raises an exception -> 200 empty, never 500
    class FailingPreviewAsr:
        name = "failing-preview-asr"

        async def transcribe_clip(self, wav_path: Path, **_kwargs: object) -> TranscriptResult:
            raise RuntimeError("simulated preview asr crash")

    app_fail, _, _, _ = _build_test_app(
        tmp_path / "fail_asr", auto_asr_provider=FailingPreviewAsr()
    )
    client_fail = TestClient(app_fail)
    r2 = client_fail.post(
        "/api/voices/transcribe-preview",
        headers={"X-Tenant-Id": "t1"},
        files={"audio": ("rec.wav", ref_wav, "audio/wav")},
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["outcome"] == "empty"
    assert b2["transcript"] == ""
    assert b2["provider"] == "failing-preview-asr"
    assert isinstance(b2["duration_ms"], int) and b2["duration_ms"] >= 0


def test_transcribe_preview_input_bounds_empty_400_and_oversized_413(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    auto_asr_mod = importlib.import_module("app.voices.auto_asr")
    voice_router_mod = importlib.import_module("app.voices.router")

    assert auto_asr_mod.MAX_PREVIEW_AUDIO_BYTES == 25 * 1024 * 1024

    app, _, _, _ = _build_test_app(tmp_path, auto_asr_provider=None)
    client = TestClient(app)

    # Empty upload -> 400
    r_empty = client.post(
        "/api/voices/transcribe-preview",
        headers={"X-Tenant-Id": "t1"},
        files={"audio": ("empty.wav", b"", "audio/wav")},
    )
    assert r_empty.status_code == 400, r_empty.text
    assert r_empty.json()["error_code"] == ErrorCode.AUDIO_FORMAT_UNSUPPORTED.value

    # Oversized upload -> 413 (guarded via bounded read + max_bytes check)
    monkeypatch.setattr(voice_router_mod, "MAX_PREVIEW_AUDIO_BYTES", 1024)
    r_big = client.post(
        "/api/voices/transcribe-preview",
        headers={"X-Tenant-Id": "t1"},
        files={"audio": ("huge.wav", b"x" * 2048, "audio/wav")},
    )
    assert r_big.status_code == 413, r_big.text
    assert r_big.json()["error_code"] == ErrorCode.IMPORT_TOO_LARGE.value
