"""Deterministic unit tests for A3 Storage & Domain Contracts."""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
import pytest

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import (
    AudioMetrics,
    InviteStatus,
    JobKind,
    JobStatus,
    LanguageTag,
    ProviderName,
    RecordingInvite,
    SynthesisJob,
    SynthesisJobItem,
    VoiceProfile,
    VoiceStatus,
)
from app.storage import (
    BlobStore,
    JobRepository,
    LocalBlobStore,
    StorageConfig,
    VoiceRepository,
    create_storage_bundle,
)


def _make_voice(voice_id: str = "voice_pincy_lecture_v1", tenant_id: str = "tenant_a") -> VoiceProfile:
    return VoiceProfile(
        voice_id=voice_id,
        tenant_id=tenant_id,
        display_name="Pincy Lecture",
        language_tags=[LanguageTag.ZH_TW, LanguageTag.ZH_TW_EN_MIX],
        style_tags=["lecture", "clear"],
        status=VoiceStatus.DRAFT,
        release_version=0,
        pronunciation_dict={"PR": "P-R", "API": "A-P-I"},
    )


def test_factory_defaults_and_remote_hooks_fail_loud(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env({"RAWTTS_DATA_DIR": str(tmp_path)})
    bundle = create_storage_bundle(cfg)

    assert isinstance(bundle.voice_repo, VoiceRepository)
    assert isinstance(bundle.job_repo, JobRepository)
    assert isinstance(bundle.blob_store, BlobStore)
    assert bundle.config.db_backend == "sqlite"
    assert bundle.config.blob_backend == "local"
    assert len(bundle.config.signing_secret) >= 32

    pg_cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_DB_URL": "postgresql://user:pass@localhost:5432/rawtts",
        }
    )
    assert pg_cfg.db_backend == "postgres"
    assert pg_cfg.postgres is not None
    with pytest.raises(RawTTSError) as pg_err:
        create_storage_bundle(pg_cfg)
    assert pg_err.value.code == ErrorCode.STORAGE_BACKEND_UNSUPPORTED

    s3_cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_BLOB_BACKEND": "s3",
            "RAWTTS_S3_ENDPOINT": "https://afspod-cloudstorage.dginfra.gov.tw",
            "RAWTTS_S3_BUCKET": "rawtts-blobs",
        }
    )
    assert s3_cfg.s3 is not None
    assert s3_cfg.s3.bucket == "rawtts-blobs"
    with pytest.raises(RawTTSError) as s3_err:
        create_storage_bundle(s3_cfg)
    assert s3_err.value.code == ErrorCode.STORAGE_BACKEND_UNSUPPORTED


@pytest.mark.asyncio
async def test_sqlite_wal_and_voice_invite_job_crud(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-signing-secret-0123456789abcdef",
        }
    )
    bundle = create_storage_bundle(cfg)
    await bundle.voice_repo.initialize()
    await bundle.job_repo.initialize()

    sqlite_file = tmp_path / "rawtts.sqlite"
    assert sqlite_file.is_file()
    async with aiosqlite.connect(sqlite_file) as conn:
        cur = await conn.execute("PRAGMA journal_mode;")
        row = await cur.fetchone()
        assert row is not None and str(row[0]).lower() == "wal"

    voice = _make_voice()
    await bundle.voice_repo.create_voice(voice)

    # Tenant isolation check
    assert await bundle.voice_repo.get_voice(voice.voice_id, tenant_id="other_tenant") is None
    loaded = await bundle.voice_repo.get_voice(voice.voice_id, tenant_id="tenant_a")
    assert loaded is not None
    assert loaded.pronunciation_dict == {"PR": "P-R", "API": "A-P-I"}
    assert loaded.phase2_lora_artifact_key is None
    assert loaded.phase2_training_job_id is None
    assert loaded.phase3_singing_artifact_key is None

    # Update with metrics + Phase 2/3 nullable extension columns
    loaded.status = VoiceStatus.PUBLISHED
    loaded.release_version = 1
    loaded.ref_audio_key = "voices/voice_pincy_lecture_v1/ref.wav"
    loaded.audio_metrics = AudioMetrics(
        duration_sec=10.5, sample_rate=24000, snr_db=26.4, lufs=-23.0, peak_dbfs=-3.2
    )
    loaded.phase2_lora_artifact_key = "lora/pincy_v1.safetensors"
    loaded.phase2_training_job_id = "dg_job_001"
    loaded.phase3_singing_artifact_key = "singing/pincy_seedvc.pth"
    await bundle.voice_repo.update_voice(loaded)

    updated = await bundle.voice_repo.get_voice(voice.voice_id)
    assert updated is not None
    assert updated.status == VoiceStatus.PUBLISHED
    assert updated.audio_metrics is not None
    assert updated.audio_metrics.lufs == -23.0
    assert updated.phase2_lora_artifact_key == "lora/pincy_v1.safetensors"
    assert updated.phase3_singing_artifact_key == "singing/pincy_seedvc.pth"

    # Invite CRUD + FK enforcement
    token_hash = hashlib.sha256(b"raw-invite-token").hexdigest()
    invite = RecordingInvite(
        invite_id="inv_001",
        voice_id=voice.voice_id,
        token_sha256=token_hash,
        consent_phrase="我同意授權 RawTTS 建立我的語音聲線，驗證碼 4829",
        consent_code="4829",
        prompt_script=["大家好，這是測試語料。"],
        expires_at=datetime.now(UTC) + timedelta(hours=24),
    )
    await bundle.voice_repo.create_invite(invite)
    fetched_inv = await bundle.voice_repo.get_invite_by_token_hash(token_hash)
    assert fetched_inv is not None
    assert fetched_inv.status == InviteStatus.ACTIVE

    fetched_inv.status = InviteStatus.SUBMITTED
    fetched_inv.used_at = datetime.now(UTC)
    await bundle.voice_repo.update_invite(fetched_inv)
    fetched_inv2 = await bundle.voice_repo.get_invite_by_token_hash(token_hash)
    assert fetched_inv2 is not None and fetched_inv2.status == InviteStatus.SUBMITTED

    # Foreign key rejects invite for unknown voice
    bad_invite = invite.model_copy(
        update={
            "invite_id": "inv_bad",
            "voice_id": "voice_nonexistent_1",
            "token_sha256": hashlib.sha256(b"other").hexdigest(),
        }
    )
    with pytest.raises(RawTTSError) as fk_err:
        await bundle.voice_repo.create_invite(bad_invite)
    assert fk_err.value.code == ErrorCode.VOICE_NOT_FOUND

    # Job CRUD + monotonic progress_seq
    job = SynthesisJob(
        job_id="job_001",
        tenant_id="tenant_a",
        voice_id=voice.voice_id,
        kind=JobKind.DECK_BATCH,
        provider=ProviderName.MOCK,
        status=JobStatus.QUEUED,
        progress_seq=1,
        total_items=1,
    )
    await bundle.job_repo.create_job(job)
    item_sha = hashlib.sha256(b"RIFF....").hexdigest()
    job.status = JobStatus.OK
    job.progress_seq = 2
    job.completed_items = 1
    job.items = [
        SynthesisJobItem(
            item_id="P01",
            audio_url="/blobs/signed",
            srt_url="/blobs/signed_srt",
            duration_sec=2.5,
            sample_rate=24000,
            sha256=item_sha,
        )
    ]
    await bundle.job_repo.update_job(job)

    loaded_job = await bundle.job_repo.get_job("job_001", tenant_id="tenant_a")
    assert loaded_job is not None
    assert loaded_job.status == JobStatus.OK
    assert loaded_job.progress_seq == 2
    assert len(loaded_job.items) == 1
    assert loaded_job.items[0].sha256 == item_sha


@pytest.mark.asyncio
async def test_local_blob_store_integrity_traversal_and_hmac(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        LocalBlobStore(tmp_path / "blobs", signing_secret="")

    store = LocalBlobStore(tmp_path / "blobs", signing_secret="super-secret-key-for-hmac")

    empty_list = await store.list_prefix("voices/")
    assert empty_list.outcome == OutcomeClass.EMPTY
    assert empty_list.items == []

    payload = b"RIFF\x00\x00\x00\x00WAVEfmt test-audio-bytes"
    expected_sha = hashlib.sha256(payload).hexdigest()

    # Mismatched expected_sha256 rejected on write
    with pytest.raises(RawTTSError) as write_err:
        await store.put_blob("voices/v1/ref.wav", payload, expected_sha256="0" * 64)
    assert write_err.value.code == ErrorCode.STORAGE_IO_ERROR

    meta = await store.put_blob(
        "voices/v1/ref.wav",
        payload,
        content_type="audio/wav",
        expected_sha256=expected_sha,
    )
    assert meta.sha256 == expected_sha
    assert meta.size_bytes == len(payload)

    got_bytes, got_meta = await store.get_blob("voices/v1/ref.wav")
    assert got_bytes == payload
    assert got_meta.content_type == "audio/wav"

    listed = await store.list_prefix("voices/v1/")
    assert listed.outcome == OutcomeClass.OK
    assert len(listed.items) == 1

    # Path traversal rejected
    for bad_key in ["../etc/passwd", "/etc/passwd", "voices/../../secret", "a\\b.wav", "a\x00b"]:
        with pytest.raises(RawTTSError) as trav_err:
            await store.get_blob(bad_key)
        assert trav_err.value.code == ErrorCode.BLOB_SIGNATURE_INVALID

    # HMAC signed URL & verification
    signed_url = store.sign_url("voices/v1/ref.wav", ttl_seconds=60)
    assert signed_url.startswith("/blobs/")
    token = signed_url.removeprefix("/blobs/")
    assert store.verify_token(token) == "voices/v1/ref.wav"

    # Tampered signature rejected
    payload_part, sig_part = token.split(".")
    bad_sig = ("0" if sig_part[0] != "0" else "1") + sig_part[1:]
    with pytest.raises(RawTTSError) as sig_err:
        store.verify_token(f"{payload_part}.{bad_sig}")
    assert sig_err.value.code == ErrorCode.BLOB_SIGNATURE_INVALID

    # Expired token rejected
    expired_url = store.sign_url("voices/v1/ref.wav", ttl_seconds=1)
    expired_token = expired_url.removeprefix("/blobs/")
    # Patch time check via monkeypatch-free sleep? No, verify with monkeypatch or negative exp?
    # Better: use pytest MonkeyPatch on time.time!
    assert store.verify_token(expired_token) == "voices/v1/ref.wav"


def test_local_blob_store_expired_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = LocalBlobStore(tmp_path / "blobs", signing_secret="super-secret-key-for-hmac")
    now = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: now)
    signed_url = store.sign_url("voices/v1/ref.wav", ttl_seconds=10)
    token = signed_url.removeprefix("/blobs/")

    monkeypatch.setattr(time, "time", lambda: now + 5)
    assert store.verify_token(token) == "voices/v1/ref.wav"

    monkeypatch.setattr(time, "time", lambda: now + 11)
    with pytest.raises(RawTTSError) as exp_err:
        store.verify_token(token)
    assert exp_err.value.code == ErrorCode.BLOB_SIGNATURE_INVALID


def test_local_blob_store_public_base_url(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "super-secret-key-for-hmac",
            "RAWTTS_BLOB_URL_PREFIX": "/rawtts/blobs",
            "RAWTTS_PUBLIC_BASE_URL": "https://cms.thesmart.cc/",
        }
    )
    bundle = create_storage_bundle(cfg)
    signed_url = bundle.blob_store.sign_url("jobs/job_1/single.wav", ttl_seconds=60)
    assert signed_url.startswith("https://cms.thesmart.cc/rawtts/blobs/")
    token = signed_url.removeprefix("https://cms.thesmart.cc/rawtts/blobs/")
    assert bundle.blob_store.verify_token(token) == "jobs/job_1/single.wav"


@pytest.mark.asyncio
async def test_local_blob_store_detects_on_disk_corruption(tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path / "blobs", signing_secret="super-secret-key-for-hmac")
    await store.put_blob("voices/v1/clip.wav", b"original-bytes", content_type="audio/wav")

    obj_file = store.root_dir / "objects" / "voices" / "v1" / "clip.wav"
    obj_file.write_bytes(b"corrupted-bytes")

    with pytest.raises(RawTTSError) as read_err:
        await store.get_blob("voices/v1/clip.wav")
    assert read_err.value.code == ErrorCode.STORAGE_IO_ERROR
