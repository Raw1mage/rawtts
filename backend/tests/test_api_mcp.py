"""Tests for A4 Unified REST API, Bearer auth, SSE, and Streamable-HTTP MCP server."""

from __future__ import annotations

import io
import json
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

from app.main import create_app
from app.models import ProviderName
from app.storage.factory import StorageConfig

TEST_TOKEN = "test-rawtts-bearer-token-2026"


def _make_clean_wav(duration_sec: float = 6.0, sample_rate: int = 24000) -> bytes:
    total = int(sample_rate * duration_sec)
    t = np.arange(total, dtype=np.float64) / sample_rate
    rng = np.random.default_rng(42)
    signal = 0.001 * rng.standard_normal(total)
    speech_end = int(total * 0.8)
    signal[:speech_end] += 0.25 * np.sin(2 * np.pi * 220.0 * t[:speech_end])
    pcm = (np.clip(signal, -0.9, 0.9) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _build_test_app(tmp_path: Path):
    cfg = StorageConfig(
        data_dir=tmp_path,
        db_backend="sqlite",
        sqlite_path=tmp_path / "rawtts_a4.sqlite",
        blob_backend="local",
        signing_secret="a4-test-hmac-secret",
    )
    return create_app(
        storage_config=cfg,
        api_token=TEST_TOKEN,
        default_provider=ProviderName.MOCK,
    )


@pytest.mark.asyncio
async def test_bearer_auth_and_public_exemptions(tmp_path: Path) -> None:
    app = _build_test_app(tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # Public endpoints succeed without Bearer
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            metrics = await client.get("/metrics")
            assert metrics.status_code == 200
            assert "rawtts_http_requests_total" in metrics.text

            # Protected endpoints reject missing or wrong Bearer
            for method, path, kwargs in [
                ("GET", "/api/voices", {}),
                ("POST", "/api/synthesize", {"json": {"voice_id": "v1", "text": "hi"}}),
                ("GET", "/api/jobs", {}),
                ("POST", "/api/providers/warmup", {}),
                ("GET", "/api/events?once=true", {}),
                (
                    "POST",
                    "/v1/audio/speech",
                    {"json": {"input": "hi", "voice": "v1"}},
                ),
                (
                    "POST",
                    "/mcp",
                    {
                        "json": {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                        "headers": {"Accept": "application/json, text/event-stream"},
                    },
                ),
            ]:
                resp_missing = await client.request(method, path, **kwargs)
                assert resp_missing.status_code == 401, (method, path, resp_missing.text)

                bad_headers = dict(kwargs.get("headers", {}))
                bad_headers["Authorization"] = "Bearer wrong-token"
                bad_kwargs = {**kwargs, "headers": bad_headers}
                resp_wrong = await client.request(method, path, **bad_kwargs)
                assert resp_wrong.status_code == 401, (method, path, resp_wrong.text)


@pytest.mark.asyncio
async def test_rest_synthesis_openai_blobs_and_sse(tmp_path: Path) -> None:
    app = _build_test_app(tmp_path)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Create voice + mint invite (protected)
            created = await client.post(
                "/api/voices",
                headers=auth,
                json={
                    "display_name": "A4 Rest Voice",
                    "language_tags": ["zh-TW", "en-US"],
                    "default_speed": 1.0,
                },
            )
            assert created.status_code == 201
            voice_id = created.json()["voice_id"]

            invite_resp = await client.post(
                f"/api/voices/{voice_id}/invites",
                headers=auth,
                json={"ttl_hours": 12},
            )
            assert invite_resp.status_code == 201
            invite_token = invite_resp.json()["invite_token"]
            consent_code = invite_resp.json()["consent_code"]

            # 2. No-login invite fetch & audio upload (no Bearer header!)
            get_inv = await client.get(f"/api/invites/{invite_token}")
            assert get_inv.status_code == 200

            wav_bytes = _make_clean_wav(duration_sec=6.0)
            up = await client.post(
                f"/api/invites/{invite_token}/upload",
                files={
                    "reference_audio": ("ref.wav", wav_bytes, "audio/wav"),
                    "consent_audio": ("consent.wav", wav_bytes, "audio/wav"),
                },
                data={
                    "ref_transcript": "大家好，這是測試語音。",
                    "consent_code": consent_code,
                },
            )
            assert up.status_code == 200

            # 3. Preview synthesis works before publish
            preview = await client.post(
                "/api/synthesize/preview",
                headers=auth,
                json={"voice_id": voice_id, "text": "2026/05/01 預覽測試"},
            )
            assert preview.status_code == 200
            assert preview.json()["audio_url"].startswith("/blobs/")

            # 4. Publish voice
            pub = await client.post(
                f"/api/voices/{voice_id}/publish",
                headers=auth,
                json={"ref_transcript": "大家好，這是測試語音。"},
            )
            assert pub.status_code == 200
            assert pub.json()["voice"]["status"] == "PUBLISHED"

            # 5. Subscribe SSE queue directly to verify EventBus receives synthesis events
            sse_queue = app.state.event_bus.subscribe()
            try:
                synth = await client.post(
                    "/api/synthesize",
                    headers=auth,
                    json={"voice_id": voice_id, "text": "115年5月1日共1,200元，成長35.5%。"},
                )
                assert synth.status_code == 200
                synth_data = synth.json()
                assert synth_data["audio_url"].startswith("/blobs/")
                assert synth_data["duration_sec"] > 0

                # EventBus emitted at least one event
                assert not sse_queue.empty()
                ev_name, ev_payload = sse_queue.get_nowait()
                assert ev_name
                assert ev_payload["job_id"] == synth_data["job_id"]
            finally:
                app.state.event_bus.unsubscribe(sse_queue)

            # 6. Signed blob download (exempt from Bearer) + tampered rejection
            blob_resp = await client.get(synth_data["audio_url"])
            assert blob_resp.status_code == 200
            assert blob_resp.content[:4] == b"RIFF"
            assert blob_resp.headers["x-blob-sha256"] == synth_data["sha256"]

            tampered = await client.get(f"{synth_data['audio_url']}tampered")
            assert tampered.status_code in (401, 403)

            # 7. OpenAI-compatible /v1/audio/speech
            oai = await client.post(
                "/v1/audio/speech",
                headers=auth,
                json={"model": "rawtts-v1", "input": "Hello 台灣", "voice": voice_id},
            )
            assert oai.status_code == 200
            assert oai.headers["content-type"] == "audio/wav"
            assert oai.content[:4] == b"RIFF"

            # 8. Warmup, jobs, SSE endpoint, metrics
            warmup = await client.post("/api/providers/warmup", headers=auth)
            assert warmup.status_code == 200
            assert warmup.json()["ready"] is True

            jobs = await client.get("/api/jobs", headers=auth)
            assert jobs.status_code == 200
            assert len(jobs.json()["jobs"]) >= 2

            job_detail = await client.get(
                f"/api/jobs/{synth_data['job_id']}", headers=auth
            )
            assert job_detail.status_code == 200
            assert job_detail.json()["status"] == "ok"

            sse_http = await client.get("/api/events?once=true", headers=auth)
            assert sse_http.status_code == 200
            assert "text/event-stream" in sse_http.headers["content-type"]
            assert "event: connected" in sse_http.text

            metrics = await client.get("/metrics")
            assert metrics.status_code == 200
            assert "rawtts_synthesis_latency_seconds_count" in metrics.text


@pytest.mark.asyncio
async def test_mcp_streamable_http_tools_end_to_end(tmp_path: Path) -> None:
    app = _build_test_app(tmp_path)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # Seed and publish a voice via REST
            created = await client.post(
                "/api/voices",
                headers=auth,
                json={"display_name": "MCP Voice", "language_tags": ["zh-TW"]},
            )
            voice_id = created.json()["voice_id"]
            inv = await client.post(f"/api/voices/{voice_id}/invites", headers=auth)
            wav_bytes = _make_clean_wav(duration_sec=6.0)
            up = await client.post(
                f"/api/invites/{inv.json()['invite_token']}/upload",
                files={
                    "reference_audio": ("ref.wav", wav_bytes, "audio/wav"),
                    "consent_audio": ("consent.wav", wav_bytes, "audio/wav"),
                },
                data={
                    "ref_transcript": "MCP 測試語音。",
                    "consent_code": inv.json()["consent_code"],
                },
            )
            assert up.status_code == 200, up.text
            pub = await client.post(f"/api/voices/{voice_id}/publish", headers=auth)
            assert pub.status_code == 200

            mcp_headers = {
                **auth,
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            }

            # 1. Initialize Streamable-HTTP MCP session
            init_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest-mcp", "version": "1.0"},
                    },
                },
            )
            assert init_resp.status_code == 200, init_resp.text
            session_id = init_resp.headers["mcp-session-id"]
            session_headers = {**mcp_headers, "mcp-session-id": session_id}

            # 2. Send initialized notification
            notif = await client.post(
                "/mcp",
                headers=session_headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert notif.status_code in (200, 202)

            # 3. tools/list
            listed = await client.post(
                "/mcp",
                headers=session_headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            )
            assert listed.status_code == 200
            tool_names = {t["name"] for t in listed.json()["result"]["tools"]}
            assert tool_names == {
                "tts_list_voices",
                "tts_synthesize",
                "tts_synthesize_deck",
                "tts_job_status",
                "tts_pronunciation_dict",
                "tts_sing_cover",
                "tts_compose_song",
            }

            async def call_tool(req_id: int, name: str, arguments: dict) -> dict:
                resp = await client.post(
                    "/mcp",
                    headers=session_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                )
                assert resp.status_code == 200, resp.text
                result = resp.json()["result"]
                assert not result.get("isError", False), result
                return json.loads(result["content"][0]["text"])

            # 4. tts_list_voices
            voices_res = await call_tool(3, "tts_list_voices", {})
            assert voices_res["count"] == 1
            assert voices_res["voices"][0]["voice_id"] == voice_id

            # 5. tts_pronunciation_dict
            dict_res = await call_tool(
                4,
                "tts_pronunciation_dict",
                {"voice_id": voice_id, "updates": {"RawTTS": "肉梯梯艾斯"}},
            )
            assert dict_res["pronunciation_dict"]["RawTTS"] == "肉梯梯艾斯"

            # 6. tts_synthesize (zero Base64 audio, valid signed URL)
            synth_res = await call_tool(
                5,
                "tts_synthesize",
                {"voice_id": voice_id, "text": "RawTTS 今天表現很好"},
            )
            assert synth_res["audio_url"].startswith("/blobs/")
            assert synth_res["duration_sec"] > 0
            assert "audio_base64" not in synth_res
            assert "RIFF" not in json.dumps(synth_res)

            wav_dl = await client.get(synth_res["audio_url"])
            assert wav_dl.status_code == 200
            assert wav_dl.content[:4] == b"RIFF"

            # 7. tts_synthesize_deck
            deck_res = await call_tool(
                6,
                "tts_synthesize_deck",
                {
                    "voice_id": voice_id,
                    "slides": [
                        {"slide_id": "S1", "text": "第一頁投影片"},
                        {"slide_id": "S2", "text": "第二頁投影片"},
                    ],
                },
            )
            assert deck_res["slide_count"] == 2
            assert deck_res["archive_url"].startswith("/blobs/")
            assert deck_res["items"][0]["srt_url"].startswith("/blobs/")

            srt_dl = await client.get(deck_res["items"][0]["srt_url"])
            assert srt_dl.status_code == 200
            assert "00:00:00,000 -->" in srt_dl.text

            # 8. tts_job_status
            status_res = await call_tool(
                7, "tts_job_status", {"job_id": deck_res["job_id"]}
            )
            assert status_res["status"] == "ok"
            assert status_res["completed_items"] == 2


@pytest.mark.asyncio
async def test_open_mode_without_api_token_allows_unauthenticated_access(
    tmp_path: Path,
) -> None:
    """When RAWTTS_API_TOKEN is empty/unset, REST, SSE, /v1, and /mcp require no Bearer auth."""
    cfg = StorageConfig(
        data_dir=tmp_path,
        db_backend="sqlite",
        sqlite_path=tmp_path / "rawtts_open.sqlite",
        blob_backend="local",
        signing_secret="open-mode-hmac-secret",
    )
    app = create_app(
        storage_config=cfg,
        api_token="",
        default_provider=ProviderName.MOCK,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. /api/voices without Authorization header
            voices = await client.get("/api/voices")
            assert voices.status_code == 200, voices.text
            assert voices.json() == {"voices": []}

            created = await client.post(
                "/api/voices",
                json={"display_name": "Open Voice", "language_tags": ["zh-TW"]},
            )
            assert created.status_code == 201, created.text
            voice_id = created.json()["voice_id"]

            inv = await client.post(f"/api/voices/{voice_id}/invites")
            assert inv.status_code == 201
            wav_bytes = _make_clean_wav(duration_sec=6.0)
            up = await client.post(
                f"/api/invites/{inv.json()['invite_token']}/upload",
                files={
                    "reference_audio": ("ref.wav", wav_bytes, "audio/wav"),
                    "consent_audio": ("consent.wav", wav_bytes, "audio/wav"),
                },
                data={
                    "ref_transcript": "開放模式測試。",
                    "consent_code": inv.json()["consent_code"],
                },
            )
            assert up.status_code == 200, up.text
            pub = await client.post(f"/api/voices/{voice_id}/publish")
            assert pub.status_code == 200

            # 2. /api/events SSE without Authorization header
            sse = await client.get("/api/events?once=true")
            assert sse.status_code == 200
            assert "event: connected" in sse.text

            # 3. /v1/audio/speech without Authorization header
            speech = await client.post(
                "/v1/audio/speech",
                json={"model": "rawtts-v1", "input": "Hello 台灣", "voice": voice_id},
            )
            assert speech.status_code == 200, speech.text
            assert speech.content[:4] == b"RIFF"

            # 4. /mcp initialize + tools/list without Authorization header
            mcp_headers = {
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            }
            init_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "open-client", "version": "1.0"},
                    },
                },
            )
            assert init_resp.status_code == 200, init_resp.text
            session_id = init_resp.headers["mcp-session-id"]
            listed = await client.post(
                "/mcp",
                headers={**mcp_headers, "mcp-session-id": session_id},
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            )
            assert listed.status_code == 200, listed.text
            assert len(listed.json()["result"]["tools"]) == 7
