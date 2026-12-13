"""TrainingRepository protocol and SQLite WAL implementation (A41)."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Protocol, runtime_checkable

import aiosqlite

from app.errors import ErrorCode, RawTTSError
from app.models import (
    CorpusSnapshot,
    CorpusSnapshotExporters,
    CorpusSnapshotStatus,
    JobStatus,
    LongAudioImport,
    SampleReviewStatus,
    VoiceCheckpoint,
    VoiceCheckpointMetrics,
    VoiceSample,
    utc_now,
)
from app.storage.repository import SQLiteConnectionManager, _row_to_sample

_TRAINING_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS long_audio_imports (
    import_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    voice_id TEXT NOT NULL REFERENCES voices(voice_id) ON DELETE CASCADE,
    job_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    raw_blob_key TEXT NOT NULL,
    master_wav_key TEXT,
    duration_sec REAL,
    total_clips INTEGER NOT NULL DEFAULT 0,
    approved_clips INTEGER NOT NULL DEFAULT 0,
    rejected_clips INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_long_audio_imports_voice
    ON long_audio_imports(tenant_id, voice_id, created_at DESC);

CREATE TABLE IF NOT EXISTS corpus_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    voice_id TEXT NOT NULL REFERENCES voices(voice_id) ON DELETE CASCADE,
    schema_version TEXT NOT NULL DEFAULT 'rawtts-corpus-v1',
    clip_count INTEGER NOT NULL,
    total_duration_sec REAL NOT NULL,
    manifest_blob_key TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    exporters_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'READY',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_corpus_snapshots_voice
    ON corpus_snapshots(tenant_id, voice_id, created_at DESC);

CREATE TABLE IF NOT EXISTS voice_checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    voice_id TEXT NOT NULL REFERENCES voices(voice_id) ON DELETE CASCADE,
    job_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    engine TEXT NOT NULL,
    base_model_id TEXT NOT NULL,
    artifact_key TEXT NOT NULL,
    artifact_sha256 TEXT NOT NULL,
    artifact_size_bytes INTEGER NOT NULL,
    metrics_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_voice_checkpoints_voice
    ON voice_checkpoints(tenant_id, voice_id, created_at DESC);
"""

_VOICE_SAMPLES_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("source_import_id", "TEXT"),
    ("review_status", "TEXT NOT NULL DEFAULT 'approved'"),
    ("asr_confidence", "REAL"),
    ("start_ms", "INTEGER"),
    ("end_ms", "INTEGER"),
    ("speaker_label", "TEXT"),
)


@runtime_checkable
class TrainingRepository(Protocol):
    """Persistence contract for long-audio imports, curation, snapshots, and checkpoints."""

    async def initialize(self) -> None: ...
    async def create_import(self, record: LongAudioImport) -> LongAudioImport: ...
    async def get_import(self, tenant_id: str, voice_id: str, import_id: str) -> LongAudioImport | None: ...
    async def list_imports(self, tenant_id: str, voice_id: str) -> list[LongAudioImport]: ...
    async def update_import(self, record: LongAudioImport) -> LongAudioImport: ...
    async def insert_corpus_samples(self, samples: list[VoiceSample]) -> list[VoiceSample]: ...
    async def list_samples_filtered(
        self,
        tenant_id: str,
        voice_id: str,
        *,
        review_status: SampleReviewStatus | None = None,
        source_import_id: str | None = None,
    ) -> list[VoiceSample]: ...
    async def update_sample_curation(
        self,
        tenant_id: str,
        voice_id: str,
        sample_id: str,
        *,
        transcript: str | None = None,
        review_status: SampleReviewStatus | None = None,
    ) -> VoiceSample: ...
    async def bulk_update_sample_review(
        self,
        tenant_id: str,
        voice_id: str,
        *,
        target_status: SampleReviewStatus,
        sample_ids: list[str] | None = None,
        source_import_id: str | None = None,
        min_snr_db: float | None = None,
        min_asr_confidence: float | None = None,
    ) -> int: ...
    async def create_snapshot(self, snapshot: CorpusSnapshot) -> CorpusSnapshot: ...
    async def get_snapshot(self, tenant_id: str, voice_id: str, snapshot_id: str) -> CorpusSnapshot | None: ...
    async def list_snapshots(self, tenant_id: str, voice_id: str) -> list[CorpusSnapshot]: ...
    async def create_checkpoint(self, checkpoint: VoiceCheckpoint) -> VoiceCheckpoint: ...
    async def get_checkpoint(self, tenant_id: str, voice_id: str, checkpoint_id: str) -> VoiceCheckpoint | None: ...
    async def list_checkpoints(self, tenant_id: str, voice_id: str) -> list[VoiceCheckpoint]: ...
    async def activate_checkpoint(self, tenant_id: str, voice_id: str, checkpoint_id: str) -> VoiceCheckpoint: ...
    async def delete_checkpoint(self, tenant_id: str, voice_id: str, checkpoint_id: str) -> bool: ...


def _row_to_import(row: aiosqlite.Row) -> LongAudioImport:
    return LongAudioImport(
        import_id=row["import_id"],
        tenant_id=row["tenant_id"],
        voice_id=row["voice_id"],
        job_id=row["job_id"],
        filename=row["filename"],
        mime_type=row["mime_type"],
        raw_blob_key=row["raw_blob_key"],
        master_wav_key=row["master_wav_key"],
        duration_sec=float(row["duration_sec"]) if row["duration_sec"] is not None else None,
        total_clips=int(row["total_clips"]),
        approved_clips=int(row["approved_clips"]),
        rejected_clips=int(row["rejected_clips"]),
        status=JobStatus(row["status"]),
        error_code=row["error_code"],
        error_message=row["error_message"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_snapshot(row: aiosqlite.Row) -> CorpusSnapshot:
    return CorpusSnapshot(
        snapshot_id=row["snapshot_id"],
        tenant_id=row["tenant_id"],
        voice_id=row["voice_id"],
        schema_version=row["schema_version"],
        clip_count=int(row["clip_count"]),
        total_duration_sec=float(row["total_duration_sec"]),
        manifest_blob_key=row["manifest_blob_key"],
        manifest_sha256=row["manifest_sha256"],
        exporters=CorpusSnapshotExporters.model_validate_json(row["exporters_json"]),
        status=CorpusSnapshotStatus(row["status"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_checkpoint(row: aiosqlite.Row) -> VoiceCheckpoint:
    return VoiceCheckpoint(
        checkpoint_id=row["checkpoint_id"],
        tenant_id=row["tenant_id"],
        voice_id=row["voice_id"],
        job_id=row["job_id"],
        snapshot_id=row["snapshot_id"],
        engine=row["engine"],
        base_model_id=row["base_model_id"],
        artifact_key=row["artifact_key"],
        artifact_sha256=row["artifact_sha256"],
        artifact_size_bytes=int(row["artifact_size_bytes"]),
        metrics=VoiceCheckpointMetrics.model_validate_json(row["metrics_json"]),
        is_active=bool(row["is_active"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class SQLiteTrainingRepository:
    """SQLite WAL implementation of TrainingRepository using PG-portable ANSI SQL."""

    def __init__(self, db: SQLiteConnectionManager) -> None:
        self._db = db
        self._migrated = False

    async def initialize(self) -> None:
        """Idempotently create Phase 2 tables and migrate voice_samples curation columns."""
        await self._db.ensure_schema()
        if self._migrated:
            return
        async with self._db.connect() as conn:
            await conn.executescript(_TRAINING_SCHEMA_SQL)
            cursor = await conn.execute("PRAGMA table_info(voice_samples)")
            existing_cols = {row["name"] for row in await cursor.fetchall()}
            for col_name, col_def in _VOICE_SAMPLES_MIGRATIONS:
                if col_name not in existing_cols:
                    await conn.execute(f"ALTER TABLE voice_samples ADD COLUMN {col_name} {col_def}")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_voice_samples_review "
                "ON voice_samples(tenant_id, voice_id, review_status)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_voice_samples_import "
                "ON voice_samples(tenant_id, voice_id, source_import_id)"
            )
            await conn.commit()
        self._migrated = True

    async def create_import(self, record: LongAudioImport) -> LongAudioImport:
        await self.initialize()
        try:
            async with self._db.connect() as conn:
                await conn.execute(
                    "INSERT INTO long_audio_imports ("
                    "import_id, tenant_id, voice_id, job_id, filename, mime_type, "
                    "raw_blob_key, master_wav_key, duration_sec, total_clips, "
                    "approved_clips, rejected_clips, status, error_code, "
                    "error_message, created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.import_id, record.tenant_id, record.voice_id, record.job_id,
                        record.filename, record.mime_type, record.raw_blob_key,
                        record.master_wav_key, record.duration_sec, record.total_clips,
                        record.approved_clips, record.rejected_clips, record.status.value,
                        record.error_code, record.error_message,
                        record.created_at.isoformat(), record.updated_at.isoformat(),
                    ),
                )
                await conn.commit()
        except sqlite3.IntegrityError as exc:
            raise RawTTSError(ErrorCode.VOICE_NOT_FOUND, f"Cannot create import {record.import_id}: {exc}") from exc
        return record

    async def get_import(self, tenant_id: str, voice_id: str, import_id: str) -> LongAudioImport | None:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM long_audio_imports WHERE tenant_id = ? AND voice_id = ? AND import_id = ?",
                (tenant_id, voice_id, import_id),
            )
            row = await cur.fetchone()
        return _row_to_import(row) if row is not None else None

    async def list_imports(self, tenant_id: str, voice_id: str) -> list[LongAudioImport]:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM long_audio_imports WHERE tenant_id = ? AND voice_id = ? ORDER BY created_at DESC",
                (tenant_id, voice_id),
            )
            rows = await cur.fetchall()
        return [_row_to_import(row) for row in rows]

    async def update_import(self, record: LongAudioImport) -> LongAudioImport:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "UPDATE long_audio_imports SET "
                "master_wav_key = ?, duration_sec = ?, total_clips = ?, "
                "approved_clips = ?, rejected_clips = ?, status = ?, "
                "error_code = ?, error_message = ?, updated_at = ? "
                "WHERE import_id = ? AND tenant_id = ? AND voice_id = ?",
                (
                    record.master_wav_key, record.duration_sec, record.total_clips,
                    record.approved_clips, record.rejected_clips, record.status.value,
                    record.error_code, record.error_message, record.updated_at.isoformat(),
                    record.import_id, record.tenant_id, record.voice_id,
                ),
            )
            if cur.rowcount == 0:
                raise RawTTSError(ErrorCode.IMPORT_NOT_FOUND, f"Long-audio import not found: {record.import_id}")
            await conn.commit()
        return record

    async def insert_corpus_samples(self, samples: list[VoiceSample]) -> list[VoiceSample]:
        await self.initialize()
        if not samples:
            return []
        async with self._db.connect() as conn:
            await conn.executemany(
                "INSERT INTO voice_samples ("
                "sample_id, tenant_id, voice_id, prompt_id, style_tag, title, "
                "transcript, audio_key, sha256, duration_sec, sample_rate, "
                "snr_db, lufs, peak_dbfs, is_primary, source_import_id, "
                "review_status, asr_confidence, start_ms, end_ms, speaker_label, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        s.sample_id, s.tenant_id, s.voice_id, s.prompt_id, s.style_tag, s.title,
                        s.transcript, s.audio_key, s.sha256, s.duration_sec, s.sample_rate,
                        s.snr_db, s.lufs, s.peak_dbfs, 1 if s.is_primary else 0,
                        s.source_import_id, s.review_status.value, s.asr_confidence,
                        s.start_ms, s.end_ms, s.speaker_label, s.created_at.isoformat(),
                    )
                    for s in samples
                ],
            )
            await conn.commit()
        return samples

    async def list_samples_filtered(
        self,
        tenant_id: str,
        voice_id: str,
        *,
        review_status: SampleReviewStatus | None = None,
        source_import_id: str | None = None,
    ) -> list[VoiceSample]:
        await self.initialize()
        clauses = ["tenant_id = ?", "voice_id = ?"]
        params: list[object] = [tenant_id, voice_id]
        if review_status is not None:
            clauses.append("review_status = ?")
            params.append(review_status.value)
        if source_import_id is not None:
            clauses.append("source_import_id = ?")
            params.append(source_import_id)
        async with self._db.connect() as conn:
            cur = await conn.execute(
                f"SELECT * FROM voice_samples WHERE {' AND '.join(clauses)} "
                "ORDER BY is_primary DESC, COALESCE(start_ms, 0) ASC, prompt_id ASC, created_at ASC",
                params,
            )
            rows = await cur.fetchall()
        return [_row_to_sample(row) for row in rows]

    async def update_sample_curation(
        self,
        tenant_id: str,
        voice_id: str,
        sample_id: str,
        *,
        transcript: str | None = None,
        review_status: SampleReviewStatus | None = None,
    ) -> VoiceSample:
        await self.initialize()
        sets: list[str] = []
        params: list[object] = []
        if transcript is not None:
            sets.append("transcript = ?")
            params.append(transcript.strip())
        if review_status is not None:
            sets.append("review_status = ?")
            params.append(review_status.value)
        async with self._db.connect() as conn:
            if sets:
                params.extend([tenant_id, voice_id, sample_id])
                cur = await conn.execute(
                    f"UPDATE voice_samples SET {', '.join(sets)} "
                    "WHERE tenant_id = ? AND voice_id = ? AND sample_id = ?",
                    params,
                )
                if cur.rowcount == 0:
                    raise RawTTSError(ErrorCode.SAMPLE_NOT_FOUND, f"Voice sample not found: {sample_id}")
                await conn.commit()
            row_cur = await conn.execute(
                "SELECT * FROM voice_samples WHERE tenant_id = ? AND voice_id = ? AND sample_id = ?",
                (tenant_id, voice_id, sample_id),
            )
            row = await row_cur.fetchone()
        if row is None:
            raise RawTTSError(ErrorCode.SAMPLE_NOT_FOUND, f"Voice sample not found: {sample_id}")
        return _row_to_sample(row)

    async def bulk_update_sample_review(
        self,
        tenant_id: str,
        voice_id: str,
        *,
        target_status: SampleReviewStatus,
        sample_ids: list[str] | None = None,
        source_import_id: str | None = None,
        min_snr_db: float | None = None,
        min_asr_confidence: float | None = None,
    ) -> int:
        await self.initialize()
        clauses = ["tenant_id = ?", "voice_id = ?"]
        params: list[object] = [target_status.value, tenant_id, voice_id]
        if sample_ids is not None:
            if not sample_ids:
                return 0
            clauses.append(f"sample_id IN ({','.join('?' for _ in sample_ids)})")
            params.extend(sample_ids)
        if source_import_id is not None:
            clauses.append("source_import_id = ?")
            params.append(source_import_id)
        if min_snr_db is not None:
            clauses.append("snr_db >= ?")
            params.append(min_snr_db)
        if min_asr_confidence is not None:
            clauses.append("asr_confidence IS NOT NULL AND asr_confidence >= ?")
            params.append(min_asr_confidence)
        if target_status == SampleReviewStatus.APPROVED:
            clauses.append("review_status != 'rejected'")

        async with self._db.connect() as conn:
            cur = await conn.execute(
                f"UPDATE voice_samples SET review_status = ? WHERE {' AND '.join(clauses)}",
                params,
            )
            updated = int(cur.rowcount)
            await conn.commit()
        return updated

    async def create_snapshot(self, snapshot: CorpusSnapshot) -> CorpusSnapshot:
        await self.initialize()
        async with self._db.connect() as conn:
            await conn.execute(
                "INSERT INTO corpus_snapshots ("
                "snapshot_id, tenant_id, voice_id, schema_version, clip_count, "
                "total_duration_sec, manifest_blob_key, manifest_sha256, "
                "exporters_json, status, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    snapshot.snapshot_id, snapshot.tenant_id, snapshot.voice_id,
                    snapshot.schema_version, snapshot.clip_count, snapshot.total_duration_sec,
                    snapshot.manifest_blob_key, snapshot.manifest_sha256,
                    snapshot.exporters.model_dump_json(), snapshot.status.value,
                    snapshot.created_at.isoformat(),
                ),
            )
            await conn.commit()
        return snapshot

    async def get_snapshot(self, tenant_id: str, voice_id: str, snapshot_id: str) -> CorpusSnapshot | None:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM corpus_snapshots WHERE tenant_id = ? AND voice_id = ? AND snapshot_id = ?",
                (tenant_id, voice_id, snapshot_id),
            )
            row = await cur.fetchone()
        return _row_to_snapshot(row) if row is not None else None

    async def list_snapshots(self, tenant_id: str, voice_id: str) -> list[CorpusSnapshot]:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM corpus_snapshots WHERE tenant_id = ? AND voice_id = ? ORDER BY created_at DESC",
                (tenant_id, voice_id),
            )
            rows = await cur.fetchall()
        return [_row_to_snapshot(row) for row in rows]

    async def create_checkpoint(self, checkpoint: VoiceCheckpoint) -> VoiceCheckpoint:
        await self.initialize()
        async with self._db.connect() as conn:
            await conn.execute(
                "INSERT INTO voice_checkpoints ("
                "checkpoint_id, tenant_id, voice_id, job_id, snapshot_id, "
                "engine, base_model_id, artifact_key, artifact_sha256, "
                "artifact_size_bytes, metrics_json, is_active, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    checkpoint.checkpoint_id, checkpoint.tenant_id, checkpoint.voice_id,
                    checkpoint.job_id, checkpoint.snapshot_id, checkpoint.engine,
                    checkpoint.base_model_id, checkpoint.artifact_key, checkpoint.artifact_sha256,
                    checkpoint.artifact_size_bytes, checkpoint.metrics.model_dump_json(),
                    1 if checkpoint.is_active else 0, checkpoint.created_at.isoformat(),
                ),
            )
            await conn.commit()
        return checkpoint

    async def get_checkpoint(self, tenant_id: str, voice_id: str, checkpoint_id: str) -> VoiceCheckpoint | None:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM voice_checkpoints WHERE tenant_id = ? AND voice_id = ? AND checkpoint_id = ?",
                (tenant_id, voice_id, checkpoint_id),
            )
            row = await cur.fetchone()
        return _row_to_checkpoint(row) if row is not None else None

    async def list_checkpoints(self, tenant_id: str, voice_id: str) -> list[VoiceCheckpoint]:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM voice_checkpoints WHERE tenant_id = ? AND voice_id = ? ORDER BY created_at DESC",
                (tenant_id, voice_id),
            )
            rows = await cur.fetchall()
        return [_row_to_checkpoint(row) for row in rows]

    async def activate_checkpoint(self, tenant_id: str, voice_id: str, checkpoint_id: str) -> VoiceCheckpoint:
        await self.initialize()
        existing = await self.get_checkpoint(tenant_id, voice_id, checkpoint_id)
        if existing is None:
            raise RawTTSError(ErrorCode.CHECKPOINT_NOT_FOUND, f"Checkpoint not found: {checkpoint_id}")
        async with self._db.connect() as conn:
            await conn.execute(
                "UPDATE voice_checkpoints SET is_active = 0 WHERE tenant_id = ? AND voice_id = ?",
                (tenant_id, voice_id),
            )
            await conn.execute(
                "UPDATE voice_checkpoints SET is_active = 1 WHERE tenant_id = ? AND voice_id = ? AND checkpoint_id = ?",
                (tenant_id, voice_id, checkpoint_id),
            )
            await conn.execute(
                "UPDATE voices SET phase2_lora_artifact_key = ?, updated_at = ? WHERE tenant_id = ? AND voice_id = ?",
                (existing.artifact_key, utc_now().isoformat(), tenant_id, voice_id),
            )
            await conn.commit()
        existing.is_active = True
        return existing

    async def delete_checkpoint(self, tenant_id: str, voice_id: str, checkpoint_id: str) -> bool:
        await self.initialize()
        existing = await self.get_checkpoint(tenant_id, voice_id, checkpoint_id)
        if existing is None:
            return False
        async with self._db.connect() as conn:
            await conn.execute(
                "DELETE FROM voice_checkpoints WHERE tenant_id = ? AND voice_id = ? AND checkpoint_id = ?",
                (tenant_id, voice_id, checkpoint_id),
            )
            if existing.is_active:
                await conn.execute(
                    "UPDATE voices SET phase2_lora_artifact_key = NULL, updated_at = ? WHERE tenant_id = ? AND voice_id = ?",
                    (utc_now().isoformat(), tenant_id, voice_id),
                )
            await conn.commit()
        return True
