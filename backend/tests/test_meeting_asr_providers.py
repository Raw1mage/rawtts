"""Offline tests for Milestone 2 cloud streaming ASR adapters (A2, A22, A23)."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.main import create_app
from app.meeting.asr_openai import (
    DEFAULT_OPENAI_REALTIME_URL,
    OpenAIRealtimeAsrConfig,
    OpenAIRealtimeAsrProvider,
)
from app.meeting.asr_protocol import (
    StreamingAsrProviderName,
    StreamingAsrSessionConfig,
)
from app.meeting.asr_router import StreamingAsrRouter
from app.meeting.asr_vertex import (
    GeminiLiveAsrProvider,
    ServiceAccountKey,
    SpeakerLabelNormalizer,
    VertexAsrConfig,
    VertexSttV2StreamingProvider,
    load_isolated_service_account,
    mint_gcp_access_token,
)
from app.storage.factory import StorageConfig


def _write_ephemeral_sa_json(
    target: Path,
    *,
    project_id: str = "demo-rawtts-proj",
    client_email: str = "rawtts-stt@demo-rawtts-proj.iam.gserviceaccount.com",
    token_uri: str = "https://oauth2.googleapis.com/token",
) -> tuple[Path, rsa.RSAPrivateKey]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    payload = {
        "type": "service_account",
        "project_id": project_id,
        "client_email": client_email,
        "private_key": pem,
        "token_uri": token_uri,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload), encoding="utf-8")
    return target, private_key


class _FakeVertexSttTransport:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.sent_audio: list[bytes] = []
        self.finished = False
        self.closed = False

    async def send_audio(self, pcm16_bytes: bytes) -> None:
        self.sent_audio.append(pcm16_bytes)

    async def finish(self) -> None:
        self.finished = True

    async def close(self) -> None:
        self.closed = True

    async def responses(self) -> AsyncIterator[Mapping[str, Any]]:
        for item in self._responses:
            if isinstance(item, Exception):
                raise item
            yield item


class _FakeWsConnection:
    def __init__(self, incoming: list[Any]) -> None:
        self._incoming = list(incoming)
        self.sent: list[str] = []
        self.closed = False

    async def send(self, data: str) -> None:
        self.sent.append(data)

    async def recv(self) -> str | bytes:
        if not self._incoming:
            raise StopAsyncIteration
        item = self._incoming.pop(0)
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, (str, bytes)) else json.dumps(item)

    async def close(self) -> None:
        self.closed = True


class _HttpStatusError(RuntimeError):
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def test_speaker_label_normalizer_handles_tags_and_prefixes() -> None:
    norm = SpeakerLabelNormalizer(diarization_enabled=True)
    assert norm.normalize(1) == "Speaker 1"
    assert norm.normalize("2") == "Speaker 2"
    assert norm.normalize("spk_3") == "Speaker 3"
    assert norm.normalize("Speaker 4") == "Speaker 4"
    assert norm.normalize("講者 2") == "Speaker 2"
    assert norm.normalize(0) == "Speaker 1"
    assert norm.normalize("alice") == "Speaker 2"
    assert norm.normalize("alice") == "Speaker 2"

    spk, text = norm.split_prefixed_text("[Speaker 2]: 這是第二位講者")
    assert spk == "Speaker 2"
    assert text == "這是第二位講者"
    spk2, text2 = norm.split_prefixed_text("講者3：討論架構")
    assert spk2 == "Speaker 3"
    assert text2 == "討論架構"

    disabled = SpeakerLabelNormalizer(diarization_enabled=False)
    assert disabled.normalize(5) == "Speaker 1"
    assert disabled.split_prefixed_text("Speaker 2: hello") == ("Speaker 1", "hello")


def test_vertex_credential_isolation_blocks_host_gcloud_and_invalid_files(
    tmp_path: Path,
) -> None:
    gcloud_file = tmp_path / ".config" / "gcloud" / "application_default_credentials.json"
    _write_ephemeral_sa_json(gcloud_file)

    with pytest.raises(RawTTSError) as exc_info:
        load_isolated_service_account(str(gcloud_file), provider="vertex-stt-v2")
    assert exc_info.value.code == ErrorCode.MEETING_ASR_UNCONFIGURED
    assert ".config/gcloud" in exc_info.value.message

    cfg = VertexAsrConfig.from_env(
        {"RAWTTS_GCP_SA_JSON_PATH": str(gcloud_file), "RAWTTS_GCP_PROJECT": "demo-proj"}
    )
    provider = VertexSttV2StreamingProvider(cfg)
    assert provider.is_configured() is False
    assert ".config/gcloud" in (provider.unconfigured_reason() or "")

    bad_file = tmp_path / "not_sa.json"
    bad_file.write_text(json.dumps({"type": "authorized_user"}), encoding="utf-8")
    with pytest.raises(RawTTSError) as exc_bad:
        load_isolated_service_account(str(bad_file), provider="vertex-stt-v2")
    assert exc_bad.value.code == ErrorCode.MEETING_ASR_UNCONFIGURED


@pytest.mark.asyncio
async def test_vertex_in_memory_oauth_token_minting_and_error_mapping(
    tmp_path: Path,
) -> None:
    sa_path, private_key = _write_ephemeral_sa_json(tmp_path / "secrets" / "gcp-sa.json")
    sa = load_isolated_service_account(str(sa_path), provider="vertex-stt-v2")
    captured: dict[str, Any] = {}

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        captured["url"] = str(request.url)
        captured["body"] = body
        return httpx.Response(200, json={"access_token": "ya29.ephemeral-test-token", "expires_in": 3600})

    token = await mint_gcp_access_token(
        sa,
        provider="vertex-stt-v2",
        transport=httpx.MockTransport(_ok_handler),
        now_ts=1_700_000_000,
    )
    assert token == "ya29.ephemeral-test-token"
    assert captured["url"] == "https://oauth2.googleapis.com/token"
    # Verify RS256 JWT assertion signature with the generated RSA public key
    pairs = dict(item.split("=", 1) for item in captured["body"].split("&"))
    assertion = httpx.URL(f"https://x/?a={pairs['assertion']}").params["a"]
    head_b64, claim_b64, sig_b64 = assertion.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)
    claims = json.loads(base64.urlsafe_b64decode(pad(claim_b64)).decode("utf-8"))
    assert claims["iss"] == sa.client_email
    assert claims["exp"] == 1_700_003_600
    private_key.public_key().verify(
        base64.urlsafe_b64decode(pad(sig_b64)),
        f"{head_b64}.{claim_b64}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )

    for status, expected_code in (
        (401, ErrorCode.MEETING_ASR_AUTH_FAILED),
        (403, ErrorCode.MEETING_ASR_AUTH_FAILED),
        (429, ErrorCode.MEETING_ASR_QUOTA_EXCEEDED),
        (503, ErrorCode.MEETING_ASR_STREAM_ERROR),
    ):
        with pytest.raises(RawTTSError) as exc_info:
            await mint_gcp_access_token(
                sa,
                provider="vertex-stt-v2",
                transport=httpx.MockTransport(
                    lambda req, st=status: httpx.Response(st, json={"error": "failed"})
                ),
            )
        assert exc_info.value.code == expected_code
        assert "PRIVATE KEY" not in exc_info.value.message
        assert "ya29." not in exc_info.value.message


@pytest.mark.asyncio
async def test_vertex_stt_v2_streaming_diarization_and_error_semantics(
    tmp_path: Path,
) -> None:
    sa_path, _ = _write_ephemeral_sa_json(tmp_path / "gcp-sa.json")
    cfg = VertexAsrConfig.from_env(
        {
            "RAWTTS_GCP_SA_JSON_PATH": str(sa_path),
            "RAWTTS_GCP_PROJECT": "demo-rawtts-proj",
            "RAWTTS_GCP_LOCATION": "asia-southeast1",
            "RAWTTS_GCP_STT_RECOGNIZER": "meeting-rec",
            "RAWTTS_GCP_STT_MODEL": "chirp_2",
        }
    )
    fake_transport = _FakeVertexSttTransport(
        [
            {
                "results": [
                    {
                        "is_final": False,
                        "result_end_offset": "0.8s",
                        "alternatives": [
                            {
                                "transcript": "今天我們討論",
                                "confidence": 0.81,
                                "words": [
                                    {"start_offset": "0.1s", "end_offset": "0.8s", "speaker_label": "1"}
                                ],
                            }
                        ],
                    }
                ]
            },
            {
                "results": [
                    {
                        "is_final": True,
                        "result_end_offset": {"seconds": 1, "nanos": 600_000_000},
                        "alternatives": [
                            {
                                "transcript": "今天我們討論雲端串流辨識架構。",
                                "confidence": 0.96,
                                "words": [
                                    {"start_offset": "0.1s", "end_offset": "0.8s", "speaker_tag": 1},
                                    {"start_offset": "0.9s", "end_offset": "1.6s", "speaker_tag": 1},
                                ],
                            }
                        ],
                    }
                ]
            },
            {
                "results": [
                    {
                        "is_final": True,
                        "result_end_offset": "3.1s",
                        "alternatives": [
                            {
                                "transcript": "Second speaker confirms zh-TW and en-US hints.",
                                "confidence": 0.93,
                                "words": [
                                    {"start_offset": "1.7s", "end_offset": "3.1s", "speaker_label": "spk_2"}
                                ],
                            }
                        ],
                    }
                ]
            },
        ]
    )
    captured_req: dict[str, Any] = {}

    async def _factory(recognizer: str, req_cfg: dict[str, Any], token: str) -> _FakeVertexSttTransport:
        captured_req["recognizer"] = recognizer
        captured_req["req_cfg"] = req_cfg
        captured_req["token"] = token
        return fake_transport

    async def _minter(sa: ServiceAccountKey, provider: str) -> str:
        assert provider == "vertex-stt-v2"
        return "in-mem-token-123"

    provider = VertexSttV2StreamingProvider(cfg, stream_factory=_factory, token_minter=_minter)
    assert provider.is_configured() is True

    session = await provider.open_session(
        StreamingAsrSessionConfig(
            meeting_id="mtg_0123456789abcdef",
            language_hints=("zh-TW", "en-US"),
            diarization_enabled=True,
            max_speakers=4,
        )
    )
    assert captured_req["recognizer"] == "projects/demo-rawtts-proj/locations/asia-southeast1/recognizers/meeting-rec"
    assert captured_req["req_cfg"]["config"]["language_codes"] == ["zh-TW", "en-US"]
    assert captured_req["req_cfg"]["config"]["features"]["diarization_config"]["max_speaker_count"] == 4

    await session.send_audio(b"\x00\x01" * 3200)
    await session.finish()
    events = [ev async for ev in session.events()]
    await session.close()

    assert len(events) == 3
    assert [e.event_seq for e in events] == [1, 2, 3]
    assert events[0].is_final is False and events[1].is_final is True
    assert events[0].utterance_id == events[1].utterance_id
    assert events[2].utterance_id != events[1].utterance_id
    assert events[1].speaker_label == "Speaker 1"
    assert events[1].start_ms == 100 and events[1].end_ms == 1600
    assert events[2].speaker_label == "Speaker 2"
    assert events[2].start_ms == 1700 and events[2].end_ms == 3100
    assert fake_transport.finished is True and fake_transport.closed is True

    # Mid-stream interruption after partial -> MEETING_ASR_STREAM_ERROR with INDETERMINATE
    interrupted = _FakeVertexSttTransport(
        [
            {"results": [{"is_final": False, "alternatives": [{"transcript": "部分內容"}]}]},
            ConnectionResetError("grpc broken pipe"),
        ]
    )

    async def _interrupted_factory(r: str, c: dict[str, Any], t: str) -> _FakeVertexSttTransport:
        return interrupted

    p_drop = VertexSttV2StreamingProvider(cfg, stream_factory=_interrupted_factory, token_minter=_minter)
    s_drop = await p_drop.open_session(StreamingAsrSessionConfig(meeting_id="mtg_drop1234567890"))
    collected = []
    with pytest.raises(RawTTSError) as exc_drop:
        async for ev in s_drop.events():
            collected.append(ev)
    assert len(collected) == 1
    assert exc_drop.value.code == ErrorCode.MEETING_ASR_STREAM_ERROR
    assert exc_drop.value.outcome == OutcomeClass.INDETERMINATE
    assert exc_drop.value.details.get("had_partial") is True
    assert exc_drop.value.details.get("fallback_used") is False


@pytest.mark.asyncio
async def test_gemini_live_asr_streaming_and_errors(tmp_path: Path) -> None:
    sa_path, _ = _write_ephemeral_sa_json(tmp_path / "gcp-sa.json")
    cfg = VertexAsrConfig.from_env(
        {
            "RAWTTS_GCP_SA_JSON_PATH": str(sa_path),
            "RAWTTS_GCP_PROJECT": "demo-rawtts-proj",
            "RAWTTS_GCP_GEMINI_LOCATION": "us-central1",
            "RAWTTS_GCP_GEMINI_LIVE_MODEL": "gemini-2.5-flash",
        }
    )
    fake_ws = _FakeWsConnection(
        [
            {"setupComplete": {}},
            {"serverContent": {"modelTurn": {"parts": [{"text": "Speaker 1: 大家好，"}]}, "turnComplete": False}},
            {"serverContent": {"modelTurn": {"parts": [{"text": "會議開始。"}]}, "turnComplete": True}},
            {"serverContent": {"inputTranscription": {"text": "[Speaker 2]: 同意進入 Milestone 2。"}, "turnComplete": True}},
        ]
    )
    seen_connect: dict[str, Any] = {}

    async def _ws_factory(url: str, headers: dict[str, str]) -> _FakeWsConnection:
        seen_connect["url"] = url
        seen_connect["headers"] = headers
        return fake_ws

    async def _minter(sa: ServiceAccountKey, provider: str) -> str:
        return "gemini-bearer-xyz"

    provider = GeminiLiveAsrProvider(cfg, ws_connect_factory=_ws_factory, token_minter=_minter)
    session = await provider.open_session(
        StreamingAsrSessionConfig(meeting_id="mtg_geminilive1234", language_hints=("zh-TW", "en-US"))
    )
    assert "BidiGenerateContent" in seen_connect["url"]
    assert seen_connect["headers"]["Authorization"] == "Bearer gemini-bearer-xyz"
    setup_frame = json.loads(fake_ws.sent[0])
    assert "gemini-2.5-flash" in setup_frame["setup"]["model"]

    await session.send_audio(b"\x00\x00" * 6400)  # 400ms
    await session.finish()
    events = [ev async for ev in session.events()]
    await session.close()

    assert len(events) == 3
    assert events[0].is_final is False and events[0].text == "大家好，"
    assert events[1].is_final is True and events[1].text == "大家好，會議開始。"
    assert events[1].speaker_label == "Speaker 1"
    assert events[0].utterance_id == events[1].utterance_id
    assert events[2].is_final is True and events[2].speaker_label == "Speaker 2"
    assert events[2].text == "同意進入 Milestone 2。"
    audio_frame = json.loads(fake_ws.sent[1])
    assert audio_frame["realtimeInput"]["mediaChunks"][0]["mimeType"] == "audio/pcm;rate=16000"
    assert json.loads(fake_ws.sent[2])["clientContent"]["turnComplete"] is True

    # Handshake 429 quota error -> MEETING_ASR_QUOTA_EXCEEDED
    async def _quota_ws(url: str, headers: dict[str, str]) -> _FakeWsConnection:
        raise _HttpStatusError("RESOURCE_EXHAUSTED", 429)

    p_quota = GeminiLiveAsrProvider(cfg, ws_connect_factory=_quota_ws, token_minter=_minter)
    with pytest.raises(RawTTSError) as exc_q:
        await p_quota.open_session(StreamingAsrSessionConfig(meeting_id="mtg_quota123456789"))
    assert exc_q.value.code == ErrorCode.MEETING_ASR_QUOTA_EXCEEDED
    assert exc_q.value.details.get("fallback_used") is False


@pytest.mark.asyncio
async def test_openai_realtime_asr_streaming_vad_and_error_mapping() -> None:
    cfg = OpenAIRealtimeAsrConfig.from_env(
        {
            "RAWTTS_OPENAI_API_KEY": "sk-test-secret-never-log",
            "RAWTTS_OPENAI_REALTIME_URL": "wss://proxy.example.test/v1/realtime?intent=transcription",
            "RAWTTS_OPENAI_ASR_MODEL": "gpt-4o-mini-transcribe",
        }
    )
    fake_ws = _FakeWsConnection(
        [
            {"type": "input_audio_buffer.speech_started", "audio_start_ms": 200},
            {"type": "conversation.item.input_audio_transcription.delta", "item_id": "itm_1", "delta": "測試即時"},
            {"type": "input_audio_buffer.speech_stopped", "audio_end_ms": 1400},
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": "itm_1",
                "transcript": "測試即時轉錄與 server VAD。",
            },
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": "itm_2",
                "speaker": "spk_2",
                "transcript": "第二位講者確認通過。",
            },
        ]
    )
    seen: dict[str, Any] = {}

    async def _ws_factory(url: str, headers: dict[str, str]) -> _FakeWsConnection:
        seen["url"] = url
        seen["headers"] = headers
        return fake_ws

    provider = OpenAIRealtimeAsrProvider(cfg, ws_connect_factory=_ws_factory)
    assert provider.is_configured() is True
    session = await provider.open_session(
        StreamingAsrSessionConfig(meeting_id="mtg_openai12345678", language_hints=("zh-TW", "en-US"))
    )
    assert seen["url"] == "wss://proxy.example.test/v1/realtime?intent=transcription"
    assert seen["headers"]["Authorization"] == "Bearer sk-test-secret-never-log"
    assert seen["headers"]["OpenAI-Beta"] == "realtime=v1"

    update_msg = json.loads(fake_ws.sent[0])
    assert update_msg["type"] == "transcription_session.update"
    assert update_msg["session"]["input_audio_format"] == "pcm16"
    assert update_msg["session"]["input_audio_transcription"] == {
        "model": "gpt-4o-mini-transcribe",
        "language": "zh",
    }
    assert update_msg["session"]["turn_detection"]["type"] == "server_vad"

    await session.send_audio(b"\x01\x02" * 6400)
    await session.finish()
    events = [ev async for ev in session.events()]
    await session.close()

    assert len(events) == 3
    assert events[0].is_final is False and events[0].text == "測試即時"
    assert events[1].is_final is True and events[1].text == "測試即時轉錄與 server VAD。"
    assert events[0].utterance_id == events[1].utterance_id
    assert events[1].speaker_label == "Speaker 1"
    assert events[1].start_ms == 200 and events[1].end_ms >= 1400
    assert events[2].speaker_label == "Speaker 2"
    assert json.loads(fake_ws.sent[1])["type"] == "input_audio_buffer.append"
    assert json.loads(fake_ws.sent[2])["type"] == "input_audio_buffer.commit"

    # Unconfigured guard
    unconfigured = OpenAIRealtimeAsrProvider.from_env({})
    assert unconfigured.is_configured() is False
    assert unconfigured._config.realtime_url == DEFAULT_OPENAI_REALTIME_URL
    with pytest.raises(RawTTSError) as exc_unconf:
        await unconfigured.open_session(StreamingAsrSessionConfig(meeting_id="mtg_unconf12345678"))
    assert exc_unconf.value.code == ErrorCode.MEETING_ASR_UNCONFIGURED

    # Error mapping: 401/403 -> AUTH_FAILED, 429 -> QUOTA_EXCEEDED, server error -> STREAM_ERROR
    for status, expected in (
        (401, ErrorCode.MEETING_ASR_AUTH_FAILED),
        (403, ErrorCode.MEETING_ASR_AUTH_FAILED),
        (429, ErrorCode.MEETING_ASR_QUOTA_EXCEEDED),
        (500, ErrorCode.MEETING_ASR_STREAM_ERROR),
    ):
        async def _fail_ws(url: str, headers: dict[str, str], st: int = status) -> _FakeWsConnection:
            raise _HttpStatusError("upstream rejected", st)

        p_fail = OpenAIRealtimeAsrProvider(cfg, ws_connect_factory=_fail_ws)
        with pytest.raises(RawTTSError) as exc_fail:
            await p_fail.open_session(StreamingAsrSessionConfig(meeting_id="mtg_fail1234567890"))
        assert exc_fail.value.code == expected
        assert "sk-test-secret-never-log" not in exc_fail.value.message
        assert exc_fail.value.details.get("fallback_used") is False

    # Server JSON error event with insufficient_quota -> MEETING_ASR_QUOTA_EXCEEDED
    err_ws = _FakeWsConnection(
        [{"type": "error", "error": {"code": "insufficient_quota", "message": "Quota exceeded"}}]
    )

    async def _err_event_ws(url: str, headers: dict[str, str]) -> _FakeWsConnection:
        return err_ws

    p_err_ev = OpenAIRealtimeAsrProvider(cfg, ws_connect_factory=_err_event_ws)
    s_err_ev = await p_err_ev.open_session(StreamingAsrSessionConfig(meeting_id="mtg_errev123456789"))
    with pytest.raises(RawTTSError) as exc_ev:
        _ = [ev async for ev in s_err_ev.events()]
    assert exc_ev.value.code == ErrorCode.MEETING_ASR_QUOTA_EXCEEDED


@pytest.mark.asyncio
async def test_router_registers_all_cloud_adapters_truthfully_with_zero_fallback(
    tmp_path: Path,
) -> None:
    # 1. Empty env: mock configured, all 3 cloud adapters unconfigured with explicit reasons
    empty_router = StreamingAsrRouter(env={})
    summary = empty_router.provider_summary()
    assert summary["default_provider"] == "mock"
    by_name = {item["provider"]: item for item in summary["providers"]}
    assert set(by_name.keys()) == {"mock", "vertex-stt-v2", "gemini-live", "openai-realtime"}
    assert by_name["mock"] == {"provider": "mock", "configured": True, "reason": None}
    for cloud in ("vertex-stt-v2", "gemini-live", "openai-realtime"):
        assert by_name[cloud]["configured"] is False
        assert by_name[cloud]["reason"] and "not yet registered" not in by_name[cloud]["reason"]

    # 2. Configured env: all 4 providers truthfully reported via /api/meetings/providers
    sa_path, _ = _write_ephemeral_sa_json(tmp_path / "run_secrets" / "gcp-stt-sa.json")
    configured_router = StreamingAsrRouter(
        env={
            "RAWTTS_MEETING_ASR_PROVIDER": "vertex-stt-v2",
            "RAWTTS_GCP_SA_JSON_PATH": str(sa_path),
            "RAWTTS_GCP_PROJECT": "demo-rawtts-proj",
            "RAWTTS_OPENAI_API_KEY": "sk-configured-test",
        }
    )
    app = create_app(
        storage_config=StorageConfig(
            data_dir=tmp_path / "data",
            sqlite_path=tmp_path / "data" / "rawtts.sqlite",
            signing_secret="test-secret",
        ),
        api_token="",
        meeting_asr_router=configured_router,
    )
    with TestClient(app) as client:
        resp = client.get("/api/meetings/providers")
        assert resp.status_code == 200
        body = resp.json()
        assert body["default_asr_provider"] == "vertex-stt-v2"
        api_by_name = {p["provider"]: p for p in body["asr_providers"]}
        for name in ("mock", "vertex-stt-v2", "gemini-live", "openai-realtime"):
            assert api_by_name[name] == {"provider": name, "configured": True, "reason": None}

    # 3. Failing cloud provider propagates typed error (NEVER falls back to mock)
    async def _auth_fail_factory(r: str, c: dict[str, Any], t: str) -> _FakeVertexSttTransport:
        raise _HttpStatusError("PERMISSION_DENIED", 403)

    async def _minter(sa: ServiceAccountKey, provider: str) -> str:
        return "tok"

    failing_vertex = VertexSttV2StreamingProvider(
        VertexAsrConfig.from_env(
            {"RAWTTS_GCP_SA_JSON_PATH": str(sa_path), "RAWTTS_GCP_PROJECT": "demo-rawtts-proj"}
        ),
        stream_factory=_auth_fail_factory,
        token_minter=_minter,
    )
    strict_router = StreamingAsrRouter(
        providers={StreamingAsrProviderName.VERTEX_STT_V2: failing_vertex},
        default_provider=StreamingAsrProviderName.VERTEX_STT_V2,
        env={},
    )
    with pytest.raises(RawTTSError) as exc_nf:
        await strict_router.open_session(
            StreamingAsrSessionConfig(meeting_id="mtg_nofallback1234"),
            provider_name=StreamingAsrProviderName.VERTEX_STT_V2,
        )
    assert exc_nf.value.code == ErrorCode.MEETING_ASR_AUTH_FAILED
    assert exc_nf.value.details.get("fallback_used") is False
