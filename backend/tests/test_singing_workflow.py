"""Phase 3A deterministic tests for Zero-Shot AI Singing Cover workflow (TV-01..TV-04, TV-07, TV-08)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import wave
import zipfile
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.main import create_app
from app.models import (
    LanguageTag,
    ProviderName,
    VoiceCheckpoint,
    VoiceCheckpointMetrics,
    VoiceProfile,
    VoiceStatus,
    utc_now,
)
from app.singing.pitch_align import resolve_singing_scratch_root
from app.singing.providers.separator import (
    LlmserverSeparatorProvider,
    MockSeparatorProvider,
    SeparatorRouter,
)
from app.singing.providers.soulx_client import LlmserverSoulXSvcProvider
from app.singing.providers.svc import MockSingingProvider, SingingConversionRequest
from app.singing.svc_router import SingingProviderRouter
from app.singing.validator import validate_source_audio_url
from app.storage.factory import StorageConfig

TEST_TOKEN = "test-singing-bearer-2026"


def _make_wav_bytes(
    *,
    sample_rate: int = 48000,
    duration_sec: float = 0.6,
    freq_hz: float = 330.0,
    amplitude: float = 0.25,
    channels: int = 1,
) -> bytes:
    n = int(sample_rate * duration_sec)
    t = np.arange(n, dtype=np.float64) / sample_rate
    mono = (amplitude * np.sin(2.0 * np.pi * freq_hz * t) * 32767.0).astype(np.int16)
    pcm = np.column_stack([mono, mono]).reshape(-1) if channels == 2 else mono
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _build_app(
    tmp_path: Path,
    *,
    default_provider: ProviderName = ProviderName.MOCK,
    separator_router: SeparatorRouter | None = None,
    svc_router: SingingProviderRouter | None = None,
    max_song_bytes: int | None = None,
) -> Any:
    cfg = StorageConfig(
        data_dir=tmp_path,
        db_backend="sqlite",
        sqlite_path=tmp_path / "rawtts_singing.sqlite",
        blob_backend="local",
        signing_secret="singing-test-secret",
    )
    return create_app(
        storage_config=cfg,
        api_token=TEST_TOKEN,
        default_provider=default_provider,
        separator_router=separator_router,
        svc_router=svc_router,
        max_song_bytes=max_song_bytes,
    )


async def _seed_voice(
    app: Any,
    *,
    voice_id: str = "voice_singer_01",
    consented: bool = True,
    with_reference: bool = True,
    with_rvc_checkpoint: bool = False,
) -> str | None:
    bundle = app.state.storage_bundle
    await bundle.voice_repo.initialize()
    await bundle.job_repo.initialize()
    await bundle.training_repo.initialize()
    await bundle.singing_repo.initialize()

    ref_key: str | None = None
    if with_reference:
        ref_key = f"voices/{voice_id}/ref.wav"
        await bundle.blob_store.put_blob(
            ref_key, _make_wav_bytes(sample_rate=24000, duration_sec=0.5), content_type="audio/wav"
        )

    voice = VoiceProfile(
        voice_id=voice_id,
        tenant_id="default",
        display_name="Taiwanese Singer",
        language_tags=[LanguageTag.ZH_TW],
        status=VoiceStatus.PUBLISHED if consented else VoiceStatus.DRAFT,
        ref_audio_key=ref_key,
        ref_transcript="測試歌聲合成參考語音。",
        consent_verified_at=utc_now() if consented else None,
    )
    await bundle.voice_repo.create_voice(voice)

    ckpt_id: str | None = None
    if with_rvc_checkpoint:
        ckpt_id = "ckpt_rvc00001"
        raw = b"MOCK-RVC-V2-WEIGHTS"
        await bundle.blob_store.put_blob(f"voices/{voice_id}/rvc.pth", raw)
        ckpt = VoiceCheckpoint(
            checkpoint_id=ckpt_id,
            tenant_id="default",
            voice_id=voice_id,
            job_id="job_rvc_seed",
            snapshot_id="snap_12345678",
            engine="rvc-v2",
            base_model_id="applio-rvc-v2",
            artifact_key=f"voices/{voice_id}/rvc.pth",
            artifact_sha256=hashlib.sha256(raw).hexdigest(),
            artifact_size_bytes=len(raw),
            metrics=VoiceCheckpointMetrics(steps=500),
            is_active=True,
        )
        await bundle.training_repo.create_checkpoint(ckpt)
    return ckpt_id


async def _mcp_call(client: httpx.AsyncClient, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {TEST_TOKEN}",
        "Accept": "application/json, text/event-stream",
    }
    init = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
    )
    assert init.status_code == 200, init.text
    sid = init.headers.get("mcp-session-id")
    if sid:
        headers["mcp-session-id"] = sid
    call = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
    )
    assert call.status_code == 200, call.text
    return call.json()


@pytest.mark.asyncio
async def test_tv01_cover_happy_path_ffmpeg_remix_sse_and_signed_urls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TV-01: Valid upload runs mock sep/SVC + real ffmpeg -14 LUFS 48kHz mix, monotonic SSE, signed URLs & SHA-256."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    app = _build_app(tmp_path)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}
    events: list[dict[str, Any]] = []

    async with app.router.lifespan_context(app):
        await _seed_voice(app, voice_id="voice_tv01", consented=True)
        q = app.state.event_bus.subscribe()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                empty_list = await client.get("/api/voices/voice_tv01/singing-covers", headers=auth)
                assert empty_list.status_code == 200
                assert empty_list.json()["outcome"] == "empty"
                assert empty_list.json()["jobs"] == []

                song_wav = _make_wav_bytes(sample_rate=48000, duration_sec=0.8, amplitude=0.25)
                resp = await client.post(
                    "/api/voices/voice_tv01/singing-covers",
                    headers=auth,
                    files={"file": ("demo_song.wav", song_wav, "audio/wav")},
                    data={
                        "pitch_shift_mode": "manual",
                        "semi_tone_shift": "2",
                        "vocal_gain_db": "1.0",
                        "instrumental_gain_db": "-1.0",
                        "provider": "mock",
                    },
                )
                assert resp.status_code == 202, resp.text
                body = resp.json()
                sjob_id = body["singing_job_id"]
                assert sjob_id.startswith("sjob_")
                assert body["stage"] == "queued"
                assert body["progress_seq"] == 0

                await app.state.singing_cover_facade.await_job(sjob_id, timeout_sec=60.0)

                while not q.empty():
                    ev_name, payload = q.get_nowait()
                    assert ev_name == "job_progress"
                    if payload.get("singing_job_id") == sjob_id:
                        events.append(payload)

                stages = [e["stage"] for e in events]
                seqs = [e["progress_seq"] for e in events]
                assert stages == ["separating", "aligning", "converting", "mixing", "settled"]
                assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

                detail = await client.get(f"/api/singing-jobs/{sjob_id}", headers=auth)
                assert detail.status_code == 200
                env = detail.json()
                assert env["status"] == "ok"
                assert env["outcome"] == "ok"
                assert env["sample_rate"] == 48000
                assert env["pitch_shift_applied"] == 2
                assert env["mix_url"].startswith("/blobs/")
                assert env["vocals_url"].startswith("/blobs/")
                assert env["instrumental_url"].startswith("/blobs/")
                assert env["base_song_url"] is None

                # Download signed mix.wav and verify real 48kHz PCM WAV + matching SHA-256
                dl = await client.get(env["mix_url"])
                assert dl.status_code == 200
                assert hashlib.sha256(dl.content).hexdigest() == env["sha256"]
                with wave.open(io.BytesIO(dl.content), "rb") as wf:
                    assert wf.getframerate() == 48000
                    assert wf.getnchannels() == 2

                # Verify scratch dir cleaned up in finally block and strictly under XDG_CACHE_HOME
                scratch_root = resolve_singing_scratch_root()
                assert str(scratch_root).startswith(str((tmp_path / "xdg_cache").resolve()))
                assert not (scratch_root / sjob_id).exists()

                # List covers now returns outcome="ok"
                listed = await client.get("/api/voices/voice_tv01/singing-covers", headers=auth)
                assert listed.status_code == 200
                assert listed.json()["outcome"] == "ok"
                assert len(listed.json()["jobs"]) == 1
        finally:
            app.state.event_bus.unsubscribe(q)


@pytest.mark.asyncio
async def test_tv02_consent_hard_gate_blocks_before_gpu_or_db(tmp_path: Path) -> None:
    """TV-02: Unconsented voice fails fast 409 CONSENT_MISSING with zero DB singing_jobs and zero GPU calls."""
    app = _build_app(tmp_path)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    async with app.router.lifespan_context(app):
        await _seed_voice(app, voice_id="voice_tv02", consented=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            resp = await client.post(
                "/api/voices/voice_tv02/singing-covers",
                headers=auth,
                files={"file": ("song.wav", _make_wav_bytes(), "audio/wav")},
            )
            assert resp.status_code == 409
            err = resp.json()
            assert err["error_code"] == ErrorCode.CONSENT_MISSING.value
            assert err["outcome"] == OutcomeClass.NOT_RUN.value

            jobs = await app.state.storage_bundle.singing_repo.list_jobs("default", "voice_tv02")
            assert jobs == []


@pytest.mark.asyncio
async def test_tv03_pure_instrumental_settles_empty_and_skips_svc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TV-03: Silent vocal stem (< -55 dBFS) settles cleanly as empty (SINGING_NO_VOCALS_DETECTED) without calling SVC."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    svc_called = False

    class SpySvc(MockSingingProvider):
        async def convert(self, request: SingingConversionRequest) -> Any:
            nonlocal svc_called
            svc_called = True
            return await super().convert(request)

    app = _build_app(
        tmp_path,
        separator_router=SeparatorRouter(
            default_provider=ProviderName.MOCK,
            providers={ProviderName.MOCK: MockSeparatorProvider(force_silent_vocals=True)},
        ),
        svc_router=SingingProviderRouter(
            default_provider=ProviderName.MOCK,
            providers={ProviderName.MOCK: SpySvc()},
        ),
    )
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    async with app.router.lifespan_context(app):
        await _seed_voice(app, voice_id="voice_tv03", consented=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            resp = await client.post(
                "/api/voices/voice_tv03/singing-covers",
                headers=auth,
                files={"file": ("inst_only.wav", _make_wav_bytes(), "audio/wav")},
            )
            assert resp.status_code == 202
            sjob_id = resp.json()["singing_job_id"]
            await app.state.singing_cover_facade.await_job(sjob_id, timeout_sec=30.0)

            detail = await client.get(f"/api/singing-jobs/{sjob_id}", headers=auth)
            assert detail.status_code == 200
            env = detail.json()
            assert env["status"] == "empty"
            assert env["outcome"] == "empty"
            assert env["error_code"] == ErrorCode.SINGING_NO_VOCALS_DETECTED.value
            assert env["mix_url"] is None
            assert svc_called is False


@pytest.mark.asyncio
async def test_tv04_negative_upload_size_mime_and_pitch_bounds(tmp_path: Path) -> None:
    """TV-04: Bad MIME (400), oversized upload (413), out-of-range pitch shift (422), missing voice ref (409)."""
    app = _build_app(tmp_path, max_song_bytes=4096)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    async with app.router.lifespan_context(app):
        await _seed_voice(app, voice_id="voice_tv04", consented=True)
        await _seed_voice(app, voice_id="voice_tv04_noref", consented=True, with_reference=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            bad_mime = await client.post(
                "/api/voices/voice_tv04/singing-covers",
                headers=auth,
                files={"file": ("doc.pdf", b"%PDF-1.7 fake", "application/pdf")},
            )
            assert bad_mime.status_code == 400
            assert bad_mime.json()["error_code"] == ErrorCode.SINGING_UNSUPPORTED_MEDIA.value

            too_big = await client.post(
                "/api/voices/voice_tv04/singing-covers",
                headers=auth,
                files={"file": ("huge.wav", b"0" * 5000, "audio/wav")},
            )
            assert too_big.status_code == 413
            assert too_big.json()["error_code"] == ErrorCode.SINGING_FILE_TOO_LARGE.value

            bad_pitch = await client.post(
                "/api/voices/voice_tv04/singing-covers",
                headers=auth,
                files={"file": ("ok.wav", _make_wav_bytes(duration_sec=0.02), "audio/wav")},
                data={"pitch_shift_mode": "manual", "semi_tone_shift": "15"},
            )
            assert bad_pitch.status_code == 422
            assert bad_pitch.json()["error_code"] == ErrorCode.INVALID_PITCH_SHIFT.value

            no_ref = await client.post(
                "/api/voices/voice_tv04_noref/singing-covers",
                headers=auth,
                files={"file": ("ok.wav", _make_wav_bytes(duration_sec=0.02), "audio/wav")},
            )
            assert no_ref.status_code == 409
            assert no_ref.json()["error_code"] == ErrorCode.VOICE_REFERENCE_MISSING.value

            # Zero BlobStore singing writes occurred
            listed = await app.state.storage_bundle.blob_store.list_prefix("singing/")
            assert listed.items == []


@pytest.mark.asyncio
async def test_tv07_llmserver_wire_contract_409_inflight_timeout_and_zip_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TV-07: :8110 409 WORKLOAD_INFLIGHT -> SINGING_GPU_BUSY, timeout -> indeterminate, zero fallback, plus happy :8110 wire."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    vocals_wav = _make_wav_bytes(sample_rate=48000, duration_sec=0.4, freq_hz=440.0)
    inst_wav = _make_wav_bytes(sample_rate=48000, duration_sec=0.4, freq_hz=220.0)

    # 1) Test 409 WORKLOAD_INFLIGHT -> SINGING_GPU_BUSY (outcome=failed, zero fallback to mock)
    def inflight_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error_code": "WORKLOAD_INFLIGHT", "error_message": "voxcpm busy"})

    sep_409 = LlmserverSeparatorProvider(base_url="http://llmserver:8110", transport=httpx.MockTransport(inflight_handler))
    with pytest.raises(RawTTSError) as exc_409:
        await sep_409.separate(audio_bytes=vocals_wav, filename="s.wav", mime_type="audio/wav")
    assert exc_409.value.code == ErrorCode.SINGING_GPU_BUSY
    assert exc_409.value.outcome == OutcomeClass.FAILED

    svc_409 = LlmserverSoulXSvcProvider(base_url="http://llmserver:8110", transport=httpx.MockTransport(inflight_handler))
    with pytest.raises(RawTTSError) as exc_svc_409:
        await svc_409.convert(
            SingingConversionRequest(
                singing_job_id="sjob_12345678",
                voice_id="voice_tv07",
                dry_vocal_wav=vocals_wav,
                reference_voice_wav=vocals_wav,
            )
        )
    assert exc_svc_409.value.code == ErrorCode.SINGING_GPU_BUSY
    assert exc_svc_409.value.outcome == OutcomeClass.FAILED

    # 2) Test upstream timeout -> SINGING_UPSTREAM_TIMEOUT (outcome=indeterminate)
    def timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("upstream stalled")

    svc_to = LlmserverSoulXSvcProvider(base_url="http://llmserver:8110", transport=httpx.MockTransport(timeout_handler))
    with pytest.raises(RawTTSError) as exc_to:
        await svc_to.convert(
            SingingConversionRequest(
                singing_job_id="sjob_12345678",
                voice_id="voice_tv07",
                dry_vocal_wav=vocals_wav,
                reference_voice_wav=vocals_wav,
            )
        )
    assert exc_to.value.code == ErrorCode.SINGING_UPSTREAM_TIMEOUT
    assert exc_to.value.outcome == OutcomeClass.INDETERMINATE

    # 3) Test full end-to-end :8110 wire contract (ZIP fallback on separator + WAV headers on soulx_singer)
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("vocals.wav", vocals_wav)
        zf.writestr("instrumental.wav", inst_wav)

    def wire_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/singing/separate/jobs":
            return httpx.Response(202, json={"job_id": "sep_01", "status": "queued"})
        if req.method == "GET" and req.url.path == "/singing/separate/jobs/sep_01":
            return httpx.Response(200, json={"job_id": "sep_01", "status": "completed", "vram_peak_mb": 2900})
        if req.method == "GET" and req.url.path == "/singing/separate/jobs/sep_01/result":
            return httpx.Response(200, content=zip_buf.getvalue(), headers={"content-type": "application/zip"})
        if req.method == "POST" and req.url.path == "/singing/svc/jobs":
            return httpx.Response(202, json={"job_id": "svc_01", "status": "queued"})
        if req.method == "GET" and req.url.path == "/singing/svc/jobs/svc_01":
            return httpx.Response(200, json={"job_id": "svc_01", "status": "completed", "pitch_shift_applied": -1, "vram_peak_mb": 7800})
        if req.method == "GET" and req.url.path == "/singing/svc/jobs/svc_01/result":
            return httpx.Response(
                200,
                content=vocals_wav,
                headers={"content-type": "audio/wav", "X-Singing-Sample-Rate": "48000", "X-Pitch-Shift-Applied": "-1"},
            )
        return httpx.Response(404, json={"detail": f"unexpected {req.method} {req.url.path}"})

    wire_transport = httpx.MockTransport(wire_handler)
    app = _build_app(
        tmp_path,
        default_provider=ProviderName.HTTP_WORKER,
        separator_router=SeparatorRouter(
            default_provider=ProviderName.HTTP_WORKER,
            providers={ProviderName.HTTP_WORKER: LlmserverSeparatorProvider(base_url="http://llmserver:8110", poll_interval_sec=0.01, transport=wire_transport)},
        ),
        svc_router=SingingProviderRouter(
            default_provider=ProviderName.HTTP_WORKER,
            providers={ProviderName.HTTP_WORKER: LlmserverSoulXSvcProvider(base_url="http://llmserver:8110", poll_interval_sec=0.01, transport=wire_transport)},
        ),
    )
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}
    async with app.router.lifespan_context(app):
        await _seed_voice(app, voice_id="voice_tv07", consented=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            resp = await client.post(
                "/api/voices/voice_tv07/singing-covers",
                headers=auth,
                files={"file": ("wire.wav", vocals_wav, "audio/wav")},
            )
            assert resp.status_code == 202
            sjob_id = resp.json()["singing_job_id"]
            await app.state.singing_cover_facade.await_job(sjob_id, timeout_sec=60.0)
            env = (await client.get(f"/api/singing-jobs/{sjob_id}", headers=auth)).json()
            assert env["status"] == "ok"
            assert env["pitch_shift_applied"] == -1
            assert env["engine_chain"] == ["bs_roformer", "soulx_singer", "ffmpeg-loudnorm"]


@pytest.mark.asyncio
async def test_tv08_mcp_zero_base64_anti_ssrf_and_phase3c_rvc_501_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TV-08: MCP tts_sing_cover returns signed URLs with zero Base64, enforces anti-SSRF, and blocks Phase 3C rvc-v2 with 501."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    app = _build_app(tmp_path)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    # Anti-SSRF unit checks
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:7736/secret.wav",
        "file:///etc/passwd",
        "/blobs/../../etc/passwd",
    ):
        with pytest.raises(RawTTSError) as exc:
            validate_source_audio_url(bad_url)
        assert exc.value.code == ErrorCode.SINGING_URL_SECURITY_VIOLATION

    async with app.router.lifespan_context(app):
        rvc_ckpt_id = await _seed_voice(app, voice_id="voice_tv08", consented=True, with_rvc_checkpoint=True)
        assert rvc_ckpt_id is not None

        # Phase 3C rvc-v2 checkpoint fails loudly with 501 SINGING_ENGINE_NOT_IMPLEMENTED
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            rvc_resp = await client.post(
                "/api/voices/voice_tv08/singing-covers",
                headers=auth,
                files={"file": ("song.wav", _make_wav_bytes(), "audio/wav")},
                data={"checkpoint_id": rvc_ckpt_id},
            )
            assert rvc_resp.status_code == 501
            assert rvc_resp.json()["error_code"] == ErrorCode.SINGING_ENGINE_NOT_IMPLEMENTED.value

            # Seed an authorized source song blob and invoke MCP tts_sing_cover via signed /blobs/{token}
            song_bytes = _make_wav_bytes(sample_rate=48000, duration_sec=0.6)
            await app.state.storage_bundle.blob_store.put_blob("uploads/song_mcp.wav", song_bytes, content_type="audio/wav")
            signed_src = app.state.storage_bundle.blob_store.sign_url("uploads/song_mcp.wav", ttl_seconds=600)

            mcp_res = await _mcp_call(
                client,
                "tts_sing_cover",
                {
                    "voice_id": "voice_tv08",
                    "source_audio_url": signed_src,
                    "pitch_shift_mode": "auto",
                    "provider": "mock",
                },
            )
            assert "result" in mcp_res, mcp_res
            text_blocks = [c["text"] for c in mcp_res["result"]["content"] if c.get("type") == "text"]
            payload = json.loads(text_blocks[0])
            assert payload["outcome"] == "ok"
            assert payload["mix_url"].startswith("/blobs/")
            assert payload["vocals_url"].startswith("/blobs/")
            assert payload["instrumental_url"].startswith("/blobs/")
            assert payload["sample_rate"] == 48000
            assert len(payload["sha256"]) == 64
            # Zero raw Base64 audio anywhere in MCP response
            raw_dump = json.dumps(mcp_res)
            assert "UklGR" not in raw_dump  # base64("RIFF")
            assert len(raw_dump) < 4096
