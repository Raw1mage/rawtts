"""SingingRepository protocol and SQLite WAL implementation (A41 leaf)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Protocol, runtime_checkable

import aiosqlite

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import JobKind, JobStatus, ProviderName, SingingArtifact, SingingJob
from app.storage.repository import SQLiteConnectionManager

_SINGING_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS singing_jobs (
    singing_job_id      TEXT PRIMARY KEY,
    job_id              TEXT NOT NULL,
    tenant_id           TEXT NOT NULL,
    voice_id            TEXT NOT NULL,
    kind                TEXT NOT NULL,
    mode                TEXT NOT NULL,
    provider            TEXT NOT NULL,
    engine_chain_json   TEXT NOT NULL DEFAULT '[]',
    stage               TEXT NOT NULL DEFAULT 'queued',
    status              TEXT NOT NULL DEFAULT 'queued',
    progress_seq        INTEGER NOT NULL DEFAULT 0,
    pitch_shift_applied INTEGER,
    lyrics              TEXT,
    style_prompt        TEXT,
    params_json         TEXT NOT NULL DEFAULT '{}',
    error_code          TEXT,
    error_message       TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_singing_jobs_tenant_voice
    ON singing_jobs (tenant_id, voice_id, created_at DESC);

CREATE TABLE IF NOT EXISTS singing_artifacts (
    artifact_id         TEXT PRIMARY KEY,
    singing_job_id      TEXT NOT NULL,
    tenant_id           TEXT NOT NULL,
    role                TEXT NOT NULL,
    blob_key            TEXT NOT NULL,
    sha256              TEXT NOT NULL,
    size_bytes          INTEGER NOT NULL,
    sample_rate         INTEGER NOT NULL,
    channels            INTEGER NOT NULL,
    duration_sec        REAL NOT NULL,
    lufs_integrated     REAL,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_singing_artifacts_job
    ON singing_artifacts (singing_job_id, role);
"""

_PHASE3C_CORPUS_TABLES: tuple[str, ...] = ("long_audio_imports", "corpus_snapshots")


@runtime_checkable
class SingingRepository(Protocol):
    """Persistence contract for Phase 3A/3B singing jobs and stem artifacts."""

    async def initialize(self) -> None: ...
    async def create_job(self, job: SingingJob) -> SingingJob: ...
    async def get_job(self, tenant_id: str, singing_job_id: str) -> SingingJob | None: ...
    async def list_jobs(
        self,
        tenant_id: str,
        voice_id: str,
        *,
        kind: JobKind | None = None,
    ) -> list[SingingJob]: ...
    async def update_job(self, job: SingingJob) -> SingingJob: ...
    async def add_artifact(self, artifact: SingingArtifact) -> SingingArtifact: ...
    async def list_artifacts(
        self, tenant_id: str, singing_job_id: str
    ) -> list[SingingArtifact]: ...


def _row_to_singing_job(row: aiosqlite.Row) -> SingingJob:
    raw_chain = json.loads(row["engine_chain_json"] or "[]")
    raw_params = json.loads(row["params_json"] or "{}")
    return SingingJob(
        singing_job_id=row["singing_job_id"],
        job_id=row["job_id"],
        tenant_id=row["tenant_id"],
        voice_id=row["voice_id"],
        kind=JobKind(row["kind"]),
        mode=row["mode"],
        provider=ProviderName(row["provider"]),
        engine_chain=[str(x) for x in raw_chain] if isinstance(raw_chain, list) else [],
        stage=row["stage"],
        status=JobStatus(row["status"]),
        progress_seq=int(row["progress_seq"]),
        pitch_shift_applied=(
            int(row["pitch_shift_applied"])
            if row["pitch_shift_applied"] is not None
            else None
        ),
        lyrics=row["lyrics"],
        style_prompt=row["style_prompt"],
        params_json=raw_params if isinstance(raw_params, dict) else {},
        error_code=row["error_code"],
        error_message=row["error_message"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_artifact(row: aiosqlite.Row) -> SingingArtifact:
    return SingingArtifact(
        artifact_id=row["artifact_id"],
        singing_job_id=row["singing_job_id"],
        tenant_id=row["tenant_id"],
        role=row["role"],
        blob_key=row["blob_key"],
        sha256=row["sha256"],
        size_bytes=int(row["size_bytes"]),
        sample_rate=int(row["sample_rate"]),
        channels=int(row["channels"]),
        duration_sec=float(row["duration_sec"]),
        lufs_integrated=(
            float(row["lufs_integrated"]) if row["lufs_integrated"] is not None else None
        ),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class SQLiteSingingRepository:
    """SQLite WAL implementation of SingingRepository using PG-portable ANSI SQL."""

    def __init__(self, db: SQLiteConnectionManager) -> None:
        self._db = db
        self._migrated = False

    async def initialize(self) -> None:
        """Idempotently create singing tables and apply Phase 3C corpus_type migration hook."""
        await self._db.ensure_schema()
        if self._migrated:
            return
        async with self._db.connect() as conn:
            await conn.executescript(_SINGING_SCHEMA_SQL)
            for table in _PHASE3C_CORPUS_TABLES:
                tbl_cur = await conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                )
                if await tbl_cur.fetchone() is None:
                    continue
                info_cur = await conn.execute(f"PRAGMA table_info({table})")
                cols = {r["name"] for r in await info_cur.fetchall()}
                if "corpus_type" not in cols:
                    await conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN corpus_type TEXT NOT NULL DEFAULT 'speech'"
                    )
            await conn.commit()
        self._migrated = True

    async def create_job(self, job: SingingJob) -> SingingJob:
        await self.initialize()
        try:
            async with self._db.connect() as conn:
                await conn.execute(
                    "INSERT INTO singing_jobs ("
                    "singing_job_id, job_id, tenant_id, voice_id, kind, mode, provider, "
                    "engine_chain_json, stage, status, progress_seq, pitch_shift_applied, "
                    "lyrics, style_prompt, params_json, error_code, error_message, "
                    "created_at, updated_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job.singing_job_id,
                        job.job_id,
                        job.tenant_id,
                        job.voice_id,
                        job.kind.value,
                        job.mode,
                        job.provider.value,
                        json.dumps(job.engine_chain, ensure_ascii=False),
                        job.stage,
                        job.status.value,
                        job.progress_seq,
                        job.pitch_shift_applied,
                        job.lyrics,
                        job.style_prompt,
                        json.dumps(job.params_json, ensure_ascii=False),
                        job.error_code,
                        job.error_message,
                        job.created_at.isoformat(),
                        job.updated_at.isoformat(),
                    ),
                )
                await conn.commit()
        except sqlite3.Error as exc:
            raise RawTTSError(
                ErrorCode.STORAGE_IO_ERROR,
                f"Failed to persist singing job {job.singing_job_id}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc
        return job

    async def get_job(self, tenant_id: str, singing_job_id: str) -> SingingJob | None:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM singing_jobs WHERE tenant_id = ? AND singing_job_id = ?",
                (tenant_id, singing_job_id),
            )
            row = await cur.fetchone()
        return _row_to_singing_job(row) if row is not None else None

    async def list_jobs(
        self,
        tenant_id: str,
        voice_id: str,
        *,
        kind: JobKind | None = None,
    ) -> list[SingingJob]:
        await self.initialize()
        clauses = ["tenant_id = ?", "voice_id = ?"]
        params: list[object] = [tenant_id, voice_id]
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind.value)
        async with self._db.connect() as conn:
            cur = await conn.execute(
                f"SELECT * FROM singing_jobs WHERE {' AND '.join(clauses)} "
                "ORDER BY created_at DESC",
                params,
            )
            rows = await cur.fetchall()
        return [_row_to_singing_job(row) for row in rows]

    async def update_job(self, job: SingingJob) -> SingingJob:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "UPDATE singing_jobs SET "
                "engine_chain_json = ?, stage = ?, status = ?, progress_seq = ?, "
                "pitch_shift_applied = ?, error_code = ?, error_message = ?, updated_at = ? "
                "WHERE singing_job_id = ? AND tenant_id = ?",
                (
                    json.dumps(job.engine_chain, ensure_ascii=False),
                    job.stage,
                    job.status.value,
                    job.progress_seq,
                    job.pitch_shift_applied,
                    job.error_code,
                    job.error_message,
                    job.updated_at.isoformat(),
                    job.singing_job_id,
                    job.tenant_id,
                ),
            )
            if cur.rowcount == 0:
                raise RawTTSError(
                    ErrorCode.SINGING_JOB_NOT_FOUND,
                    f"Singing job not found: {job.singing_job_id}",
                    outcome=OutcomeClass.NOT_RUN,
                )
            await conn.commit()
        return job

    async def add_artifact(self, artifact: SingingArtifact) -> SingingArtifact:
        await self.initialize()
        try:
            async with self._db.connect() as conn:
                await conn.execute(
                    "INSERT INTO singing_artifacts ("
                    "artifact_id, singing_job_id, tenant_id, role, blob_key, sha256, "
                    "size_bytes, sample_rate, channels, duration_sec, lufs_integrated, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        artifact.artifact_id,
                        artifact.singing_job_id,
                        artifact.tenant_id,
                        artifact.role,
                        artifact.blob_key,
                        artifact.sha256,
                        artifact.size_bytes,
                        artifact.sample_rate,
                        artifact.channels,
                        artifact.duration_sec,
                        artifact.lufs_integrated,
                        artifact.created_at.isoformat(),
                    ),
                )
                await conn.commit()
        except sqlite3.Error as exc:
            raise RawTTSError(
                ErrorCode.STORAGE_IO_ERROR,
                f"Failed to persist singing artifact {artifact.artifact_id}: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc
        return artifact

    async def list_artifacts(
        self, tenant_id: str, singing_job_id: str
    ) -> list[SingingArtifact]:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM singing_artifacts "
                "WHERE tenant_id = ? AND singing_job_id = ? "
                "ORDER BY created_at ASC",
                (tenant_id, singing_job_id),
            )
            rows = await cur.fetchall()
        return [_row_to_artifact(row) for row in rows]
