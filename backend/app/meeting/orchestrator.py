"""MeetingOrchestratorFacade coordinating WS ingest, streaming ASR, serialized agent turns, and SSE (A3 facade)."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.meeting.asr_protocol import StreamingAsrSession, StreamingAsrSessionConfig, TranscriptEvent
from app.meeting.asr_router import StreamingAsrRouter
from app.meeting.cmsgw_client import AgentSlideProvider, CmsgwExtAgentClient, CmsgwExtConfig, MockSlideAgentProvider
from app.meeting.coalescer import CoalescedBatch, CoalescerConfig, TranscriptCoalescer
from app.meeting.slide_sanitizer import apply_slide_patches, parse_patch_batch
from app.meeting.ws_ingest import AudioFrameHeader, MeetingWsIngestHandler
from app.storage.blob_store import BlobStore
from app.storage.meeting_repo import (
    AgentTurnRecord, AgentTurnStatus, MeetingRecord, MeetingRepository,
    MeetingSourceMode, MeetingStatus, UtteranceRecord, utcnow,
)

_SSE_HISTORY_LIMIT = 200
_SSE_KEEPALIVE_SEC = 20.0


@dataclass
class ActiveMeetingRuntime:
    """Single-owner runtime state for one live meeting session."""

    meeting_id: str
    tenant_id: str
    coalescer: TranscriptCoalescer
    language_hints: tuple[str, ...] = ("zh-TW", "en-US")
    diarization_enabled: bool = True
    max_speakers: int = 6
    agent_turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    coalesce_wake: asyncio.Event = field(default_factory=asyncio.Event)
    event_seq: int = 0
    utterance_seq: int = 0
    turn_seq: int = 0
    ws_active: bool = False
    stopping: bool = False
    debounce_task: asyncio.Task[None] | None = None
    inflight_turn_task: asyncio.Task[None] | None = None
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    history: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=_SSE_HISTORY_LIMIT))


class MeetingOrchestratorFacade:
    """Facade coordinating live meeting capture, ASR events, turn-locked agent updates, and SSE fan-out."""

    def __init__(
        self, *, meeting_repo: MeetingRepository, blob_store: BlobStore,
        asr_router: StreamingAsrRouter | None = None,
        agent_providers: Mapping[str, AgentSlideProvider] | None = None,
        default_agent_provider: str | None = None, coalescer_config: CoalescerConfig | None = None,
        ws_ingest: MeetingWsIngestHandler | None = None, sse_keepalive_sec: float = _SSE_KEEPALIVE_SEC,
    ) -> None:
        self._repo, self._blob_store = meeting_repo, blob_store
        self._asr_router = asr_router if asr_router is not None else StreamingAsrRouter()
        self._coalescer_config = coalescer_config or CoalescerConfig.from_env()
        self._ws_ingest = ws_ingest if ws_ingest is not None else MeetingWsIngestHandler(blob_store)
        self._sse_keepalive_sec = max(0.5, sse_keepalive_sec)
        providers: dict[str, AgentSlideProvider] = {
            "mock": MockSlideAgentProvider(), "cmsgw": CmsgwExtAgentClient(CmsgwExtConfig.from_env()),
        }
        if agent_providers:
            providers.update(agent_providers)
        self._agent_providers = providers
        self._default_agent = (
            default_agent_provider if default_agent_provider is not None
            else os.environ.get("RAWTTS_MEETING_AGENT_PROVIDER", "mock").strip().lower() or "mock"
        )
        self._runtimes: dict[str, ActiveMeetingRuntime] = {}

    def provider_summary(self) -> dict[str, Any]:
        return {
            "default_asr_provider": self._asr_router.default_provider.value,
            "default_agent_provider": self._default_agent,
            "asr_providers": self._asr_router.provider_status(),
            "agent_providers": [
                {"provider": k, "configured": v.is_configured()} for k, v in sorted(self._agent_providers.items())
            ],
        }

    def _resolve_agent(self, name: str | None) -> AgentSlideProvider:
        target = (name or self._default_agent).strip().lower()
        provider = self._agent_providers.get(target)
        if provider is None or not provider.is_configured():
            raise RawTTSError(
                ErrorCode.CMSGW_UNCONFIGURED,
                f"Agent provider '{target}' is not configured; silent fallback to mock is disabled.",
                details={"agent_provider": target, "fallback_used": False},
            )
        return provider

    def _runtime(self, meeting: MeetingRecord, **kw: Any) -> ActiveMeetingRuntime:
        rt = self._runtimes.get(meeting.meeting_id)
        if rt is None:
            rt = ActiveMeetingRuntime(
                meeting_id=meeting.meeting_id, tenant_id=meeting.tenant_id,
                coalescer=TranscriptCoalescer(meeting.meeting_id, self._coalescer_config), **kw,
            )
            self._runtimes[meeting.meeting_id] = rt
        return rt

    def _meeting_dict(self, m: MeetingRecord) -> dict[str, Any]:
        return m.to_api_dict(
            audio_download_url=self._blob_store.sign_url(m.audio_blob_key) if m.audio_blob_key else None
        )

    async def _emit(self, rt: ActiveMeetingRuntime, event_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        rt.event_seq += 1
        env = {"event": event_name, "event_seq": rt.event_seq, "meeting_id": rt.meeting_id,
               "emitted_at": utcnow().isoformat(), "payload": payload}
        rt.history.append(env)
        for q in list(rt.subscribers):
            if q.full():
                try: q.get_nowait()
                except asyncio.QueueEmpty: pass
            try: q.put_nowait(env)
            except asyncio.QueueFull: pass
        return env

    async def _set_meeting_state(
        self, rt: ActiveMeetingRuntime, meeting: MeetingRecord, status: MeetingStatus, *, ended: bool = False
    ) -> dict[str, Any]:
        meeting.status = status
        if ended:
            meeting.ended_at = meeting.ended_at or utcnow()
        await self._repo.update_meeting(meeting)
        payload = self._meeting_dict(meeting)
        await self._emit(rt, "meeting.state", payload)
        return payload

    async def create_meeting(
        self, *, tenant_id: str, title: str, source_mode: MeetingSourceMode,
        asr_provider: str | None = None, agent_provider: str | None = None,
        language_hints: list[str] | None = None, diarization_enabled: bool = True, max_speakers: int = 6,
    ) -> dict[str, Any]:
        resolved_asr = self._asr_router.resolve_provider(asr_provider)
        resolved_agent = self._resolve_agent(agent_provider)
        meeting = MeetingRecord(
            meeting_id=f"mtg_{secrets.token_hex(8)}", tenant_id=tenant_id, title=title.strip(),
            status=MeetingStatus.CREATED, source_mode=source_mode,
            asr_provider=resolved_asr.name.value, agent_provider=resolved_agent.name,
        )
        await self._repo.create_meeting(meeting)
        rt = self._runtime(
            meeting, language_hints=tuple(language_hints or ["zh-TW", "en-US"]),
            diarization_enabled=diarization_enabled, max_speakers=max_speakers,
        )
        payload = self._meeting_dict(meeting)
        await self._emit(rt, "meeting.state", payload)
        return payload

    async def list_meetings(self, tenant_id: str) -> list[dict[str, Any]]:
        return [self._meeting_dict(m) for m in await self._repo.list_meetings(tenant_id)]

    async def get_meeting_detail(self, tenant_id: str, meeting_id: str) -> dict[str, Any]:
        meeting = await self._require_meeting(tenant_id, meeting_id)
        return {
            "meeting": self._meeting_dict(meeting),
            "utterances": [u.to_api_dict() for u in await self._repo.list_utterances(tenant_id, meeting_id)],
            "slides": [s.to_api_dict() for s in await self._repo.list_slides(tenant_id, meeting_id)],
        }

    async def delete_meeting(self, tenant_id: str, meeting_id: str) -> bool:
        rt = self._runtimes.pop(meeting_id, None)
        if rt and rt.debounce_task and not rt.debounce_task.done():
            rt.debounce_task.cancel()
        if not await self._repo.delete_meeting(tenant_id, meeting_id):
            raise RawTTSError(ErrorCode.MEETING_NOT_FOUND, f"Meeting not found: {meeting_id}")
        return True

    async def stop_meeting(self, tenant_id: str, meeting_id: str) -> dict[str, Any]:
        meeting = await self._require_meeting(tenant_id, meeting_id)
        rt = self._runtime(meeting)
        if meeting.status in (MeetingStatus.COMPLETED, MeetingStatus.FAILED):
            return self._meeting_dict(meeting)
        await self._set_meeting_state(rt, meeting, MeetingStatus.FINALIZING)
        await self._flush_pending_batch(rt, meeting, force=True, reason="manual_stop")
        return await self._set_meeting_state(rt, await self._require_meeting(tenant_id, meeting_id), MeetingStatus.COMPLETED, ended=True)

    async def trigger_agent_turn(self, tenant_id: str, meeting_id: str) -> dict[str, Any]:
        meeting = await self._require_meeting(tenant_id, meeting_id)
        rt = self._runtime(meeting)
        batch = rt.coalescer.flush(force=True, reason="manual_trigger")
        if batch is None:
            uncoalesced = [u for u in await self._repo.list_utterances(tenant_id, meeting_id) if u.coalesced_turn_id is None]
            if not uncoalesced:
                return {"triggered": False, "queued_utterances": 0, "outcome": OutcomeClass.NOT_RUN.value}
            batch = CoalescedBatch(
                meeting_id=meeting_id, utterances=tuple(uncoalesced),
                total_chars=sum(len(u.text) for u in uncoalesced), trigger_reason="manual_trigger",
            )
        outcome = await self._run_agent_turn(rt, meeting, batch)
        return {"triggered": True, "queued_utterances": len(batch.utterances), "outcome": outcome.value}

    async def abort_agent_turn(self, tenant_id: str, meeting_id: str) -> dict[str, Any]:
        meeting = await self._require_meeting(tenant_id, meeting_id)
        rt = self._runtime(meeting)
        if rt.inflight_turn_task and not rt.inflight_turn_task.done():
            rt.inflight_turn_task.cancel()
        agent = self._agent_providers.get(meeting.agent_provider)
        aborted = await agent.abort_turn(session_id=meeting.cmsgw_session_id) if (agent and agent.is_configured()) else False
        await self._emit(rt, "agent.status", {"status": "aborted", "detail": "Aborted by operator"})
        return {"aborted": aborted or True}

    async def handle_ws_stream(self, websocket: WebSocket, *, tenant_id: str, meeting_id: str) -> None:
        meeting = await self._repo.get_meeting(tenant_id, meeting_id)
        if meeting is None:
            await websocket.close(code=4404, reason="MEETING_NOT_FOUND")
            return
        rt = self._runtime(meeting)
        if rt.ws_active or meeting.status in (MeetingStatus.COMPLETED, MeetingStatus.FAILED):
            await websocket.close(code=4409, reason="MEETING_INVALID_STATE")
            return
        await websocket.accept()
        rt.ws_active = True
        asr_session: StreamingAsrSession | None = None
        asr_consumer: asyncio.Task[None] | None = None

        async def _consume(session: StreamingAsrSession) -> None:
            async for event in session.events():
                await self.on_transcript_event(rt, meeting, event)

        async def _on_hello(_ctrl: dict[str, Any]) -> None:
            nonlocal asr_session, asr_consumer
            cfg = StreamingAsrSessionConfig(
                meeting_id=meeting_id, language_hints=rt.language_hints,
                diarization_enabled=rt.diarization_enabled, max_speakers=rt.max_speakers,
            )
            asr_session = await self._asr_router.open_session(cfg, provider_name=meeting.asr_provider)
            asr_consumer = asyncio.create_task(_consume(asr_session))
            await self._set_meeting_state(rt, meeting, MeetingStatus.RECORDING)

        async def _on_pcm(_hdr: AudioFrameHeader, pcm: bytes) -> None:
            if asr_session is not None:
                await asr_session.send_audio(pcm)

        try:
            archived = await self._ws_ingest.handle_stream(
                websocket, tenant_id=tenant_id, meeting_id=meeting_id, on_hello=_on_hello, on_pcm_chunk=_on_pcm,
                on_pause=lambda: self._set_meeting_state(rt, meeting, MeetingStatus.PAUSED),
                on_resume=lambda: self._set_meeting_state(rt, meeting, MeetingStatus.RECORDING),
            )
            if asr_session is not None:
                await asr_session.finish()
            if asr_consumer is not None:
                await asr_consumer
            latest = await self._require_meeting(tenant_id, meeting_id)
            if archived.outcome == "archived_ok":
                latest.audio_blob_key, latest.audio_sha256, latest.duration_ms = archived.blob_key, archived.sha256, archived.duration_ms
            await self._set_meeting_state(rt, latest, MeetingStatus.FINALIZING)
            rt.stopping = True
            if rt.debounce_task and not rt.debounce_task.done():
                rt.coalesce_wake.set()
                await rt.debounce_task
            await self._flush_pending_batch(rt, latest, force=True, reason="meeting_stop")
            latest = await self._require_meeting(tenant_id, meeting_id)
            await self._set_meeting_state(rt, latest, MeetingStatus.COMPLETED, ended=True)
            if archived.clean_stop:
                try: await websocket.send_json({"type": "ack", "status": "completed", "meeting_id": meeting_id})
                except Exception: pass
        except RawTTSError as exc:
            meeting.error_code, meeting.error_message = exc.code.value, exc.message
            await self._emit(rt, "meeting.error", {"error_code": exc.code.value, "error_message": exc.message})
            await self._set_meeting_state(rt, meeting, MeetingStatus.FAILED)
            try: await websocket.close(code=4422 if exc.code == ErrorCode.MEETING_AUDIO_FRAME_INVALID else 4500, reason=exc.code.value)
            except Exception: pass
        finally:
            rt.ws_active = False
            if asr_session is not None: await asr_session.close()
            if asr_consumer is not None and not asr_consumer.done(): asr_consumer.cancel()

    async def on_transcript_event(self, rt: ActiveMeetingRuntime, meeting: MeetingRecord, event: TranscriptEvent) -> None:
        if not event.is_final:
            await self._emit(rt, "transcript.partial", event.to_api_dict())
            return
        rt.utterance_seq += 1
        rec = UtteranceRecord(
            utterance_id=event.utterance_id, meeting_id=meeting.meeting_id, tenant_id=meeting.tenant_id,
            seq=rt.utterance_seq, speaker_label=event.speaker_label, start_ms=event.start_ms,
            end_ms=event.end_ms, text=event.text, confidence=event.confidence,
        )
        await self._repo.add_utterance(rec)
        await self._emit(rt, "transcript.final", rec.to_api_dict())
        await self._schedule_debounce(rt, meeting, immediate=rt.coalescer.add(rec))

    async def _schedule_debounce(self, rt: ActiveMeetingRuntime, meeting: MeetingRecord, *, immediate: bool) -> None:
        if immediate:
            rt.coalesce_wake.set()
        if rt.debounce_task and not rt.debounce_task.done():
            return

        async def _wait_and_flush() -> None:
            try:
                while rt.coalescer.pending_count > 0:
                    rt.coalesce_wake.clear()
                    delay = 0.0 if rt.stopping else rt.coalescer.time_until_flush()
                    if delay is None: break
                    if delay > 0:
                        try: await asyncio.wait_for(rt.coalesce_wake.wait(), timeout=delay)
                        except asyncio.TimeoutError: pass
                    batch = rt.coalescer.flush(force=rt.stopping, reason="meeting_stop" if rt.stopping else "debounce")
                    if batch is not None: await self._run_agent_turn(rt, meeting, batch)
            except asyncio.CancelledError:
                return

        rt.debounce_task = asyncio.create_task(_wait_and_flush())

    async def _flush_pending_batch(self, rt: ActiveMeetingRuntime, meeting: MeetingRecord, *, force: bool, reason: str) -> None:
        batch = rt.coalescer.flush(force=force, reason=reason)
        if batch is not None:
            await self._run_agent_turn(rt, meeting, batch)

    async def _run_agent_turn(self, rt: ActiveMeetingRuntime, meeting: MeetingRecord, batch: CoalescedBatch) -> OutcomeClass:
        async with rt.agent_turn_lock:
            rt.turn_seq += 1
            turn_id, started = f"trn_{secrets.token_hex(8)}", time.monotonic()
            latest = await self._require_meeting(meeting.tenant_id, meeting.meeting_id)
            turn = AgentTurnRecord(
                turn_id=turn_id, meeting_id=latest.meeting_id, tenant_id=latest.tenant_id, turn_seq=rt.turn_seq,
                cmsgw_session_id=latest.cmsgw_session_id, utterance_ids=batch.utterance_ids, status=AgentTurnStatus.RUNNING,
            )
            await self._repo.create_agent_turn(turn)
            await self._emit(rt, "agent.status", {"status": "running", "turn_id": turn_id, "detail": batch.trigger_reason})
            try:
                existing = await self._repo.list_slides(latest.tenant_id, latest.meeting_id, include_deleted=True)
                res = await self._resolve_agent(latest.agent_provider).generate_slide_patches(
                    meeting_id=latest.meeting_id, meeting_title=latest.title, batch=batch, slides=existing, session_id=latest.cmsgw_session_id,
                )
                applied = apply_slide_patches(
                    meeting_id=latest.meeting_id, tenant_id=latest.tenant_id, existing_slides=existing, batch=parse_patch_batch(res.raw_response_text),
                )
                if res.cmsgw_session_id: latest.cmsgw_session_id = res.cmsgw_session_id
                if applied.patches_applied > 0:
                    await self._repo.upsert_slides(applied.changed_slides)
                    latest.deck_revision += 1
                await self._repo.update_meeting(latest)
                await self._repo.mark_utterances_coalesced(latest.tenant_id, latest.meeting_id, batch.utterance_ids, turn_id)
                latency_ms = int((time.monotonic() - started) * 1000)
                turn.cmsgw_session_id, turn.latency_ms, turn.completed_at = latest.cmsgw_session_id, latency_ms, utcnow()
                turn.status = AgentTurnStatus.OK if applied.patches_applied > 0 else AgentTurnStatus.EMPTY
                turn.patches_applied, turn.sanitization_warnings = applied.patches_applied, applied.warnings
                await self._repo.update_agent_turn(turn)
                if applied.patches_applied > 0:
                    await self._emit(rt, "slide.updated", {
                        "deck_revision": latest.deck_revision, "slides": [s.to_api_dict() for s in applied.slides],
                        "deleted_slide_ids": applied.deleted_slide_ids, "sanitization_warnings": applied.warnings,
                    })
                await self._emit(rt, "agent.status", {"status": turn.status.value, "turn_id": turn_id, "patches_applied": applied.patches_applied, "latency_ms": latency_ms})
                return OutcomeClass.OK if applied.patches_applied > 0 else OutcomeClass.EMPTY
            except RawTTSError as exc:
                turn.status = AgentTurnStatus.INDETERMINATE if exc.outcome == OutcomeClass.INDETERMINATE else AgentTurnStatus.FAILED
                turn.error_code, turn.latency_ms, turn.completed_at = exc.code.value, int((time.monotonic() - started) * 1000), utcnow()
                await self._repo.update_agent_turn(turn)
                await self._emit(rt, "agent.status", {"status": turn.status.value, "turn_id": turn_id, "error_code": exc.code.value, "detail": exc.message})
                return exc.outcome

    async def subscribe_events(self, tenant_id: str, meeting_id: str, *, last_event_id: int = 0) -> AsyncIterator[str]:
        rt = self._runtime(await self._require_meeting(tenant_id, meeting_id))
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        rt.subscribers.add(q)
        try:
            for past in list(rt.history):
                if int(past["event_seq"]) > last_event_id:
                    yield self._format_sse(past)
            while True:
                try:
                    yield self._format_sse(await asyncio.wait_for(q.get(), timeout=self._sse_keepalive_sec))
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            rt.subscribers.discard(q)

    def _format_sse(self, env: dict[str, Any]) -> str:
        return f"id: {env['event_seq']}\nevent: {env['event']}\ndata: {json.dumps(env, ensure_ascii=False)}\n\n"

    async def _require_meeting(self, tenant_id: str, meeting_id: str) -> MeetingRecord:
        meeting = await self._repo.get_meeting(tenant_id, meeting_id)
        if meeting is None:
            raise RawTTSError(ErrorCode.MEETING_NOT_FOUND, f"Meeting not found: {meeting_id}")
        return meeting
