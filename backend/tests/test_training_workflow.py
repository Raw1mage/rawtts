"""Phase 2B deterministic tests for LoRA training, checkpoints, and VoxCPM LoRA synthesis (TV-04..TV-09)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.main import create_app
from app.models import (
    CorpusSnapshot,
    CorpusSnapshotExporters,
    LanguageTag,
    ProviderName,
    VoiceProfile,
    VoiceStatus,
    utc_now,
)
from app.storage.factory import StorageConfig
from app.synthesis.lora_binding import validate_checkpoint_id, validate_lora_url
from app.synthesis.providers.router import HttpWorkerProvider, InferenceRouter, MockInferenceProvider
from app.training.providers.dginfra import DginfraBatchTrainingProvider
from app.training.providers.llmserver import LlmserverTrainingProvider
from app.training.providers.router import (
    MockTrainingProvider,
    TrainingHyperparams,
    TrainingRequest,
    TrainingRouter,
)


def _make_wav_bytes(sample_rate: int = 48000, duration_sec: float = 0.25) -> bytes:
    """Create a valid mono 16-bit PCM WAV payload at the requested sample rate."""
    n = int(sample_rate * duration_sec)
    t = np.arange(n, dtype=np.float64) / sample_rate
    pcm = (0.25 * np.sin(2.0 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _make_tar_artifact(payload_tag: str = "v1") -> tuple[bytes, str]:
    buf = io.BytesIO()
    raw = f"MOCK-VOXCPM-LORA-{payload_tag}".encode("utf-8")
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="lora_weights.safetensors")
        info.size = len(raw)
        info.mtime = 0
        tf.addfile(info, io.BytesIO(raw))
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


async def _seed_voice_and_snapshot(
    app: Any,
    *,
    voice_id: str = "voice_train_01",
    consented: bool = True,
    status: VoiceStatus = VoiceStatus.PUBLISHED,
    snapshot_id: str = "snap_12345678",
) -> None:
    bundle = app.state.storage_bundle
    await bundle.voice_repo.initialize()
    await bundle.job_repo.initialize()
    await bundle.training_repo.initialize()

    ref_wav = _make_wav_bytes(24000, 0.5)
    ref_key = f"voices/{voice_id}/ref.wav"
    await bundle.blob_store.put_blob(ref_key, ref_wav, content_type="audio/wav")

    voice = VoiceProfile(
        voice_id=voice_id,
        tenant_id="default",
        display_name="Phase2B Speaker",
        language_tags=[LanguageTag.ZH_TW],
        status=status,
        ref_audio_key=ref_key,
        ref_transcript="歡迎使用 RawTTS 語音系統。",
        consent_verified_at=utc_now() if consented else None,
    )
    await bundle.voice_repo.create_voice(voice)

    train_jsonl_key = f"voices/{voice_id}/corpus_snapshots/{snapshot_id}/voxcpm_train.jsonl"
    manifest_key = f"voices/{voice_id}/corpus_snapshots/{snapshot_id}/manifest.json"
    jsonl_bytes = '{"audio":"clip_0001.wav","text":"測試語料"}\n'.encode("utf-8")
    manifest_bytes = json.dumps({"schema_version": "rawtts-corpus-v1"}).encode("utf-8")
    await bundle.blob_store.put_blob(train_jsonl_key, jsonl_bytes, content_type="application/jsonl")
    await bundle.blob_store.put_blob(manifest_key, manifest_bytes, content_type="application/json")

    snapshot = CorpusSnapshot(
        snapshot_id=snapshot_id,
        tenant_id="default",
        voice_id=voice_id,
        clip_count=12,
        total_duration_sec=120.0,
        manifest_blob_key=manifest_key,
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        exporters=CorpusSnapshotExporters(
            voxcpm_train_jsonl=train_jsonl_key,
            voxcpm_val_jsonl=None,
            cosyvoice_kaldi_prefix=f"voices/{voice_id}/corpus_snapshots/{snapshot_id}/cosyvoice_kaldi",
            gptsovits_list=f"voices/{voice_id}/corpus_snapshots/{snapshot_id}/gptsovits.list",
        ),
    )
    await bundle.training_repo.create_snapshot(snapshot)


@pytest.mark.asyncio
async def test_tv04_optional_consent_and_single_active_training_job_lock(tmp_path: Path) -> None:
    """TV-04: Legacy voice with consent_verified_at=None is allowed (202) and duplicate active job is blocked (409)."""
    cfg = StorageConfig(data_dir=tmp_path / "data", signing_secret="tv04-secret")
    hold_provider = MockTrainingProvider(hold_running=True)
    training_router = TrainingRouter(
        default_provider=ProviderName.MOCK,
        providers={ProviderName.MOCK: hold_provider},
    )
    app = create_app(
        storage_config=cfg,
        api_token="",
        default_provider=ProviderName.MOCK,
        training_router=training_router,
        training_poll_interval_sec=0.05,
    )
    await _seed_voice_and_snapshot(app, voice_id="voice_noconsent", consented=False, snapshot_id="snap_aaaaaaaa")
    await _seed_voice_and_snapshot(app, voice_id="voice_consented", consented=True, snapshot_id="snap_bbbbbbbb")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Empty states explicitly return outcome="empty"
        empty_jobs = await client.get("/api/voices/voice_consented/training-jobs")
        assert empty_jobs.status_code == 200
        assert empty_jobs.json()["outcome"] == "empty"
        assert empty_jobs.json()["jobs"] == []

        empty_ckpts = await client.get("/api/voices/voice_consented/checkpoints")
        assert empty_ckpts.status_code == 200
        assert empty_ckpts.json()["outcome"] == "empty"
        assert empty_ckpts.json()["active_checkpoint_id"] is None

        # Legacy voice with consent_verified_at=None is NOT blocked by spoken consent
        legacy_ok = await client.post(
            "/api/voices/voice_noconsent/training-jobs",
            json={"snapshot_id": "snap_aaaaaaaa", "engine": "voxcpm2", "provider": "mock"},
        )
        assert legacy_ok.status_code == 202
        legacy_job_id = legacy_ok.json()["job_id"]
        legacy_cancel = await client.post(
            f"/api/voices/voice_noconsent/training-jobs/{legacy_job_id}/cancel"
        )
        assert legacy_cancel.status_code == 200

        # First submit succeeds -> 202
        first = await client.post(
            "/api/voices/voice_consented/training-jobs",
            json={"snapshot_id": "snap_bbbbbbbb", "engine": "voxcpm2", "provider": "mock"},
        )
        assert first.status_code == 202
        first_job_id = first.json()["job_id"]

        # Duplicate concurrent submit blocked with 409 TRAINING_JOB_ALREADY_ACTIVE
        dup = await client.post(
            "/api/voices/voice_consented/training-jobs",
            json={"snapshot_id": "snap_bbbbbbbb", "engine": "voxcpm2", "provider": "mock"},
        )
        assert dup.status_code == 409
        assert dup.json()["error_code"] == ErrorCode.TRAINING_JOB_ALREADY_ACTIVE.value
        assert dup.json()["outcome"] == OutcomeClass.NOT_RUN.value

        # Cancel restores voice status back to PUBLISHED
        cancelled = await client.post(
            f"/api/voices/voice_consented/training-jobs/{first_job_id}/cancel"
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["error_code"] == "TRAINING_CANCELLED"

        voice_after = await app.state.storage_bundle.voice_repo.get_voice(
            "voice_consented", tenant_id="default"
        )
        assert voice_after is not None
        assert voice_after.status == VoiceStatus.PUBLISHED


@pytest.mark.asyncio
async def test_tv05_mock_training_e2e_checkpoint_activate_rollback_and_delete(tmp_path: Path) -> None:
    """TV-05: MockTrainingProvider E2E, monotonic progress_seq, SHA-256 checkpoint, activate/rollback/delete."""
    cfg = StorageConfig(data_dir=tmp_path / "data", signing_secret="tv05-secret")
    mock_tp = MockTrainingProvider(polls_to_complete=2)
    training_router = TrainingRouter(
        default_provider=ProviderName.MOCK,
        providers={ProviderName.MOCK: mock_tp},
    )
    app = create_app(
        storage_config=cfg,
        api_token="",
        default_provider=ProviderName.MOCK,
        training_router=training_router,
        training_poll_interval_sec=0.02,
    )
    await _seed_voice_and_snapshot(app, voice_id="voice_tv05", consented=True, snapshot_id="snap_11112222")

    sse_queue = app.state.event_bus.subscribe()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Run training job #1 -> ckpt v1
        r1 = await client.post(
            "/api/voices/voice_tv05/training-jobs",
            json={
                "snapshot_id": "snap_11112222",
                "engine": "voxcpm2",
                "provider": "mock",
                "hyperparams": {"lora_r": 32, "max_steps": 200},
            },
        )
        assert r1.status_code == 202
        job1_id = r1.json()["job_id"]
        ckpt1_id = r1.json()["checkpoint_id"]
        settled1 = await app.state.training_facade.wait_for_job(job1_id, timeout=5.0)
        assert settled1 is not None and settled1.status.value == "ok"

        # Check monotonic progress_seq across emitted SSE events
        seqs: list[int] = []
        while not sse_queue.empty():
            _evt, payload = sse_queue.get_nowait()
            if payload.get("job_id") == job1_id:
                seqs.append(int(payload["progress_seq"]))
        assert len(seqs) >= 3
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

        # Voice status restored to PUBLISHED and phase2_lora_artifact_key synced
        voice_v1 = await app.state.storage_bundle.voice_repo.get_voice("voice_tv05", tenant_id="default")
        assert voice_v1 is not None
        assert voice_v1.status == VoiceStatus.PUBLISHED
        assert voice_v1.phase2_lora_artifact_key is not None
        assert ckpt1_id in voice_v1.phase2_lora_artifact_key

        # Run training job #2 -> ckpt v2 auto-activated
        r2 = await client.post(
            "/api/voices/voice_tv05/training-jobs",
            json={"snapshot_id": "snap_11112222", "engine": "voxcpm2", "provider": "mock"},
        )
        assert r2.status_code == 202
        ckpt2_id = r2.json()["checkpoint_id"]
        settled2 = await app.state.training_facade.wait_for_job(r2.json()["job_id"], timeout=5.0)
        assert settled2 is not None and settled2.status.value == "ok"

        listed = await client.get("/api/voices/voice_tv05/checkpoints")
        assert listed.status_code == 200
        assert listed.json()["outcome"] == "ok"
        assert listed.json()["active_checkpoint_id"] == ckpt2_id
        assert len(listed.json()["checkpoints"]) == 2

        # Rollback to ckpt1 via activate endpoint
        rb = await client.post(f"/api/voices/voice_tv05/checkpoints/{ckpt1_id}/activate")
        assert rb.status_code == 200
        assert rb.json()["checkpoint"]["is_active"] is True
        assert ckpt1_id in rb.json()["voice"]["phase2_lora_artifact_key"]

        # Delete inactive ckpt2, then delete active ckpt1 (clears voice pointer)
        del2 = await client.delete(f"/api/voices/voice_tv05/checkpoints/{ckpt2_id}")
        assert del2.status_code == 200 and del2.json()["deleted"] is True
        del1 = await client.delete(f"/api/voices/voice_tv05/checkpoints/{ckpt1_id}")
        assert del1.status_code == 200 and del1.json()["deleted"] is True

        voice_end = await app.state.storage_bundle.voice_repo.get_voice("voice_tv05", tenant_id="default")
        assert voice_end is not None and voice_end.phase2_lora_artifact_key is None

    app.state.event_bus.unsubscribe(sse_queue)


@pytest.mark.asyncio
async def test_tv06_timeout_indeterminate_oom_and_corrupt_sha(tmp_path: Path) -> None:
    """TV-06: Timeout settles indeterminate with frozen progress_seq; OOM & corrupt SHA fail loud."""
    # 1. Timeout -> indeterminate
    cfg1 = StorageConfig(data_dir=tmp_path / "d1", signing_secret="tv06-s1")
    timeout_tp = MockTrainingProvider(simulate_timeout=True)
    app1 = create_app(
        storage_config=cfg1,
        api_token="",
        default_provider=ProviderName.MOCK,
        training_router=TrainingRouter(
            default_provider=ProviderName.MOCK, providers={ProviderName.MOCK: timeout_tp}
        ),
        training_poll_interval_sec=0.02,
    )
    await _seed_voice_and_snapshot(app1, voice_id="voice_tv06a", consented=True, snapshot_id="snap_66661111")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://test") as c:
        resp = await c.post(
            "/api/voices/voice_tv06a/training-jobs",
            json={"snapshot_id": "snap_66661111", "engine": "voxcpm2", "provider": "mock"},
        )
        assert resp.status_code == 202
        initial_seq = resp.json()["progress_seq"]
        settled = await app1.state.training_facade.wait_for_job(resp.json()["job_id"], timeout=5.0)
        assert settled is not None
        assert settled.status.value == "indeterminate"
        assert settled.error_code == ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE.value
        assert settled.progress_seq == initial_seq  # frozen on indeterminate

    # 2. CUDA OOM -> TRAINING_CUDA_OOM
    cfg2 = StorageConfig(data_dir=tmp_path / "d2", signing_secret="tv06-s2")
    app2 = create_app(
        storage_config=cfg2,
        api_token="",
        default_provider=ProviderName.MOCK,
        training_router=TrainingRouter(
            default_provider=ProviderName.MOCK,
            providers={ProviderName.MOCK: MockTrainingProvider(simulate_oom=True)},
        ),
        training_poll_interval_sec=0.02,
    )
    await _seed_voice_and_snapshot(app2, voice_id="voice_tv06b", consented=True, snapshot_id="snap_66662222")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://test") as c:
        resp = await c.post(
            "/api/voices/voice_tv06b/training-jobs",
            json={"snapshot_id": "snap_66662222", "engine": "voxcpm2", "provider": "mock"},
        )
        settled = await app2.state.training_facade.wait_for_job(resp.json()["job_id"], timeout=5.0)
        assert settled is not None
        assert settled.status.value == "failed"
        assert settled.error_code == ErrorCode.TRAINING_CUDA_OOM.value

    # 3. Corrupt SHA-256 -> CHECKPOINT_CORRUPT + zero checkpoints registered
    cfg3 = StorageConfig(data_dir=tmp_path / "d3", signing_secret="tv06-s3")
    app3 = create_app(
        storage_config=cfg3,
        api_token="",
        default_provider=ProviderName.MOCK,
        training_router=TrainingRouter(
            default_provider=ProviderName.MOCK,
            providers={ProviderName.MOCK: MockTrainingProvider(polls_to_complete=1, corrupt_artifact_sha256=True)},
        ),
        training_poll_interval_sec=0.02,
    )
    await _seed_voice_and_snapshot(app3, voice_id="voice_tv06c", consented=True, snapshot_id="snap_66663333")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app3), base_url="http://test") as c:
        resp = await c.post(
            "/api/voices/voice_tv06c/training-jobs",
            json={"snapshot_id": "snap_66663333", "engine": "voxcpm2", "provider": "mock"},
        )
        settled = await app3.state.training_facade.wait_for_job(resp.json()["job_id"], timeout=5.0)
        assert settled is not None
        assert settled.status.value == "failed"
        assert settled.error_code == ErrorCode.CHECKPOINT_CORRUPT.value
        ckpts = await c.get("/api/voices/voice_tv06c/checkpoints")
        assert ckpts.json()["outcome"] == "empty"


@pytest.mark.asyncio
async def test_tv07_and_tv08_ab_synthesis_rest_mcp_and_engine_mismatch(tmp_path: Path) -> None:
    """TV-07 & TV-08: Engine mismatch fails 422; REST & /mcp LoRA routes to /voxcpm/synthesize (48kHz, zero Base64)."""
    captured_requests: list[tuple[str, dict[str, Any]]] = []
    wav_48k = _make_wav_bytes(48000, 0.3)
    wav_24k = _make_wav_bytes(24000, 0.3)

    def _worker_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        captured_requests.append((request.url.path, body))
        if request.url.path == "/voxcpm/synthesize":
            return httpx.Response(
                200,
                content=wav_48k,
                headers={
                    "Content-Type": "audio/wav",
                    "X-VoxCPM-Sample-Rate": "48000",
                    "X-VoxCPM-Checkpoint-Id": str(body.get("checkpoint_id", "")),
                },
            )
        if request.url.path == "/synthesize":
            return httpx.Response(200, content=wav_24k, headers={"Content-Type": "audio/wav"})
        return httpx.Response(200, json={"status": "ok"})

    http_provider = HttpWorkerProvider(
        base_url="http://192.168.100.10:8110",
        default_engine="cosyvoice2",
        transport=httpx.MockTransport(_worker_handler),
    )
    inf_router = InferenceRouter(
        default_provider=ProviderName.HTTP_WORKER,
        providers={
            ProviderName.HTTP_WORKER: http_provider,
            ProviderName.MOCK: MockInferenceProvider(),
        },
    )
    train_router = TrainingRouter(
        default_provider=ProviderName.MOCK,
        providers={ProviderName.MOCK: MockTrainingProvider(polls_to_complete=1)},
    )
    cfg = StorageConfig(data_dir=tmp_path / "data", signing_secret="tv08-secret")
    app = create_app(
        storage_config=cfg,
        api_token="",
        default_provider=ProviderName.HTTP_WORKER,
        inference_router=inf_router,
        training_router=train_router,
        training_poll_interval_sec=0.02,
    )
    await _seed_voice_and_snapshot(app, voice_id="voice_tv08", consented=True, snapshot_id="snap_88881111")

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # Train & auto-activate a voxcpm2 checkpoint
            tr = await client.post(
                "/api/voices/voice_tv08/training-jobs",
                json={"snapshot_id": "snap_88881111", "engine": "voxcpm2", "provider": "mock"},
            )
            assert tr.status_code == 202
            ckpt_id = tr.json()["checkpoint_id"]
            settled = await app.state.training_facade.wait_for_job(tr.json()["job_id"], timeout=5.0)
            assert settled is not None and settled.status.value == "ok"

            # TV-07: Engine mismatch (cosyvoice2 + voxcpm2 checkpoint) -> 422 CHECKPOINT_ENGINE_MISMATCH
            mismatch = await client.post(
                "/api/synthesize",
                json={
                    "voice_id": "voice_tv08",
                    "text": "測試引擎不相容保護。",
                    "engine": "cosyvoice2",
                    "checkpoint_id": ckpt_id,
                },
            )
            assert mismatch.status_code == 422
            assert mismatch.json()["error_code"] == ErrorCode.CHECKPOINT_ENGINE_MISMATCH.value

            # TV-08A: Zero-Shot backward compatibility (checkpoint_id=None -> POST /synthesize)
            zs = await client.post(
                "/api/synthesize",
                json={"voice_id": "voice_tv08", "text": "零樣本合成基準測試。", "engine": "cosyvoice2"},
            )
            assert zs.status_code == 200
            assert zs.json()["sample_rate"] == 24000
            assert "checkpoint_id" not in zs.json()
            assert captured_requests[-1][0] == "/synthesize"

            # TV-08B: REST LoRA synthesis (checkpoint_id="active" -> POST /voxcpm/synthesize 48kHz)
            lora_res = await client.post(
                "/api/synthesize",
                json={
                    "voice_id": "voice_tv08",
                    "text": "歡迎使用 RawTTS 長語音微調聲線，支援 48kHz 輸出與 API 串接。",
                    "engine": "voxcpm2",
                    "checkpoint_id": "active",
                },
            )
            assert lora_res.status_code == 200
            body = lora_res.json()
            assert body["sample_rate"] == 48000
            assert body["checkpoint_id"] == ckpt_id
            assert body["audio_url"].startswith("/blobs/")
            assert "audio_base64" not in body
            last_path, last_payload = captured_requests[-1]
            assert last_path == "/voxcpm/synthesize"
            assert last_payload["checkpoint_id"] == ckpt_id
            assert "lora_url" in last_payload and "lora_sha256" in last_payload

            # TV-08C: REST Deck LoRA synthesis
            deck_res = await client.post(
                "/api/synthesize/deck",
                json={
                    "voice_id": "voice_tv08",
                    "checkpoint_id": ckpt_id,
                    "slides": [{"slide_id": "s1", "text": "簡報第一頁微調語音。"}],
                },
            )
            assert deck_res.status_code == 200
            assert deck_res.json()["checkpoint_id"] == ckpt_id
            assert deck_res.json()["items"][0]["sample_rate"] == 48000

            # TV-08D: Streamable-HTTP /mcp tts_synthesize with checkpoint_id (zero Base64)
            mcp_headers = {"Accept": "application/json, text/event-stream"}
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
                        "clientInfo": {"name": "phase2b-test", "version": "1.0"},
                    },
                },
            )
            assert init_resp.status_code == 200
            mcp_sid = init_resp.headers["mcp-session-id"]
            call_resp = await client.post(
                "/mcp",
                headers={**mcp_headers, "Mcp-Session-Id": mcp_sid},
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "tts_synthesize",
                        "arguments": {
                            "voice_id": "voice_tv08",
                            "text": "MCP 介面微調聲線輸出。",
                            "checkpoint_id": ckpt_id,
                        },
                    },
                },
            )
            assert call_resp.status_code == 200
            raw_mcp = call_resp.text
            assert "RIFF" not in raw_mcp and "audio_base64" not in raw_mcp
            assert ckpt_id in raw_mcp
            assert "/blobs/" in raw_mcp


@pytest.mark.asyncio
async def test_tv09_llmserver_contract_and_lora_security_guardrails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TV-09: LlmserverTrainingProvider wire contract + anti-SSRF & path-traversal security."""
    artifact_bytes, artifact_sha = _make_tar_artifact("gate-b")
    recorded_calls: list[tuple[str, str, str | None, dict[str, Any] | None]] = []
    state = {"busy": False}

    def _llmserver_handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization")
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded_calls.append((request.method, request.url.path, auth, body))

        assert "/control/lease" not in request.url.path

        if request.method == "POST" and request.url.path == "/train/jobs":
            assert body is not None
            if not body.get("allow_evict_pinned"):
                return httpx.Response(
                    400,
                    json={
                        "error_code": "ALLOW_EVICT_PINNED_REQUIRED",
                        "error_message": "allow_evict_pinned must be true",
                    },
                )
            if state["busy"]:
                return httpx.Response(
                    409,
                    json={"error_code": "TRAIN_JOB_BUSY", "error_message": "GPU mutex held"},
                )
            state["busy"] = True
            return httpx.Response(
                202,
                json={
                    "job_id": "remote_tr_001",
                    "checkpoint_id": body["checkpoint_id"],
                    "status": "queued",
                    "stage": "evicting",
                },
            )

        if request.method == "GET" and request.url.path == "/train/jobs/remote_tr_001":
            return httpx.Response(
                200,
                json={
                    "job_id": "remote_tr_001",
                    "checkpoint_id": "ckpt_12345678",
                    "model_family": "voxcpm2",
                    "status": "completed",
                    "stage": "completed",
                    "step": 200,
                    "total_steps": 200,
                    "epoch": 2.0,
                    "loss": 0.6265,
                    "val_loss": 0.6410,
                    "vram_peak_mb": 14117,
                    "artifact_download_url": "/train/jobs/remote_tr_001/artifact",
                    "artifact_sha256": artifact_sha,
                    "inference_restored": True,
                    "pinned_restored": True,
                },
            )

        if request.method == "GET" and request.url.path == "/train/jobs/remote_tr_001/artifact":
            return httpx.Response(200, content=artifact_bytes)

        if request.method == "DELETE" and request.url.path == "/train/jobs/remote_tr_001":
            state["busy"] = False
            return httpx.Response(
                200,
                json={
                    "job_id": "remote_tr_001",
                    "status": "cancelled",
                    "inference_restored": True,
                    "pinned_restored": True,
                },
            )
        return httpx.Response(404)

    provider = LlmserverTrainingProvider(
        base_url="http://192.168.100.10:8110",
        control_token="ctrl-secret-token",
        transport=httpx.MockTransport(_llmserver_handler),
    )

    # 1. Missing allow_evict_pinned -> 400 ALLOW_EVICT_PINNED_REQUIRED -> mapped to 409 TRAINING_PINNED_EVICTION_REQUIRED
    with pytest.raises(RawTTSError) as exc_pin:
        await provider.submit_job(
            TrainingRequest(
                job_id="job_a",
                tenant_id="default",
                voice_id="voice_tv09",
                snapshot_id="snap_99990000",
                checkpoint_id="ckpt_12345678",
                engine="voxcpm2",
                dataset_url="https://cms.thesmart.cc/rawtts/blobs/tok",
                allow_evict_pinned=False,
            )
        )
    assert exc_pin.value.code == ErrorCode.TRAINING_PINNED_EVICTION_REQUIRED
    assert exc_pin.value.http_status == 409

    # 2. Valid submit with allow_evict_pinned=True -> 202 + Bearer auth
    sub = await provider.submit_job(
        TrainingRequest(
            job_id="job_b",
            tenant_id="default",
            voice_id="voice_tv09",
            snapshot_id="snap_99990000",
            checkpoint_id="ckpt_12345678",
            engine="voxcpm2",
            dataset_url="https://cms.thesmart.cc/rawtts/blobs/tok",
            allow_evict_pinned=True,
            hyperparams=TrainingHyperparams(lora_rank=32, max_steps=200, max_duration_secs=3600),
        )
    )
    assert sub.remote_job_id == "remote_tr_001"
    assert recorded_calls[-1][2] == "Bearer ctrl-secret-token"
    assert recorded_calls[-1][3]["model_family"] == "voxcpm2"
    assert recorded_calls[-1][3]["allow_evict_pinned"] is True
    assert recorded_calls[-1][3]["max_duration_secs"] == 3600

    # 3. 2nd concurrent job -> 409 TRAIN_JOB_BUSY -> mapped to 503 TRAINING_GPU_BUSY
    with pytest.raises(RawTTSError) as exc_busy:
        await provider.submit_job(
            TrainingRequest(
                job_id="job_c",
                tenant_id="default",
                voice_id="voice_tv09",
                snapshot_id="snap_99990000",
                checkpoint_id="ckpt_87654321",
                engine="voxcpm2",
                allow_evict_pinned=True,
            )
        )
    assert exc_busy.value.code == ErrorCode.TRAINING_GPU_BUSY
    assert exc_busy.value.http_status == 503

    # 4. Poll + fetch artifact SHA-256 verified
    poll = await provider.poll_status("remote_tr_001")
    assert poll.status == "completed" and poll.vram_peak_mb == 14117
    assert poll.inference_restored is True and poll.pinned_restored is True
    art = await provider.fetch_artifact("remote_tr_001", poll)
    assert art.artifact_sha256 == artifact_sha and art.artifact_bytes == artifact_bytes

    # 5. Cancel uses DELETE /train/jobs/{id}
    cancelled = await provider.cancel_job("remote_tr_001")
    assert cancelled.status == "cancelled"
    assert recorded_calls[-1][0] == "DELETE"
    assert recorded_calls[-1][1] == "/train/jobs/remote_tr_001"

    # 6. Anti-path-traversal & Anti-SSRF guardrails
    with pytest.raises(RawTTSError) as exc_trav:
        validate_checkpoint_id("../etc/passwd")
    assert exc_trav.value.code == ErrorCode.LORA_URL_SECURITY_VIOLATION

    with pytest.raises(RawTTSError) as exc_ssrf:
        validate_lora_url("http://169.254.169.254/latest/meta-data/")
    assert exc_ssrf.value.code == ErrorCode.LORA_URL_SECURITY_VIOLATION

    with pytest.raises(RawTTSError) as exc_file:
        validate_lora_url("file:///etc/passwd")
    assert exc_file.value.code == ErrorCode.LORA_URL_SECURITY_VIOLATION

    monkeypatch.setenv("RAWTTS_LORA_URL_ALLOWLIST", "cms.thesmart.cc")
    assert validate_lora_url("https://cms.thesmart.cc/rawtts/blobs/tok") == (
        "https://cms.thesmart.cc/rawtts/blobs/tok"
    )
    with pytest.raises(RawTTSError) as exc_host:
        validate_lora_url("https://evil.example.com/lora.safetensors")
    assert exc_host.value.code == ErrorCode.LORA_URL_SECURITY_VIOLATION


@pytest.mark.asyncio
async def test_dginfra_batch_unconfigured_fail_loud_and_su_budget_cap() -> None:
    """dginfra-batch fails loud when unconfigured and enforces SU budget cap + deadman teardown."""
    unconfigured = DginfraBatchTrainingProvider(endpoint="", s3_bucket="")
    req = TrainingRequest(
        job_id="job_dg1",
        tenant_id="default",
        voice_id="voice_dg",
        snapshot_id="snap_11111111",
        checkpoint_id="ckpt_11111111",
        engine="voxcpm2",
        hyperparams=TrainingHyperparams(max_steps=1000, su_budget=1.0),
    )
    with pytest.raises(RawTTSError) as exc_unconf:
        await unconfigured.submit_job(req)
    assert exc_unconf.value.code == ErrorCode.PROVIDER_BACKEND_UNSUPPORTED

    teardowns: list[str] = []

    def _dg_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(200, json={"status": "cancelled"})
        return httpx.Response(202, json={"job_id": "dg_job_1", "status": "queued"})

    configured = DginfraBatchTrainingProvider(
        endpoint="https://dginfra.internal",
        s3_bucket="s3://rawtts-training",
        max_su_budget=1.0,
        transport=httpx.MockTransport(_dg_handler),
    )
    async def _hook(jid: str) -> None:
        teardowns.append(jid)
    configured.register_teardown_hook(_hook)

    with pytest.raises(RawTTSError) as exc_su:
        await configured.submit_job(req)
    assert exc_su.value.code == ErrorCode.TRAINING_SU_BUDGET_EXCEEDED
    assert exc_su.value.http_status == 402

    cancelled = await configured.cancel_job("dg_job_1")
    assert cancelled.status == "cancelled"
    assert teardowns == ["dg_job_1"]
