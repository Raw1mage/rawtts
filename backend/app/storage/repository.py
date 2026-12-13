"""VoiceRepository and JobRepository protocols and SQLite WAL implementations (A31)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

import aiosqlite

from app.errors import ErrorCode, RawTTSError
from app.models import (
    AudioMetrics,
    InviteStatus,
    JobKind,
    JobStatus,
    LanguageTag,
    ProviderName,
    RecordingInvite,
    SampleReviewStatus,
    SynthesisJob,
    SynthesisJobItem,
    VoiceProfile,
    VoiceSample,
    VoiceStatus,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS voices (
    voice_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    language_tags_json TEXT NOT NULL,
    style_tags_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    release_version INTEGER NOT NULL DEFAULT 0,
    ref_audio_key TEXT,
    ref_transcript TEXT,
    consent_audio_key TEXT,
    consent_verified_at TEXT,
    audio_metrics_json TEXT,
    default_speed REAL NOT NULL DEFAULT 1.0,
    pronunciation_dict_json TEXT NOT NULL DEFAULT '{}',
    phase2_lora_artifact_key TEXT,
    phase2_training_job_id TEXT,
    phase3_singing_artifact_key TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_voices_tenant_status ON voices(tenant_id, status);

CREATE TABLE IF NOT EXISTS recording_invites (
    invite_id TEXT PRIMARY KEY,
    voice_id TEXT NOT NULL REFERENCES voices(voice_id) ON DELETE CASCADE,
    token_sha256 TEXT NOT NULL UNIQUE,
    consent_phrase TEXT NOT NULL,
    consent_code TEXT NOT NULL,
    prompt_script_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_invites_voice_id ON recording_invites(voice_id);

CREATE TABLE IF NOT EXISTS synthesis_jobs (
    job_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    voice_id TEXT NOT NULL REFERENCES voices(voice_id) ON DELETE RESTRICT,
    kind TEXT NOT NULL,
    provider TEXT NOT NULL,
    status TEXT NOT NULL,
    progress_seq INTEGER NOT NULL DEFAULT 0,
    completed_items INTEGER NOT NULL DEFAULT 0,
    total_items INTEGER NOT NULL DEFAULT 0,
    archive_url TEXT,
    items_json TEXT NOT NULL DEFAULT '[]',
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_tenant_created ON synthesis_jobs(tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS voice_samples (
    sample_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    voice_id TEXT NOT NULL REFERENCES voices(voice_id) ON DELETE CASCADE,
    prompt_id TEXT NOT NULL,
    style_tag TEXT NOT NULL,
    title TEXT NOT NULL,
    transcript TEXT NOT NULL,
    audio_key TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    duration_sec REAL NOT NULL,
    sample_rate INTEGER NOT NULL,
    snr_db REAL NOT NULL,
    lufs REAL NOT NULL,
    peak_dbfs REAL NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_voice_samples_tenant_voice ON voice_samples(tenant_id, voice_id);
CREATE INDEX IF NOT EXISTS idx_voice_samples_voice_prompt ON voice_samples(voice_id, prompt_id);
"""


@runtime_checkable
class VoiceRepository(Protocol):
    """Abstract repository interface for VoiceProfile and RecordingInvite persistence."""

    async def initialize(self) -> None: ...

    async def create_voice(self, voice: VoiceProfile) -> VoiceProfile: ...

    async def get_voice(
        self, voice_id: str, *, tenant_id: str | None = None
    ) -> VoiceProfile | None: ...

    async def list_voices(
        self, *, tenant_id: str | None = None, status: VoiceStatus | None = None
    ) -> list[VoiceProfile]: ...

    async def update_voice(self, voice: VoiceProfile) -> VoiceProfile: ...

    async def delete_voice(self, voice_id: str, *, tenant_id: str) -> VoiceProfile: ...

    async def create_invite(self, invite: RecordingInvite) -> RecordingInvite: ...

    async def get_invite_by_token_hash(self, token_sha256: str) -> RecordingInvite | None: ...

    async def update_invite(self, invite: RecordingInvite) -> RecordingInvite: ...

    async def list_samples(self, tenant_id: str, voice_id: str) -> list[VoiceSample]: ...

    async def get_sample(
        self, tenant_id: str, voice_id: str, sample_id: str
    ) -> VoiceSample | None: ...

    async def upsert_prompt_sample(self, sample: VoiceSample) -> VoiceSample: ...

    async def set_primary_sample(
        self, tenant_id: str, voice_id: str, sample_id: str
    ) -> VoiceSample: ...

    async def delete_sample(
        self, tenant_id: str, voice_id: str, sample_id: str
    ) -> VoiceSample: ...


@runtime_checkable
class JobRepository(Protocol):
    """Abstract repository interface for SynthesisJob persistence."""

    async def initialize(self) -> None: ...

    async def create_job(self, job: SynthesisJob) -> SynthesisJob: ...

    async def get_job(
        self, job_id: str, *, tenant_id: str | None = None
    ) -> SynthesisJob | None: ...

    async def update_job(self, job: SynthesisJob) -> SynthesisJob: ...

    async def list_jobs(
        self,
        *,
        tenant_id: str | None = None,
        voice_id: str | None = None,
        limit: int = 50,
    ) -> list[SynthesisJob]: ...


class SQLiteConnectionManager:
    """Shared SQLite WAL connection helper with busy_timeout and foreign_keys enabled."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path).resolve()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialized = False

    @property
    def db_path(self) -> Path:
        """Return resolved SQLite database file path."""
        return self._db_path

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """Open a configured SQLite connection with WAL and foreign keys."""
        conn = await aiosqlite.connect(self._db_path)
        conn.row_factory = aiosqlite.Row
        try:
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA busy_timeout=5000;")
            await conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
        finally:
            await conn.close()

    async def ensure_schema(self) -> None:
        """Idempotently create Phase 1 + Phase 2/3 extension tables."""
        if self._initialized:
            return
        async with self.connect() as conn:
            await conn.executescript(_SCHEMA_SQL)
            await conn.commit()
        self._initialized = True


def _dt_to_iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso_to_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _row_to_voice(row: aiosqlite.Row) -> VoiceProfile:
    metrics_raw = row["audio_metrics_json"]
    return VoiceProfile(
        voice_id=row["voice_id"],
        tenant_id=row["tenant_id"],
        display_name=row["display_name"],
        language_tags=[LanguageTag(tag) for tag in json.loads(row["language_tags_json"])],
        style_tags=json.loads(row["style_tags_json"]),
        status=VoiceStatus(row["status"]),
        release_version=int(row["release_version"]),
        ref_audio_key=row["ref_audio_key"],
        ref_transcript=row["ref_transcript"],
        consent_audio_key=row["consent_audio_key"],
        consent_verified_at=_iso_to_dt(row["consent_verified_at"]),
        audio_metrics=AudioMetrics.model_validate_json(metrics_raw) if metrics_raw else None,
        default_speed=float(row["default_speed"]),
        pronunciation_dict=json.loads(row["pronunciation_dict_json"]),
        phase2_lora_artifact_key=row["phase2_lora_artifact_key"],
        phase2_training_job_id=row["phase2_training_job_id"],
        phase3_singing_artifact_key=row["phase3_singing_artifact_key"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_invite(row: aiosqlite.Row) -> RecordingInvite:
    return RecordingInvite(
        invite_id=row["invite_id"],
        voice_id=row["voice_id"],
        token_sha256=row["token_sha256"],
        consent_phrase=row["consent_phrase"],
        consent_code=row["consent_code"],
        prompt_script=json.loads(row["prompt_script_json"]),
        expires_at=datetime.fromisoformat(row["expires_at"]),
        used_at=_iso_to_dt(row["used_at"]),
        status=InviteStatus(row["status"]),
    )


def _row_to_sample(row: aiosqlite.Row) -> VoiceSample:
    keys = set(row.keys())
    raw_review = row["review_status"] if "review_status" in keys and row["review_status"] else "approved"
    return VoiceSample(
        sample_id=row["sample_id"],
        tenant_id=row["tenant_id"],
        voice_id=row["voice_id"],
        prompt_id=row["prompt_id"],
        style_tag=row["style_tag"],
        title=row["title"],
        transcript=row["transcript"],
        audio_key=row["audio_key"],
        sha256=row["sha256"],
        duration_sec=float(row["duration_sec"]),
        sample_rate=int(row["sample_rate"]),
        snr_db=float(row["snr_db"]),
        lufs=float(row["lufs"]),
        peak_dbfs=float(row["peak_dbfs"]),
        is_primary=bool(row["is_primary"]),
        source_import_id=row["source_import_id"] if "source_import_id" in keys else None,
        review_status=SampleReviewStatus(raw_review),
        asr_confidence=float(row["asr_confidence"]) if "asr_confidence" in keys and row["asr_confidence"] is not None else None,
        start_ms=int(row["start_ms"]) if "start_ms" in keys and row["start_ms"] is not None else None,
        end_ms=int(row["end_ms"]) if "end_ms" in keys and row["end_ms"] is not None else None,
        speaker_label=row["speaker_label"] if "speaker_label" in keys else None,
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_job(row: aiosqlite.Row) -> SynthesisJob:
    items_raw = json.loads(row["items_json"])
    return SynthesisJob(
        job_id=row["job_id"],
        tenant_id=row["tenant_id"],
        voice_id=row["voice_id"],
        kind=JobKind(row["kind"]),
        provider=ProviderName(row["provider"]),
        status=JobStatus(row["status"]),
        progress_seq=int(row["progress_seq"]),
        completed_items=int(row["completed_items"]),
        total_items=int(row["total_items"]),
        archive_url=row["archive_url"],
        items=[SynthesisJobItem.model_validate(item) for item in items_raw],
        error_code=row["error_code"],
        error_message=row["error_message"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


class SQLiteVoiceRepository:
    """SQLite WAL-backed VoiceRepository implementation."""

    def __init__(self, db: SQLiteConnectionManager) -> None:
        self._db = db

    async def initialize(self) -> None:
        """Create database tables if missing."""
        await self._db.ensure_schema()

    async def create_voice(self, voice: VoiceProfile) -> VoiceProfile:
        """Insert a new VoiceProfile record."""
        await self._db.ensure_schema()
        try:
            async with self._db.connect() as conn:
                await conn.execute(
                    """
                    INSERT INTO voices (
                        voice_id, tenant_id, display_name, language_tags_json, style_tags_json,
                        status, release_version, ref_audio_key, ref_transcript, consent_audio_key,
                        consent_verified_at, audio_metrics_json, default_speed,
                        pronunciation_dict_json, phase2_lora_artifact_key,
                        phase2_training_job_id, phase3_singing_artifact_key,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        voice.voice_id,
                        voice.tenant_id,
                        voice.display_name,
                        json.dumps([t.value for t in voice.language_tags]),
                        json.dumps(voice.style_tags),
                        voice.status.value,
                        voice.release_version,
                        voice.ref_audio_key,
                        voice.ref_transcript,
                        voice.consent_audio_key,
                        _dt_to_iso(voice.consent_verified_at),
                        voice.audio_metrics.model_dump_json() if voice.audio_metrics else None,
                        voice.default_speed,
                        json.dumps(voice.pronunciation_dict, ensure_ascii=False),
                        voice.phase2_lora_artifact_key,
                        voice.phase2_training_job_id,
                        voice.phase3_singing_artifact_key,
                        voice.created_at.isoformat(),
                        voice.updated_at.isoformat(),
                    ),
                )
                await conn.commit()
        except sqlite3.IntegrityError as exc:
            raise RawTTSError(
                ErrorCode.VOICE_ALREADY_EXISTS,
                f"Voice already exists: {voice.voice_id}",
            ) from exc
        return voice

    async def get_voice(
        self, voice_id: str, *, tenant_id: str | None = None
    ) -> VoiceProfile | None:
        """Fetch a single VoiceProfile by ID, optionally scoped to tenant_id."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            if tenant_id is not None:
                cursor = await conn.execute(
                    "SELECT * FROM voices WHERE voice_id = ? AND tenant_id = ?",
                    (voice_id, tenant_id),
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM voices WHERE voice_id = ?",
                    (voice_id,),
                )
            row = await cursor.fetchone()
        return _row_to_voice(row) if row is not None else None

    async def list_voices(
        self, *, tenant_id: str | None = None, status: VoiceStatus | None = None
    ) -> list[VoiceProfile]:
        """List voices with optional tenant and status filters."""
        await self._db.ensure_schema()
        clauses: list[str] = []
        params: list[str] = []
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM voices {where} ORDER BY created_at DESC"
        async with self._db.connect() as conn:
            cursor = await conn.execute(sql, params)
            rows = await cursor.fetchall()
        return [_row_to_voice(row) for row in rows]

    async def update_voice(self, voice: VoiceProfile) -> VoiceProfile:
        """Update an existing VoiceProfile record."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                UPDATE voices SET
                    display_name = ?,
                    language_tags_json = ?,
                    style_tags_json = ?,
                    status = ?,
                    release_version = ?,
                    ref_audio_key = ?,
                    ref_transcript = ?,
                    consent_audio_key = ?,
                    consent_verified_at = ?,
                    audio_metrics_json = ?,
                    default_speed = ?,
                    pronunciation_dict_json = ?,
                    phase2_lora_artifact_key = ?,
                    phase2_training_job_id = ?,
                    phase3_singing_artifact_key = ?,
                    updated_at = ?
                WHERE voice_id = ? AND tenant_id = ?
                """,
                (
                    voice.display_name,
                    json.dumps([t.value for t in voice.language_tags]),
                    json.dumps(voice.style_tags),
                    voice.status.value,
                    voice.release_version,
                    voice.ref_audio_key,
                    voice.ref_transcript,
                    voice.consent_audio_key,
                    _dt_to_iso(voice.consent_verified_at),
                    voice.audio_metrics.model_dump_json() if voice.audio_metrics else None,
                    voice.default_speed,
                    json.dumps(voice.pronunciation_dict, ensure_ascii=False),
                    voice.phase2_lora_artifact_key,
                    voice.phase2_training_job_id,
                    voice.phase3_singing_artifact_key,
                    voice.updated_at.isoformat(),
                    voice.voice_id,
                    voice.tenant_id,
                ),
            )
            await conn.commit()
            if cursor.rowcount == 0:
                raise RawTTSError(
                    ErrorCode.VOICE_NOT_FOUND,
                    f"Voice not found for update: {voice.voice_id}",
                )
        return voice

    async def delete_voice(self, voice_id: str, *, tenant_id: str) -> VoiceProfile:
        """Permanently delete a VoiceProfile (and dependent jobs/invites) for a tenant."""
        existing = await self.get_voice(voice_id, tenant_id=tenant_id)
        if existing is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice not found for delete: {voice_id}",
            )
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            await conn.execute(
                "DELETE FROM synthesis_jobs WHERE voice_id = ? AND tenant_id = ?",
                (voice_id, tenant_id),
            )
            await conn.execute(
                "DELETE FROM voices WHERE voice_id = ? AND tenant_id = ?",
                (voice_id, tenant_id),
            )
            await conn.commit()
        return existing

    async def create_invite(self, invite: RecordingInvite) -> RecordingInvite:
        """Persist a new RecordingInvite linked to an existing voice."""
        await self._db.ensure_schema()
        try:
            async with self._db.connect() as conn:
                await conn.execute(
                    """
                    INSERT INTO recording_invites (
                        invite_id, voice_id, token_sha256, consent_phrase,
                        consent_code, prompt_script_json, expires_at, used_at, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        invite.invite_id,
                        invite.voice_id,
                        invite.token_sha256,
                        invite.consent_phrase,
                        invite.consent_code,
                        json.dumps(invite.prompt_script, ensure_ascii=False),
                        invite.expires_at.isoformat(),
                        _dt_to_iso(invite.used_at),
                        invite.status.value,
                    ),
                )
                await conn.commit()
        except sqlite3.IntegrityError as exc:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Cannot create invite for voice {invite.voice_id}: {exc}",
            ) from exc
        return invite

    async def get_invite_by_token_hash(self, token_sha256: str) -> RecordingInvite | None:
        """Look up a recording invite by its SHA-256 token digest."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                "SELECT * FROM recording_invites WHERE token_sha256 = ?",
                (token_sha256,),
            )
            row = await cursor.fetchone()
        return _row_to_invite(row) if row is not None else None

    async def update_invite(self, invite: RecordingInvite) -> RecordingInvite:
        """Update invite status and used_at timestamp."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                UPDATE recording_invites
                SET used_at = ?, status = ?
                WHERE invite_id = ?
                """,
                (
                    _dt_to_iso(invite.used_at),
                    invite.status.value,
                    invite.invite_id,
                ),
            )
            await conn.commit()
            if cursor.rowcount == 0:
                raise RawTTSError(
                    ErrorCode.INVITE_NOT_FOUND,
                    f"Invite not found for update: {invite.invite_id}",
                )
        return invite

    async def list_samples(self, tenant_id: str, voice_id: str) -> list[VoiceSample]:
        """List all recorded VoiceSample rows for a voice."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT * FROM voice_samples
                WHERE tenant_id = ? AND voice_id = ?
                ORDER BY is_primary DESC, prompt_id ASC, created_at ASC
                """,
                (tenant_id, voice_id),
            )
            rows = await cursor.fetchall()
        return [_row_to_sample(row) for row in rows]

    async def get_sample(
        self, tenant_id: str, voice_id: str, sample_id: str
    ) -> VoiceSample | None:
        """Fetch a single VoiceSample by ID scoped to tenant and voice."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                SELECT * FROM voice_samples
                WHERE tenant_id = ? AND voice_id = ? AND sample_id = ?
                """,
                (tenant_id, voice_id, sample_id),
            )
            row = await cursor.fetchone()
        return _row_to_sample(row) if row is not None else None

    async def upsert_prompt_sample(self, sample: VoiceSample) -> VoiceSample:
        """Insert a VoiceSample, replacing any existing row for non-custom prompt_id."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            if sample.prompt_id != "custom":
                await conn.execute(
                    """
                    DELETE FROM voice_samples
                    WHERE tenant_id = ? AND voice_id = ? AND prompt_id = ?
                    """,
                    (sample.tenant_id, sample.voice_id, sample.prompt_id),
                )
            if sample.is_primary:
                await conn.execute(
                    """
                    UPDATE voice_samples
                    SET is_primary = 0
                    WHERE tenant_id = ? AND voice_id = ?
                    """,
                    (sample.tenant_id, sample.voice_id),
                )
            await conn.execute(
                """
                INSERT INTO voice_samples (
                    sample_id, tenant_id, voice_id, prompt_id, style_tag, title,
                    transcript, audio_key, sha256, duration_sec, sample_rate,
                    snr_db, lufs, peak_dbfs, is_primary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sample.sample_id,
                    sample.tenant_id,
                    sample.voice_id,
                    sample.prompt_id,
                    sample.style_tag,
                    sample.title,
                    sample.transcript,
                    sample.audio_key,
                    sample.sha256,
                    sample.duration_sec,
                    sample.sample_rate,
                    sample.snr_db,
                    sample.lufs,
                    sample.peak_dbfs,
                    1 if sample.is_primary else 0,
                    sample.created_at.isoformat(),
                ),
            )
            await conn.commit()
        return sample

    async def set_primary_sample(
        self, tenant_id: str, voice_id: str, sample_id: str
    ) -> VoiceSample:
        """Promote the specified sample to primary for its voice."""
        existing = await self.get_sample(tenant_id, voice_id, sample_id)
        if existing is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice sample not found: {sample_id}",
            )
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            await conn.execute(
                "UPDATE voice_samples SET is_primary = 0 WHERE tenant_id = ? AND voice_id = ?",
                (tenant_id, voice_id),
            )
            await conn.execute(
                """
                UPDATE voice_samples SET is_primary = 1
                WHERE tenant_id = ? AND voice_id = ? AND sample_id = ?
                """,
                (tenant_id, voice_id, sample_id),
            )
            await conn.commit()
        return existing.model_copy(update={"is_primary": True})

    async def delete_sample(
        self, tenant_id: str, voice_id: str, sample_id: str
    ) -> VoiceSample:
        """Delete a VoiceSample and return the deleted record."""
        existing = await self.get_sample(tenant_id, voice_id, sample_id)
        if existing is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice sample not found: {sample_id}",
            )
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            await conn.execute(
                """
                DELETE FROM voice_samples
                WHERE tenant_id = ? AND voice_id = ? AND sample_id = ?
                """,
                (tenant_id, voice_id, sample_id),
            )
            await conn.commit()
        return existing


class SQLiteJobRepository:
    """SQLite WAL-backed JobRepository implementation."""

    def __init__(self, db: SQLiteConnectionManager) -> None:
        self._db = db

    async def initialize(self) -> None:
        """Create database tables if missing."""
        await self._db.ensure_schema()

    async def create_job(self, job: SynthesisJob) -> SynthesisJob:
        """Insert a new SynthesisJob record."""
        await self._db.ensure_schema()
        try:
            async with self._db.connect() as conn:
                await conn.execute(
                    """
                    INSERT INTO synthesis_jobs (
                        job_id, tenant_id, voice_id, kind, provider, status,
                        progress_seq, completed_items, total_items, archive_url,
                        items_json, error_code, error_message, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job.job_id,
                        job.tenant_id,
                        job.voice_id,
                        job.kind.value,
                        job.provider.value,
                        job.status.value,
                        job.progress_seq,
                        job.completed_items,
                        job.total_items,
                        job.archive_url,
                        json.dumps([item.model_dump() for item in job.items]),
                        job.error_code,
                        job.error_message,
                        job.created_at.isoformat(),
                        job.updated_at.isoformat(),
                    ),
                )
                await conn.commit()
        except sqlite3.IntegrityError as exc:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Cannot create job {job.job_id}: {exc}",
            ) from exc
        return job

    async def get_job(
        self, job_id: str, *, tenant_id: str | None = None
    ) -> SynthesisJob | None:
        """Fetch a SynthesisJob by ID, optionally scoped to tenant_id."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            if tenant_id is not None:
                cursor = await conn.execute(
                    "SELECT * FROM synthesis_jobs WHERE job_id = ? AND tenant_id = ?",
                    (job_id, tenant_id),
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM synthesis_jobs WHERE job_id = ?",
                    (job_id,),
                )
            row = await cursor.fetchone()
        return _row_to_job(row) if row is not None else None

    async def update_job(self, job: SynthesisJob) -> SynthesisJob:
        """Update job state, progress_seq, items, and error fields."""
        await self._db.ensure_schema()
        async with self._db.connect() as conn:
            cursor = await conn.execute(
                """
                UPDATE synthesis_jobs SET
                    status = ?,
                    progress_seq = ?,
                    completed_items = ?,
                    total_items = ?,
                    archive_url = ?,
                    items_json = ?,
                    error_code = ?,
                    error_message = ?,
                    updated_at = ?
                WHERE job_id = ? AND tenant_id = ?
                """,
                (
                    job.status.value,
                    job.progress_seq,
                    job.completed_items,
                    job.total_items,
                    job.archive_url,
                    json.dumps([item.model_dump() for item in job.items]),
                    job.error_code,
                    job.error_message,
                    job.updated_at.isoformat(),
                    job.job_id,
                    job.tenant_id,
                ),
            )
            await conn.commit()
            if cursor.rowcount == 0:
                raise RawTTSError(
                    ErrorCode.JOB_NOT_FOUND,
                    f"Job not found for update: {job.job_id}",
                )
        return job

    async def list_jobs(
        self,
        *,
        tenant_id: str | None = None,
        voice_id: str | None = None,
        limit: int = 50,
    ) -> list[SynthesisJob]:
        """List recent synthesis jobs with optional tenant and voice filters."""
        await self._db.ensure_schema()
        clauses: list[str] = []
        params: list[str | int] = []
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        if voice_id is not None:
            clauses.append("voice_id = ?")
            params.append(voice_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM synthesis_jobs {where} ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, limit))
        async with self._db.connect() as conn:
            cursor = await conn.execute(sql, params)
            rows = await cursor.fetchall()
        return [_row_to_job(row) for row in rows]
