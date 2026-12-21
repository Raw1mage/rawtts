"""MeetingRepository protocol and SQLite WAL implementation (A41 leaf)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

import aiosqlite
from pydantic import BaseModel, Field

from app.errors import ErrorCode, RawTTSError
from app.storage.repository import SQLiteConnectionManager


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MeetingSourceMode(StrEnum):
    MIC, MIC_AND_TAB = "mic", "mic_and_tab"


class MeetingStatus(StrEnum):
    CREATED, RECORDING, PAUSED = "created", "recording", "paused"
    FINALIZING, COMPLETED, FAILED = "finalizing", "completed", "failed"


class AgentTurnStatus(StrEnum):
    RUNNING, OK, EMPTY = "running", "ok", "empty"
    FAILED, ABORTED, INDETERMINATE = "failed", "aborted", "indeterminate"


class MeetingRecord(BaseModel):
    meeting_id: str
    tenant_id: str
    title: str
    status: MeetingStatus = MeetingStatus.CREATED
    source_mode: MeetingSourceMode = MeetingSourceMode.MIC
    asr_provider: str = "mock"
    agent_provider: str = "mock"
    cmsgw_session_id: str | None = None
    audio_blob_key: str | None = None
    audio_sha256: str | None = None
    duration_ms: int = 0
    deck_revision: int = 0
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None

    def to_api_dict(self, *, audio_download_url: str | None = None) -> dict[str, Any]:
        return {
            "meeting_id": self.meeting_id, "tenant_id": self.tenant_id, "title": self.title,
            "status": self.status.value, "source_mode": self.source_mode.value,
            "asr_provider": self.asr_provider, "agent_provider": self.agent_provider,
            "cmsgw_session_id": self.cmsgw_session_id, "audio_blob_key": self.audio_blob_key,
            "audio_download_url": audio_download_url, "audio_sha256": self.audio_sha256,
            "duration_ms": self.duration_ms, "deck_revision": self.deck_revision,
            "error_code": self.error_code, "error_message": self.error_message,
            "created_at": self.created_at.isoformat(), "updated_at": self.updated_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
        }


class UtteranceRecord(BaseModel):
    utterance_id: str
    meeting_id: str
    tenant_id: str
    seq: int
    speaker_label: str
    start_ms: int
    end_ms: int
    text: str
    confidence: float = 0.95
    coalesced_turn_id: str | None = None
    created_at: datetime = Field(default_factory=utcnow)

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "event_seq": self.seq, "meeting_id": self.meeting_id, "utterance_id": self.utterance_id,
            "speaker_label": self.speaker_label, "start_ms": self.start_ms, "end_ms": self.end_ms,
            "is_final": True, "text": self.text, "confidence": self.confidence,
            "emitted_at": self.created_at.isoformat(),
        }


class SlideRecord(BaseModel):
    meeting_id: str
    slide_id: str
    tenant_id: str
    order_index: int
    title: str
    body_html: str
    speaker_notes: str = ""
    layout_hint: str = "two_column"
    source_utterance_ids: list[str] = Field(default_factory=list)
    revision: int = 1
    deleted: bool = False
    updated_at: datetime = Field(default_factory=utcnow)

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "meeting_id": self.meeting_id, "slide_id": self.slide_id, "order_index": self.order_index,
            "title": self.title, "body_html": self.body_html, "speaker_notes": self.speaker_notes,
            "layout_hint": self.layout_hint, "source_utterance_ids": list(self.source_utterance_ids),
            "revision": self.revision, "updated_at": self.updated_at.isoformat(),
        }


class AgentTurnRecord(BaseModel):
    turn_id: str
    meeting_id: str
    tenant_id: str
    turn_seq: int
    cmsgw_session_id: str | None = None
    utterance_ids: list[str] = Field(default_factory=list)
    status: AgentTurnStatus = AgentTurnStatus.RUNNING
    patches_applied: int = 0
    sanitization_warnings: list[str] = Field(default_factory=list)
    latency_ms: int | None = None
    error_code: str | None = None
    started_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None


_MEETING_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meetings (
    meeting_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, title TEXT NOT NULL,
    status TEXT NOT NULL, source_mode TEXT NOT NULL, asr_provider TEXT NOT NULL,
    agent_provider TEXT NOT NULL, cmsgw_session_id TEXT, audio_blob_key TEXT,
    audio_sha256 TEXT, duration_ms INTEGER NOT NULL DEFAULT 0,
    deck_revision INTEGER NOT NULL DEFAULT 0, error_code TEXT, error_message TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, ended_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_meetings_tenant_created ON meetings (tenant_id, created_at DESC);
CREATE TABLE IF NOT EXISTS meeting_utterances (
    utterance_id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
    tenant_id TEXT NOT NULL, seq INTEGER NOT NULL, speaker_label TEXT NOT NULL,
    start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, text TEXT NOT NULL,
    confidence REAL NOT NULL, coalesced_turn_id TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meeting_utterances_meeting_seq ON meeting_utterances (meeting_id, seq ASC);
CREATE TABLE IF NOT EXISTS meeting_slides (
    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
    slide_id TEXT NOT NULL, tenant_id TEXT NOT NULL, order_index INTEGER NOT NULL,
    title TEXT NOT NULL, body_html TEXT NOT NULL, speaker_notes TEXT NOT NULL DEFAULT '',
    layout_hint TEXT NOT NULL DEFAULT 'two_column',
    source_utterance_ids_json TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL DEFAULT 1, deleted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL, PRIMARY KEY (meeting_id, slide_id)
);
CREATE INDEX IF NOT EXISTS idx_meeting_slides_meeting_order ON meeting_slides (meeting_id, deleted, order_index ASC);
CREATE TABLE IF NOT EXISTS meeting_agent_turns (
    turn_id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
    tenant_id TEXT NOT NULL, turn_seq INTEGER NOT NULL, cmsgw_session_id TEXT,
    utterance_ids_json TEXT NOT NULL, status TEXT NOT NULL,
    patches_applied INTEGER NOT NULL DEFAULT 0,
    sanitization_warnings_json TEXT NOT NULL DEFAULT '[]',
    latency_ms INTEGER, error_code TEXT, started_at TEXT NOT NULL, completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_meeting_agent_turns_meeting_seq ON meeting_agent_turns (meeting_id, turn_seq ASC);
"""


@runtime_checkable
class MeetingRepository(Protocol):
    async def initialize(self) -> None: ...
    async def create_meeting(self, meeting: MeetingRecord) -> MeetingRecord: ...
    async def get_meeting(self, tenant_id: str, meeting_id: str) -> MeetingRecord | None: ...
    async def list_meetings(self, tenant_id: str) -> list[MeetingRecord]: ...
    async def update_meeting(self, meeting: MeetingRecord) -> MeetingRecord: ...
    async def delete_meeting(self, tenant_id: str, meeting_id: str) -> bool: ...
    async def add_utterance(self, utterance: UtteranceRecord) -> UtteranceRecord: ...
    async def list_utterances(self, tenant_id: str, meeting_id: str) -> list[UtteranceRecord]: ...
    async def mark_utterances_coalesced(
        self, tenant_id: str, meeting_id: str, utterance_ids: list[str], turn_id: str
    ) -> None: ...
    async def upsert_slides(self, slides: list[SlideRecord]) -> None: ...
    async def list_slides(
        self, tenant_id: str, meeting_id: str, *, include_deleted: bool = False
    ) -> list[SlideRecord]: ...
    async def create_agent_turn(self, turn: AgentTurnRecord) -> AgentTurnRecord: ...
    async def update_agent_turn(self, turn: AgentTurnRecord) -> AgentTurnRecord: ...
    async def list_agent_turns(self, tenant_id: str, meeting_id: str) -> list[AgentTurnRecord]: ...


def _parse_str_list(raw: str | None) -> list[str]:
    val = json.loads(raw or "[]")
    return [str(x) for x in val] if isinstance(val, list) else []


def _row_to_meeting(row: aiosqlite.Row) -> MeetingRecord:
    return MeetingRecord(
        meeting_id=row["meeting_id"], tenant_id=row["tenant_id"], title=row["title"],
        status=MeetingStatus(row["status"]), source_mode=MeetingSourceMode(row["source_mode"]),
        asr_provider=row["asr_provider"], agent_provider=row["agent_provider"],
        cmsgw_session_id=row["cmsgw_session_id"], audio_blob_key=row["audio_blob_key"],
        audio_sha256=row["audio_sha256"], duration_ms=int(row["duration_ms"]),
        deck_revision=int(row["deck_revision"]), error_code=row["error_code"],
        error_message=row["error_message"], created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        ended_at=datetime.fromisoformat(row["ended_at"]) if row["ended_at"] else None,
    )


def _row_to_utterance(row: aiosqlite.Row) -> UtteranceRecord:
    return UtteranceRecord(
        utterance_id=row["utterance_id"], meeting_id=row["meeting_id"], tenant_id=row["tenant_id"],
        seq=int(row["seq"]), speaker_label=row["speaker_label"], start_ms=int(row["start_ms"]),
        end_ms=int(row["end_ms"]), text=row["text"], confidence=float(row["confidence"]),
        coalesced_turn_id=row["coalesced_turn_id"], created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_slide(row: aiosqlite.Row) -> SlideRecord:
    return SlideRecord(
        meeting_id=row["meeting_id"], slide_id=row["slide_id"], tenant_id=row["tenant_id"],
        order_index=int(row["order_index"]), title=row["title"], body_html=row["body_html"],
        speaker_notes=row["speaker_notes"], layout_hint=row["layout_hint"],
        source_utterance_ids=_parse_str_list(row["source_utterance_ids_json"]),
        revision=int(row["revision"]), deleted=bool(row["deleted"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_turn(row: aiosqlite.Row) -> AgentTurnRecord:
    return AgentTurnRecord(
        turn_id=row["turn_id"], meeting_id=row["meeting_id"], tenant_id=row["tenant_id"],
        turn_seq=int(row["turn_seq"]), cmsgw_session_id=row["cmsgw_session_id"],
        utterance_ids=_parse_str_list(row["utterance_ids_json"]),
        status=AgentTurnStatus(row["status"]), patches_applied=int(row["patches_applied"]),
        sanitization_warnings=_parse_str_list(row["sanitization_warnings_json"]),
        latency_ms=int(row["latency_ms"]) if row["latency_ms"] is not None else None,
        error_code=row["error_code"], started_at=datetime.fromisoformat(row["started_at"]),
        completed_at=datetime.fromisoformat(row["completed_at"]) if row["completed_at"] else None,
    )


class SQLiteMeetingRepository:
    """SQLite WAL implementation of MeetingRepository using PG-portable ANSI SQL."""

    def __init__(self, db: SQLiteConnectionManager) -> None:
        self._db = db
        self._initialized = False

    async def initialize(self) -> None:
        await self._db.ensure_schema()
        if self._initialized:
            return
        try:
            async with self._db.connect() as conn:
                await conn.executescript(_MEETING_SCHEMA_SQL)
                await conn.commit()
            self._initialized = True
        except sqlite3.Error as exc:
            raise RawTTSError(ErrorCode.STORAGE_IO_ERROR, f"Meeting schema init failed: {exc}") from exc

    async def _run_write(self, sql: str, params: tuple[Any, ...], err_msg: str) -> int:
        await self.initialize()
        try:
            async with self._db.connect() as conn:
                cur = await conn.execute(sql, params)
                await conn.commit()
                return cur.rowcount
        except sqlite3.Error as exc:
            raise RawTTSError(ErrorCode.STORAGE_IO_ERROR, f"{err_msg}: {exc}") from exc

    async def create_meeting(self, m: MeetingRecord) -> MeetingRecord:
        await self._run_write(
            "INSERT INTO meetings (meeting_id, tenant_id, title, status, source_mode, asr_provider,"
            " agent_provider, cmsgw_session_id, audio_blob_key, audio_sha256, duration_ms,"
            " deck_revision, error_code, error_message, created_at, updated_at, ended_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (m.meeting_id, m.tenant_id, m.title, m.status.value, m.source_mode.value, m.asr_provider,
             m.agent_provider, m.cmsgw_session_id, m.audio_blob_key, m.audio_sha256, m.duration_ms,
             m.deck_revision, m.error_code, m.error_message, m.created_at.isoformat(),
             m.updated_at.isoformat(), m.ended_at.isoformat() if m.ended_at else None),
            "Failed to create meeting",
        )
        return m

    async def get_meeting(self, tenant_id: str, meeting_id: str) -> MeetingRecord | None:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM meetings WHERE tenant_id = ? AND meeting_id = ?", (tenant_id, meeting_id)
            )
            row = await cur.fetchone()
            return _row_to_meeting(row) if row is not None else None

    async def list_meetings(self, tenant_id: str) -> list[MeetingRecord]:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM meetings WHERE tenant_id = ? ORDER BY created_at DESC", (tenant_id,)
            )
            return [_row_to_meeting(row) for row in await cur.fetchall()]

    async def update_meeting(self, m: MeetingRecord) -> MeetingRecord:
        m.updated_at = utcnow()
        updated = await self._run_write(
            "UPDATE meetings SET title = ?, status = ?, cmsgw_session_id = ?, audio_blob_key = ?,"
            " audio_sha256 = ?, duration_ms = ?, deck_revision = ?, error_code = ?,"
            " error_message = ?, updated_at = ?, ended_at = ? WHERE tenant_id = ? AND meeting_id = ?",
            (m.title, m.status.value, m.cmsgw_session_id, m.audio_blob_key, m.audio_sha256,
             m.duration_ms, m.deck_revision, m.error_code, m.error_message, m.updated_at.isoformat(),
             m.ended_at.isoformat() if m.ended_at else None, m.tenant_id, m.meeting_id),
            "Failed to update meeting",
        )
        if updated == 0:
            raise RawTTSError(ErrorCode.MEETING_NOT_FOUND, f"Meeting not found: {m.meeting_id}")
        return m

    async def delete_meeting(self, tenant_id: str, meeting_id: str) -> bool:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "DELETE FROM meetings WHERE tenant_id = ? AND meeting_id = ?", (tenant_id, meeting_id)
            )
            await conn.commit()
            return cur.rowcount > 0

    async def add_utterance(self, u: UtteranceRecord) -> UtteranceRecord:
        await self.initialize()
        async with self._db.connect() as conn:
            await conn.execute(
                "INSERT INTO meeting_utterances (utterance_id, meeting_id, tenant_id, seq,"
                " speaker_label, start_ms, end_ms, text, confidence, coalesced_turn_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (u.utterance_id, u.meeting_id, u.tenant_id, u.seq, u.speaker_label,
                 u.start_ms, u.end_ms, u.text, u.confidence, u.coalesced_turn_id, u.created_at.isoformat()),
            )
            await conn.commit()
        return u

    async def list_utterances(self, tenant_id: str, meeting_id: str) -> list[UtteranceRecord]:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM meeting_utterances WHERE tenant_id = ? AND meeting_id = ? ORDER BY seq ASC",
                (tenant_id, meeting_id),
            )
            return [_row_to_utterance(row) for row in await cur.fetchall()]

    async def mark_utterances_coalesced(
        self, tenant_id: str, meeting_id: str, utterance_ids: list[str], turn_id: str
    ) -> None:
        if not utterance_ids:
            return
        await self.initialize()
        ph = ",".join("?" for _ in utterance_ids)
        async with self._db.connect() as conn:
            await conn.execute(
                f"UPDATE meeting_utterances SET coalesced_turn_id = ? "
                f"WHERE tenant_id = ? AND meeting_id = ? AND utterance_id IN ({ph})",
                (turn_id, tenant_id, meeting_id, *utterance_ids),
            )
            await conn.commit()

    async def upsert_slides(self, slides: list[SlideRecord]) -> None:
        if not slides:
            return
        await self.initialize()
        sql = (
            "INSERT INTO meeting_slides (meeting_id, slide_id, tenant_id, order_index, title,"
            " body_html, speaker_notes, layout_hint, source_utterance_ids_json, revision, deleted, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(meeting_id, slide_id) DO UPDATE SET order_index = excluded.order_index,"
            " title = excluded.title, body_html = excluded.body_html, speaker_notes = excluded.speaker_notes,"
            " layout_hint = excluded.layout_hint, source_utterance_ids_json = excluded.source_utterance_ids_json,"
            " revision = excluded.revision, deleted = excluded.deleted, updated_at = excluded.updated_at"
        )
        async with self._db.connect() as conn:
            for s in slides:
                await conn.execute(sql, (
                    s.meeting_id, s.slide_id, s.tenant_id, s.order_index, s.title, s.body_html,
                    s.speaker_notes, s.layout_hint, json.dumps(s.source_utterance_ids, ensure_ascii=False),
                    s.revision, 1 if s.deleted else 0, s.updated_at.isoformat(),
                ))
            await conn.commit()

    async def list_slides(
        self, tenant_id: str, meeting_id: str, *, include_deleted: bool = False
    ) -> list[SlideRecord]:
        await self.initialize()
        where_del = "" if include_deleted else "AND deleted = 0"
        async with self._db.connect() as conn:
            cur = await conn.execute(
                f"SELECT * FROM meeting_slides WHERE tenant_id = ? AND meeting_id = ? {where_del}"
                " ORDER BY order_index ASC, slide_id ASC",
                (tenant_id, meeting_id),
            )
            return [_row_to_slide(row) for row in await cur.fetchall()]

    async def create_agent_turn(self, t: AgentTurnRecord) -> AgentTurnRecord:
        await self.initialize()
        async with self._db.connect() as conn:
            await conn.execute(
                "INSERT INTO meeting_agent_turns (turn_id, meeting_id, tenant_id, turn_seq,"
                " cmsgw_session_id, utterance_ids_json, status, patches_applied,"
                " sanitization_warnings_json, latency_ms, error_code, started_at, completed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (t.turn_id, t.meeting_id, t.tenant_id, t.turn_seq, t.cmsgw_session_id,
                 json.dumps(t.utterance_ids), t.status.value, t.patches_applied,
                 json.dumps(t.sanitization_warnings, ensure_ascii=False), t.latency_ms,
                 t.error_code, t.started_at.isoformat(),
                 t.completed_at.isoformat() if t.completed_at else None),
            )
            await conn.commit()
        return t

    async def update_agent_turn(self, t: AgentTurnRecord) -> AgentTurnRecord:
        await self.initialize()
        async with self._db.connect() as conn:
            await conn.execute(
                "UPDATE meeting_agent_turns SET cmsgw_session_id = ?, status = ?, patches_applied = ?,"
                " sanitization_warnings_json = ?, latency_ms = ?, error_code = ?, completed_at = ?"
                " WHERE tenant_id = ? AND turn_id = ?",
                (t.cmsgw_session_id, t.status.value, t.patches_applied,
                 json.dumps(t.sanitization_warnings, ensure_ascii=False), t.latency_ms,
                 t.error_code, t.completed_at.isoformat() if t.completed_at else None,
                 t.tenant_id, t.turn_id),
            )
            await conn.commit()
        return t

    async def list_agent_turns(self, tenant_id: str, meeting_id: str) -> list[AgentTurnRecord]:
        await self.initialize()
        async with self._db.connect() as conn:
            cur = await conn.execute(
                "SELECT * FROM meeting_agent_turns WHERE tenant_id = ? AND meeting_id = ? ORDER BY turn_seq ASC",
                (tenant_id, meeting_id),
            )
            return [_row_to_turn(row) for row in await cur.fetchall()]
