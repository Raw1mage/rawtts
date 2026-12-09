"""Deterministic tests for the Fish Speech RTX 3090 adapter and HttpWorkerProvider."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import struct
import sys
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.synthesis.normalizer import SpeechSegment
from app.synthesis.providers.router import HttpWorkerProvider

REPO_ROOT = Path(__file__).resolve().parents[2]
ADAPTER_PATH = REPO_ROOT / "deploy" / "gpu-worker-fish-speech" / "adapter" / "app.py"


def _load_adapter_module():
    spec = importlib.util.spec_from_file_location("fish_speech_adapter_app", ADAPTER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _MiniMsgpack:
    """Minimal MessagePack packer/unpacker for testing when msgpack is absent in .venv."""

    @classmethod
    def packb(cls, obj: object, *, use_bin_type: bool = True) -> bytes:
        if obj is None:
            return b"\xc0"
        if obj is False:
            return b"\xc2"
        if obj is True:
            return b"\xc3"
        if isinstance(obj, float):
            return b"\xcb" + struct.pack(">d", obj)
        if isinstance(obj, int):
            if 0 <= obj <= 127:
                return bytes([obj])
            return b"\xd2" + struct.pack(">i", obj)
        if isinstance(obj, bytes):
            n = len(obj)
            if n < 256:
                return b"\xc4" + bytes([n]) + obj
            return b"\xc5" + struct.pack(">H", n) + obj
        if isinstance(obj, str):
            raw = obj.encode("utf-8")
            n = len(raw)
            if n < 32:
                return bytes([0xA0 | n]) + raw
            if n < 256:
                return b"\xd9" + bytes([n]) + raw
            return b"\xda" + struct.pack(">H", n) + raw
        if isinstance(obj, list):
            n = len(obj)
            head = bytes([0x90 | n]) if n < 16 else b"\xdc" + struct.pack(">H", n)
            return head + b"".join(cls.packb(x, use_bin_type=use_bin_type) for x in obj)
        if isinstance(obj, dict):
            n = len(obj)
            head = bytes([0x80 | n]) if n < 16 else b"\xde" + struct.pack(">H", n)
            body = b"".join(
                cls.packb(k, use_bin_type=use_bin_type) + cls.packb(v, use_bin_type=use_bin_type)
                for k, v in obj.items()
            )
            return head + body
        raise TypeError(f"Unsupported msgpack test type: {type(obj)}")

    @classmethod
    def unpackb(cls, data: bytes) -> object:
        val, idx = cls._read(data, 0)
        assert idx == len(data)
        return val

    @classmethod
    def _read(cls, data: bytes, idx: int) -> tuple[object, int]:
        b = data[idx]
        idx += 1
        if b == 0xC0:
            return None, idx
        if b == 0xC2:
            return False, idx
        if b == 0xC3:
            return True, idx
        if b <= 0x7F:
            return b, idx
        if b == 0xCB:
            return struct.unpack(">d", data[idx : idx + 8])[0], idx + 8
        if b == 0xD2:
            return struct.unpack(">i", data[idx : idx + 4])[0], idx + 4
        if b == 0xC4:
            n = data[idx]
            return data[idx + 1 : idx + 1 + n], idx + 1 + n
        if b == 0xC5:
            n = struct.unpack(">H", data[idx : idx + 2])[0]
            return data[idx + 2 : idx + 2 + n], idx + 2 + n
        if 0xA0 <= b <= 0xBF:
            n = b & 0x1F
            return data[idx : idx + n].decode("utf-8"), idx + n
        if b == 0xD9:
            n = data[idx]
            return data[idx + 1 : idx + 1 + n].decode("utf-8"), idx + 1 + n
        if b == 0xDA:
            n = struct.unpack(">H", data[idx : idx + 2])[0]
            return data[idx + 2 : idx + 2 + n].decode("utf-8"), idx + 2 + n
        if 0x90 <= b <= 0x9F:
            n = b & 0x0F
            return cls._read_list(data, idx, n)
        if b == 0xDC:
            n = struct.unpack(">H", data[idx : idx + 2])[0]
            return cls._read_list(data, idx + 2, n)
        if 0x80 <= b <= 0x8F:
            n = b & 0x0F
            return cls._read_dict(data, idx, n)
        if b == 0xDE:
            n = struct.unpack(">H", data[idx : idx + 2])[0]
            return cls._read_dict(data, idx + 2, n)
        raise ValueError(f"Unsupported msgpack byte: 0x{b:02x}")

    @classmethod
    def _read_list(cls, data: bytes, idx: int, n: int) -> tuple[list[object], int]:
        out = []
        for _ in range(n):
            v, idx = cls._read(data, idx)
            out.append(v)
        return out, idx

    @classmethod
    def _read_dict(cls, data: bytes, idx: int, n: int) -> tuple[dict[object, object], int]:
        out: dict[object, object] = {}
        for _ in range(n):
            k, idx = cls._read(data, idx)
            v, idx = cls._read(data, idx)
            out[k] = v
        return out, idx


def _make_sine_wav(*, duration_sec: float = 0.2, sample_rate: int = 24000, freq: float = 440.0) -> bytes:
    n = int(round(duration_sec * sample_rate))
    t = np.arange(n, dtype=np.float32) / float(sample_rate)
    samples = (0.3 * np.sin(2.0 * np.pi * freq * t) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


@pytest.mark.asyncio
async def test_health_and_warmup_success_and_failure() -> None:
    adapter_mod = _load_adapter_module()
    healthy = True

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/health":
            return httpx.Response(200 if healthy else 503, json={"status": "ok" if healthy else "down"})
        return httpx.Response(404)

    app = adapter_mod.create_app(
        upstream_url="http://fish-speech.test",
        transport=httpx.MockTransport(handler),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://adapter.test") as client:
        r1 = await client.get("/health")
        assert r1.status_code == 200
        assert r1.json()["engine"] == "fish-speech"
        assert r1.json()["upstream_ok"] is True

        r2 = await client.post("/warmup")
        assert r2.status_code == 200
        assert r2.json()["status"] == "ready"

        healthy = False
        r3 = await client.get("/health")
        assert r3.status_code == 503
        r4 = await client.post("/warmup")
        assert r4.status_code == 503


@pytest.mark.asyncio
async def test_synthesize_msgpack_and_pause_insertion(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter_mod = _load_adapter_module()
    if adapter_mod.msgpack is None:
        monkeypatch.setattr(adapter_mod, "msgpack", _MiniMsgpack)

    captured_requests: list[tuple[str, object]] = []
    ref_wav = _make_sine_wav(duration_sec=0.1, sample_rate=24000, freq=220.0)
    ref_b64 = base64.b64encode(ref_wav).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tts":
            ctype = request.headers.get("content-type", "")
            unpacked = adapter_mod.msgpack.unpackb(request.content)
            captured_requests.append((ctype, unpacked))
            return httpx.Response(200, content=_make_sine_wav(duration_sec=0.25, sample_rate=24000))
        return httpx.Response(404)

    app = adapter_mod.create_app(
        upstream_url="http://fish-speech.test",
        wire_format="msgpack",
        transport=httpx.MockTransport(handler),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://adapter.test") as client:
        resp = await client.post(
            "/synthesize",
            json={
                "segments": [
                    {"kind": "speech", "text": "第一句", "pause_ms": 0},
                    {"kind": "pause", "text": "", "pause_ms": 500},
                    {"kind": "speech", "text": "第二句", "pause_ms": 0},
                ],
                "speed": 1.0,
                "ref_transcript": "參考語音逐字稿",
                "ref_audio_b64": ref_b64,
            },
        )

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/wav")
    assert resp.headers["x-rawtts-engine"] == "fish-speech"
    assert resp.headers["x-rawtts-sample-rate"] == "24000"
    assert len(captured_requests) == 2

    ctype, body = captured_requests[0]
    assert ctype == "application/msgpack"
    assert isinstance(body, dict)
    assert body["text"] == "第一句"
    assert body["format"] == "wav"
    assert body["references"][0]["audio"] == ref_wav
    assert body["references"][0]["text"] == "参考语音逐字稿"

    with wave.open(io.BytesIO(resp.content), "rb") as wf:
        duration = wf.getnframes() / float(wf.getframerate())
    # 0.25s + 0.50s pause + 0.25s = 1.00s
    assert duration == pytest.approx(1.0, abs=0.02)


@pytest.mark.asyncio
async def test_synthesize_json_mode_and_speed_scaling() -> None:
    adapter_mod = _load_adapter_module()
    captured_json: list[dict] = []
    ref_wav = _make_sine_wav(duration_sec=0.1, sample_rate=24000)
    ref_b64 = base64.b64encode(ref_wav).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tts":
            assert request.headers.get("content-type", "").startswith("application/json")
            captured_json.append(json.loads(request.content))
            return httpx.Response(200, content=_make_sine_wav(duration_sec=0.4, sample_rate=24000))
        return httpx.Response(404)

    app = adapter_mod.create_app(
        upstream_url="http://fish-speech.test",
        wire_format="json",
        transport=httpx.MockTransport(handler),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://adapter.test") as client:
        resp = await client.post(
            "/synthesize",
            json={
                "segments": [{"kind": "speech", "text": "Hello RawTTS", "pause_ms": 0}],
                "speed": 2.0,
                "ref_transcript": "ref",
                "ref_audio_b64": ref_b64,
            },
        )

    assert resp.status_code == 200
    assert captured_json[0]["references"][0]["audio"] == ref_b64
    with wave.open(io.BytesIO(resp.content), "rb") as wf:
        duration = wf.getnframes() / float(wf.getframerate())
    assert duration == pytest.approx(0.2, abs=0.02)


@pytest.mark.asyncio
async def test_synthesize_validation_and_upstream_fail_loud() -> None:
    adapter_mod = _load_adapter_module()

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    app_timeout = adapter_mod.create_app(
        upstream_url="http://fish-speech.test",
        wire_format="json",
        transport=httpx.MockTransport(timeout_handler),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_timeout), base_url="http://adapter.test") as client:
        bad_b64 = await client.post(
            "/synthesize",
            json={
                "segments": [{"kind": "speech", "text": "hi", "pause_ms": 0}],
                "ref_audio_b64": "not-valid-base64!!!",
            },
        )
        assert bad_b64.status_code == 422

        no_speech = await client.post(
            "/synthesize",
            json={"segments": [{"kind": "pause", "text": "", "pause_ms": 200}]},
        )
        assert no_speech.status_code == 422

        timed_out = await client.post(
            "/synthesize",
            json={"segments": [{"kind": "speech", "text": "hi", "pause_ms": 0}]},
        )
        assert timed_out.status_code == 504


@pytest.mark.asyncio
async def test_http_worker_provider_loopback_and_timeout_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAWTTS_HTTP_WORKER_TIMEOUT_SEC", raising=False)
    default_provider = HttpWorkerProvider("http://adapter.test")
    assert default_provider._timeout_sec == 120.0

    monkeypatch.setenv("RAWTTS_HTTP_WORKER_TIMEOUT_SEC", "185")
    env_provider = HttpWorkerProvider("http://adapter.test")
    assert env_provider._timeout_sec == 185.0

    adapter_mod = _load_adapter_module()

    def fish_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/tts":
            return httpx.Response(200, content=_make_sine_wav(duration_sec=0.3, sample_rate=24000))
        return httpx.Response(404)

    adapter_app = adapter_mod.create_app(
        upstream_url="http://fish-speech.test",
        wire_format="json",
        transport=httpx.MockTransport(fish_handler),
    )
    provider = HttpWorkerProvider(
        "http://adapter.test",
        transport=httpx.ASGITransport(app=adapter_app),
    )
    health = await provider.warmup()
    assert health.healthy is True

    result = await provider.synthesize(
        [SpeechSegment(kind="text", text="台灣國語測試", pause_ms=0)],
        ref_audio_bytes=_make_sine_wav(duration_sec=0.1, sample_rate=24000),
        ref_transcript="參考音",
        speed=1.0,
    )
    assert result.outcome == OutcomeClass.OK
    assert result.sample_rate == 24000
    assert result.duration_sec == pytest.approx(0.3, abs=0.02)

    # Verify fail-loud propagation when adapter returns 502
    def broken_fish(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="cuda oom")

    broken_adapter = adapter_mod.create_app(
        upstream_url="http://fish-speech.test",
        wire_format="json",
        transport=httpx.MockTransport(broken_fish),
    )
    broken_provider = HttpWorkerProvider(
        "http://adapter.test",
        transport=httpx.ASGITransport(app=broken_adapter),
    )
    with pytest.raises(RawTTSError) as exc_info:
        await broken_provider.synthesize([SpeechSegment(kind="speech", text="測試", pause_ms=0)])
    assert exc_info.value.code == ErrorCode.PROVIDER_UNAVAILABLE


@pytest.mark.asyncio
async def test_control_plane_health_non_throwing_and_blob_range_support(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app
    from app.storage.factory import StorageConfig

    monkeypatch.setenv("RAWTTS_DEFAULT_PROVIDER", "http-worker")
    monkeypatch.setenv("RAWTTS_HTTP_WORKER_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("RAWTTS_SIGNING_SECRET", "test-signing-secret")

    async def busy_warmup(self) -> None:
        raise RawTTSError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "http-worker unhealthy at http://127.0.0.1:9: 503 Service Unavailable",
        )

    monkeypatch.setattr(HttpWorkerProvider, "warmup", busy_warmup)

    app = create_app(
        storage_config=StorageConfig(
            data_dir=tmp_path,
            db_backend="sqlite",
            blob_backend="local",
            sqlite_path=tmp_path / "test.db",
            signing_secret="test-signing-secret",
            blob_url_prefix="/rawtts/blobs",
        ),
        default_provider="http-worker",
    )

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://rawtts.test") as client:
        async with app.router.lifespan_context(app):
            h = await client.get("/health")
            assert h.status_code == 200
            h_body = h.json()
            assert h_body["status"] == "ok"
            assert h_body["default_provider"] == "http-worker"
            assert h_body["provider_health"]["provider"] == "http-worker"
            assert h_body["provider_health"]["ready"] is False
            assert "503" in h_body["provider_health"]["detail"]

            # Store a deterministic WAV blob via BlobStore and test Range / 206 / 416
            wav_bytes = _make_sine_wav(duration_sec=0.25, sample_rate=24000)
            total = len(wav_bytes)
            blob_store = app.state.storage_bundle.blob_store
            await blob_store.put_blob("jobs/test/range.wav", wav_bytes, content_type="audio/wav")
            signed_url = blob_store.sign_url("jobs/test/range.wav")
            token = signed_url.split("/blobs/", 1)[1]

            full = await client.get(f"/blobs/{token}")
            assert full.status_code == 200
            assert full.headers["accept-ranges"] == "bytes"
            assert full.headers["content-length"] == str(total)
            assert full.content == wav_bytes

            head = await client.head(f"/blobs/{token}")
            assert head.status_code == 200
            assert head.headers["accept-ranges"] == "bytes"
            assert head.headers["content-length"] == str(total)
            assert head.content == b""

            part1 = await client.get(f"/blobs/{token}", headers={"Range": "bytes=0-1023"})
            assert part1.status_code == 206
            assert part1.headers["accept-ranges"] == "bytes"
            assert part1.headers["content-range"] == f"bytes 0-1023/{total}"
            assert part1.headers["content-length"] == "1024"
            assert part1.content == wav_bytes[:1024]

            part2 = await client.get(f"/blobs/{token}", headers={"Range": "bytes=0-"})
            assert part2.status_code == 206
            assert part2.headers["content-range"] == f"bytes 0-{total - 1}/{total}"
            assert part2.content == wav_bytes

            part3 = await client.get(f"/blobs/{token}", headers={"Range": "bytes=-128"})
            assert part3.status_code == 206
            assert part3.headers["content-range"] == f"bytes {total - 128}-{total - 1}/{total}"
            assert part3.content == wav_bytes[-128:]

            bad_range = await client.get(f"/blobs/{token}", headers={"Range": "bytes=999999-"})
            assert bad_range.status_code == 416
            assert bad_range.headers["content-range"] == f"bytes */{total}"


@pytest.mark.asyncio
async def test_quality_params_and_health_engine_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app
    from app.models import LanguageTag, ProviderName
    from app.storage.factory import StorageConfig

    adapter_mod = _load_adapter_module()
    captured_fish_payloads: list[dict[str, object]] = []

    def fish_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/tts":
            body = json.loads(request.content.decode("utf-8"))
            captured_fish_payloads.append(body)
            return httpx.Response(
                200,
                content=_make_sine_wav(duration_sec=0.35, sample_rate=44100),
                headers={"Content-Type": "audio/wav"},
            )
        return httpx.Response(404)

    upstream_adapter = adapter_mod.create_app(
        upstream_url="http://fish-speech.test",
        wire_format="json",
        transport=httpx.MockTransport(fish_handler),
    )

    captured_worker_payloads: list[dict[str, object]] = []
    adapter_transport = httpx.ASGITransport(app=upstream_adapter)

    class _CapturingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/health":
                return httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "engine": "fish-speech",
                        "default_engine": "fish-speech",
                        "available_engines": ["fish-speech", "cosyvoice2"],
                        "upstream_ok": True,
                    },
                )
            if request.url.path == "/synthesize":
                captured_worker_payloads.append(json.loads(request.content.decode("utf-8")))
            return await adapter_transport.handle_async_request(request)

    monkeypatch.setenv("RAWTTS_DEFAULT_PROVIDER", "http-worker")
    monkeypatch.setenv("RAWTTS_SIGNING_SECRET", "test-quality-params-secret")

    app = create_app(
        storage_config=StorageConfig(
            data_dir=tmp_path,
            db_backend="sqlite",
            blob_backend="local",
            sqlite_path=tmp_path / "quality.db",
            signing_secret="test-quality-params-secret",
            blob_url_prefix="/rawtts/blobs",
        ),
        default_provider="http-worker",
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://rawtts.test",
    ) as client:
        async with app.router.lifespan_context(app):
            # Swap the http-worker provider instance with our loopback-capturing provider
            router = app.state.inference_router
            router._providers[ProviderName.HTTP_WORKER] = HttpWorkerProvider(
                "http://adapter.test",
                transport=_CapturingTransport(),
            )

            h = await client.get("/health")
            assert h.status_code == 200
            ph = h.json()["provider_health"]
            assert ph["ready"] is True
            assert ph["default_engine"] == "fish-speech"
            assert ph["available_engines"] == ["fish-speech", "cosyvoice2"]
            assert ph["engine"] == "fish-speech"

            voice_resp = await client.post(
                "/api/voices",
                json={
                    "display_name": "Quality Test Voice",
                    "language_tags": [LanguageTag.ZH_TW.value],
                },
            )
            assert voice_resp.status_code == 201
            voice_id = voice_resp.json()["voice_id"]

            # Build a 2.0s WAV with 80% speech tone and 20% quiet pause so SNR >= 18 dB
            n_total = 2 * 24000
            t_arr = np.arange(n_total, dtype=np.float64) / 24000.0
            sig = 0.001 * np.random.default_rng(7).standard_normal(n_total)
            sig[: int(n_total * 0.8)] += 0.25 * np.sin(2.0 * np.pi * 220.0 * t_arr[: int(n_total * 0.8)])
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes((np.clip(sig, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())
            ref_wav = buf.getvalue()
            up = await client.post(
                f"/api/voices/{voice_id}/upload",
                data={"ref_transcript": "測試參考逐字稿。"},
                files={"reference_audio": ("ref.wav", ref_wav, "audio/wav")},
            )
            assert up.status_code == 200

            synth = await client.post(
                "/api/synthesize/preview",
                json={
                    "voice_id": voice_id,
                    "text": "測試品質參數傳遞。",
                    "provider": "http-worker",
                    "engine": "fish-speech",
                    "temperature": 0.25,
                    "top_p": 0.6,
                    "repetition_penalty": 1.2,
                    "chunk_length": 120,
                    "seed": 42,
                },
            )
            assert synth.status_code == 200

    assert len(captured_worker_payloads) == 1
    wp = captured_worker_payloads[0]
    assert wp["engine"] == "fish-speech"
    assert wp["temperature"] == pytest.approx(0.25)
    assert wp["top_p"] == pytest.approx(0.6)
    assert wp["repetition_penalty"] == pytest.approx(1.2)
    assert wp["chunk_length"] == 120
    assert wp["seed"] == 42

    assert len(captured_fish_payloads) == 1
    fp = captured_fish_payloads[0]
    assert fp["temperature"] == pytest.approx(0.25)
    assert fp["top_p"] == pytest.approx(0.6)
    assert fp["repetition_penalty"] == pytest.approx(1.2)
    assert fp["chunk_length"] == 120
    assert fp["seed"] == 42


async def test_http_worker_engine_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """HttpWorkerProvider defaults to cosyvoice2 (via env) and forwards explicit engine overrides."""
    captured: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "default_engine": "cosyvoice2",
                    "available_engines": ["cosyvoice2", "fish-speech"],
                    "loaded_engine": "cosyvoice2",
                },
            )
        if request.url.path == "/warmup":
            return httpx.Response(200, json={"status": "ready"})
        if request.url.path == "/synthesize":
            body = json.loads(request.content.decode("utf-8"))
            captured.append(body)
            sr = 44100 if body.get("engine") == "fish-speech" else 24000
            return httpx.Response(
                200,
                content=_make_sine_wav(duration_sec=0.25, sample_rate=sr),
                headers={"Content-Type": "audio/wav", "X-RawTTS-Sample-Rate": str(sr)},
            )
        return httpx.Response(404)

    monkeypatch.setenv("RAWTTS_HTTP_WORKER_ENGINE", "cosyvoice2")
    provider = HttpWorkerProvider(
        "http://worker.test",
        transport=httpx.MockTransport(handler),
    )

    health = await provider.warmup()
    assert health.default_engine == "cosyvoice2"
    assert health.engine == "cosyvoice2"
    assert health.available_engines == ["cosyvoice2", "fish-speech"]

    segs = [SpeechSegment(kind="text", text="測試引擎預設。")]
    res_default = await provider.synthesize(segs)
    res_auto = await provider.synthesize(segs, quality_params={"engine": "auto", "temperature": 0.4})
    res_fish = await provider.synthesize(
        segs,
        quality_params={"engine": "fish-speech", "temperature": 0.3, "top_p": 0.65},
    )

    assert res_default.sample_rate == 24000
    assert res_auto.sample_rate == 24000
    assert res_fish.sample_rate == 44100

    assert len(captured) == 3
    assert captured[0]["engine"] == "cosyvoice2"
    assert captured[1]["engine"] == "cosyvoice2"
    assert captured[1]["temperature"] == pytest.approx(0.4)
    assert captured[2]["engine"] == "fish-speech"
    assert captured[2]["temperature"] == pytest.approx(0.3)
    assert captured[2]["top_p"] == pytest.approx(0.65)


async def test_fish_speech_adapter_tw2s_and_ref_trim_guard() -> None:
    """Fish Speech adapter converts zh-TW->zh-CN for /v1/tts and trims >15s ref WAVs."""
    adapter_mod = _load_adapter_module()
    from app.synthesis.normalizer import TaiwanTextNormalizer

    normalizer = TaiwanTextNormalizer()
    norm = normalizer.normalize("歡迎使用台灣語音工作站。")
    assert norm.segments[0].text == "歡迎使用台灣語音工作站。"

    captured_tts: list[dict[str, object]] = []

    def fish_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tts":
            captured_tts.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                content=_make_sine_wav(duration_sec=0.3, sample_rate=44100),
                headers={"Content-Type": "audio/wav"},
            )
        return httpx.Response(404)

    app = adapter_mod.create_app(
        upstream_url="http://fish.test",
        wire_format="json",
        max_ref_duration_sec=15.0,
        transport=httpx.MockTransport(fish_handler),
    )

    long_ref = _make_sine_wav(duration_sec=20.0, sample_rate=16000)
    short_ref = _make_sine_wav(duration_sec=5.0, sample_rate=16000)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://adapter.test",
    ) as client:
        resp_long = await client.post(
            "/synthesize",
            json={
                "segments": [{"kind": "speech", "text": "歡迎使用台灣語音工作站。"}],
                "ref_transcript": "大家好，今天天氣晴朗舒爽，非常適合在安靜的室內錄製清晰、自然的人聲基準範本。",
                "ref_audio_b64": base64.b64encode(long_ref).decode("ascii"),
            },
        )
        assert resp_long.status_code == 200

        resp_short = await client.post(
            "/synthesize",
            json={
                "segments": [{"kind": "speech", "text": "歡迎使用台灣語音工作站。"}],
                "ref_transcript": "短參考語音。",
                "ref_audio_b64": base64.b64encode(short_ref).decode("ascii"),
            },
        )
        assert resp_short.status_code == 200

    assert len(captured_tts) == 2
    first = captured_tts[0]
    assert first["text"] == "欢迎使用台湾语音工作站。"
    assert first["references"][0]["text"] == "大家好，今天天气晴朗舒爽，非常适合在安静的室内录制清晰、自然的人声基准范本。"
    trimmed_bytes = base64.b64decode(first["references"][0]["audio"])
    with wave.open(io.BytesIO(trimmed_bytes), "rb") as wf:
        assert wf.getframerate() == 16000
        assert wf.getnframes() / wf.getframerate() == pytest.approx(15.0, abs=1e-3)

    second = captured_tts[1]
    assert base64.b64decode(second["references"][0]["audio"]) == short_ref
