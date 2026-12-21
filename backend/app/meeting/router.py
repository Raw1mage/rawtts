"""FastAPI REST, WebSocket, and SSE router facade for /api/meetings/* (A4 facade)."""

from __future__ import annotations

import hmac
import os
from collections.abc import Sequence
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.meeting.orchestrator import MeetingOrchestratorFacade
from app.storage.meeting_repo import MeetingSourceMode


class MeetingCreateBody(BaseModel):
    """Request payload matching data-schema.json MeetingCreateRequest."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=160)
    source_mode: MeetingSourceMode = MeetingSourceMode.MIC
    asr_provider: str | None = None
    agent_provider: str | None = None
    language_hints: list[str] = Field(default_factory=lambda: ["zh-TW", "en-US"])
    diarization_enabled: bool = True
    max_speakers: int = Field(default=6, ge=1, le=12)


def _resolve_tenant(header_tenant: str | None, default_tenant: str) -> str:
    if header_tenant and header_tenant.strip():
        return header_tenant.strip()
    return default_tenant


def _verify_ws_bearer(websocket: WebSocket) -> bool:
    app_ref = websocket.app
    expected = str(
        getattr(getattr(app_ref, "state", None), "api_token", None)
        or os.environ.get("RAWTTS_API_TOKEN", "")
    ).strip()
    if not expected:
        return True
    auth = websocket.headers.get("authorization", "")
    parts = auth.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        presented = parts[1].strip()
        if presented and hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
            return True
    query_token = websocket.query_params.get("token", "").strip()
    if query_token and hmac.compare_digest(query_token.encode("utf-8"), expected.encode("utf-8")):
        return True
    return False


def create_meeting_router(
    *,
    orchestrator: MeetingOrchestratorFacade,
    default_tenant: str = "default",
    dependencies: Sequence[Any] | None = None,
) -> APIRouter:
    """Create the FastAPI router exposing /api/meetings/* REST, SSE, and WebSocket endpoints."""
    router = APIRouter(tags=["meetings"])
    rest_deps = list(dependencies or [])

    @router.get("/api/meetings/providers", dependencies=rest_deps)
    async def list_meeting_providers() -> JSONResponse:
        return JSONResponse(status_code=200, content=orchestrator.provider_summary())

    @router.post("/api/meetings", status_code=201, dependencies=rest_deps)
    async def create_meeting(
        body: MeetingCreateBody,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    ) -> JSONResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        meeting = await orchestrator.create_meeting(
            tenant_id=tenant,
            title=body.title,
            source_mode=body.source_mode,
            asr_provider=body.asr_provider,
            agent_provider=body.agent_provider,
            language_hints=body.language_hints,
            diarization_enabled=body.diarization_enabled,
            max_speakers=body.max_speakers,
        )
        return JSONResponse(status_code=201, content=meeting)

    @router.get("/api/meetings", dependencies=rest_deps)
    async def list_meetings(
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    ) -> JSONResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        meetings = await orchestrator.list_meetings(tenant)
        return JSONResponse(status_code=200, content={"meetings": meetings})

    @router.get("/api/meetings/{meeting_id}", dependencies=rest_deps)
    async def get_meeting(
        meeting_id: str,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    ) -> JSONResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        detail = await orchestrator.get_meeting_detail(tenant, meeting_id)
        return JSONResponse(status_code=200, content=detail)

    @router.delete("/api/meetings/{meeting_id}", dependencies=rest_deps)
    async def delete_meeting(
        meeting_id: str,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    ) -> JSONResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        await orchestrator.delete_meeting(tenant, meeting_id)
        return JSONResponse(
            status_code=200, content={"deleted": True, "meeting_id": meeting_id}
        )

    @router.post("/api/meetings/{meeting_id}/stop", dependencies=rest_deps)
    async def stop_meeting(
        meeting_id: str,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    ) -> JSONResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        meeting = await orchestrator.stop_meeting(tenant, meeting_id)
        return JSONResponse(status_code=200, content=meeting)

    @router.post("/api/meetings/{meeting_id}/agent/trigger", dependencies=rest_deps)
    async def trigger_meeting_agent(
        meeting_id: str,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    ) -> JSONResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        result = await orchestrator.trigger_agent_turn(tenant, meeting_id)
        return JSONResponse(status_code=200, content=result)

    @router.post("/api/meetings/{meeting_id}/agent/abort", dependencies=rest_deps)
    async def abort_meeting_agent(
        meeting_id: str,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    ) -> JSONResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        result = await orchestrator.abort_agent_turn(tenant, meeting_id)
        return JSONResponse(status_code=200, content=result)

    @router.get("/api/meetings/{meeting_id}/events", dependencies=rest_deps)
    async def stream_meeting_events(
        meeting_id: str,
        request: Request,
        x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
        last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    ) -> StreamingResponse:
        tenant = _resolve_tenant(x_tenant_id, default_tenant)
        await orchestrator.get_meeting_detail(tenant, meeting_id)
        cursor = 0
        if last_event_id and last_event_id.strip().isdigit():
            cursor = int(last_event_id.strip())

        async def _event_generator() -> Any:
            async for chunk in orchestrator.subscribe_events(
                tenant, meeting_id, last_event_id=cursor
            ):
                if await request.is_disconnected():
                    break
                yield chunk

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @router.websocket("/api/meetings/{meeting_id}/stream")
    async def ws_meeting_stream(
        websocket: WebSocket,
        meeting_id: str,
        tenant_id: Annotated[str | None, Query()] = None,
    ) -> None:
        if not _verify_ws_bearer(websocket):
            await websocket.close(code=4401, reason="AUTH_UNAUTHORIZED")
            return
        resolved_tenant = _resolve_tenant(
            tenant_id or websocket.headers.get("x-tenant-id"), default_tenant
        )
        await orchestrator.handle_ws_stream(
            websocket, tenant_id=resolved_tenant, meeting_id=meeting_id
        )

    return router
