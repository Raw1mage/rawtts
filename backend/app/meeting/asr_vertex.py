"""GCP Vertex STT v2 streaming and Gemini Live WS ASR adapters (A22 leaf)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.meeting.asr_protocol import (
    PCM16_BYTES_PER_MS, StreamingAsrProviderName, StreamingAsrSession,
    StreamingAsrSessionConfig, TranscriptEvent, new_utterance_id,
)

DEFAULT_GCP_SA_JSON_PATH = "/run/secrets/gcp-stt-sa.json"
_GCP_CLOUD_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
_SPEAKER_NUM_RE = re.compile(r"(?:speaker|spk|講者|s)[_\-\s]*(\d+)", re.IGNORECASE)
_SPEAKER_PREFIX_RE = re.compile(
    r"^\s*(?:\[\s*([^\]]{1,32})\s*\]|((?:speaker|spk|講者)[_\-\s]*\d+))\s*[:：]\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _field(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, Mapping) else getattr(obj, key, default)


def _asr_err(
    code: ErrorCode, msg: str, provider: str, *,
    outcome: OutcomeClass = OutcomeClass.FAILED, extra: dict[str, Any] | None = None,
) -> RawTTSError:
    details: dict[str, Any] = {"provider": provider, "fallback_used": False, **(extra or {})}
    return RawTTSError(code, msg, outcome=outcome, details=details)


def _is_forbidden_gcloud_path(raw_path: str) -> bool:
    """Block host ~/.config/gcloud paths to enforce container credential isolation."""
    parts = Path(os.path.abspath(os.path.expanduser(raw_path))).parts
    return any(parts[i] == ".config" and parts[i + 1] == "gcloud" for i in range(len(parts) - 1))


def _parse_duration_ms(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, timedelta):
        return max(0, int(value.total_seconds() * 1000))
    if isinstance(value, str):
        s = value.strip()
        try:
            scale = 1 if s.endswith("ms") else (1000 if s.endswith("s") else 1)
            num_s = s[:-2] if s.endswith("ms") else (s[:-1] if s.endswith("s") else s)
            return max(0, int(float(num_s) * scale))
        except ValueError:
            return 0
    sec, nanos = _field(value, "seconds"), _field(value, "nanos")
    return max(0, int(float(sec or 0) * 1000 + float(nanos or 0) / 1_000_000)) if (sec is not None or nanos is not None) else 0


class SpeakerLabelNormalizer:
    """Normalize provider speaker tags into canonical 'Speaker 1..N' labels."""

    def __init__(self, *, diarization_enabled: bool = True) -> None:
        self._enabled, self._map = diarization_enabled, {}

    def _slot(self, key: str) -> str:
        return self._map.setdefault(key, f"Speaker {len(self._map) + 1}")

    def normalize(self, raw_tag: Any) -> str:
        if not self._enabled or raw_tag is None:
            return "Speaker 1"
        if isinstance(raw_tag, int):
            return f"Speaker {raw_tag}" if raw_tag > 0 else self._slot(f"int:{raw_tag}")
        text = str(raw_tag).strip()
        if not text:
            return "Speaker 1"
        if text.isdigit():
            return f"Speaker {int(text)}" if int(text) > 0 else self._slot(f"int:{int(text)}")
        if (m := _SPEAKER_NUM_RE.fullmatch(text)):
            return f"Speaker {int(m.group(1))}" if int(m.group(1)) > 0 else self._slot(f"tag:{text.lower()}")
        return self._slot(text.lower())

    def split_prefixed_text(self, text: str, *, default_speaker: str = "Speaker 1") -> tuple[str, str]:
        cleaned = text.strip()
        if not (m := _SPEAKER_PREFIX_RE.match(cleaned)):
            return (default_speaker if self._enabled else "Speaker 1", cleaned)
        return (self.normalize(m.group(1) or m.group(2)), m.group(3).strip())


@dataclass(frozen=True, slots=True)
class ServiceAccountKey:
    """Validated GCP Service Account metadata parsed from container-isolated JSON."""

    client_email: str
    private_key_pem: str
    token_uri: str = _DEFAULT_TOKEN_URI
    project_id: str | None = None


def load_isolated_service_account(sa_json_path: str, *, provider: str) -> ServiceAccountKey:
    """Load and validate container-isolated GCP Service Account JSON (never host gcloud)."""
    raw = sa_json_path.strip()
    if not raw:
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' requires RAWTTS_GCP_SA_JSON_PATH or GOOGLE_APPLICATION_CREDENTIALS.", provider)
    if _is_forbidden_gcloud_path(raw):
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' refuses host ~/.config/gcloud credentials; mount a container-isolated SA JSON.", provider)
    if not os.path.isfile(raw):
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' Service Account file not found at '{raw}'.", provider)
    try:
        payload = json.loads(Path(raw).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' could not parse Service Account JSON.", provider) from exc
    if not isinstance(payload, dict) or payload.get("type") != "service_account":
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' requires a valid GCP service_account JSON file.", provider)
    email, pkey = str(payload.get("client_email", "")).strip(), str(payload.get("private_key", "")).strip()
    if not email or not pkey:
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' Service Account JSON missing client_email or private_key.", provider)
    return ServiceAccountKey(email, pkey, str(payload.get("token_uri", _DEFAULT_TOKEN_URI)).strip() or _DEFAULT_TOKEN_URI, str(payload.get("project_id", "")).strip() or None)


async def mint_gcp_access_token(
    sa: ServiceAccountKey, *, provider: str, scope: str = _GCP_CLOUD_SCOPE,
    transport: httpx.AsyncBaseTransport | None = None, timeout_sec: float = 15.0, now_ts: int | None = None,
) -> str:
    """Mint a short-lived GCP OAuth2 bearer token strictly in memory (never persisted or logged)."""
    try:
        key = serialization.load_pem_private_key(sa.private_key_pem.encode("utf-8"), password=None)
    except ValueError as exc:
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' SA private_key is invalid.", provider) from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, f"Provider '{provider}' SA private_key must be RSA.", provider)
    iat = int(now_ts if now_ts is not None else time.time())
    hdr = _b64u(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    clm = _b64u(json.dumps({"iss": sa.client_email, "scope": scope, "aud": sa.token_uri, "iat": iat, "exp": iat + 3600}, separators=(",", ":")).encode("utf-8"))
    sig = _b64u(key.sign(f"{hdr}.{clm}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256()))
    try:
        async with httpx.AsyncClient(transport=transport, timeout=timeout_sec) as client:
            resp = await client.post(
                sa.token_uri,
                data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": f"{hdr}.{clm}.{sig}"},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
    except httpx.HTTPError as exc:
        raise _asr_err(ErrorCode.MEETING_ASR_STREAM_ERROR, f"Provider '{provider}' OAuth token exchange transport error.", provider) from exc
    if resp.status_code in (401, 403):
        raise _asr_err(ErrorCode.MEETING_ASR_AUTH_FAILED, f"Provider '{provider}' rejected SA OAuth exchange (HTTP {resp.status_code}).", provider, extra={"status_code": resp.status_code})
    if resp.status_code == 429:
        raise _asr_err(ErrorCode.MEETING_ASR_QUOTA_EXCEEDED, f"Provider '{provider}' OAuth token endpoint rate limited (HTTP 429).", provider, extra={"status_code": 429})
    if resp.status_code >= 400:
        err_kind = str(resp.json().get("error", "")).lower() if resp.headers.get("content-type", "").startswith("application/json") else ""
        code = ErrorCode.MEETING_ASR_AUTH_FAILED if err_kind in ("invalid_grant", "unauthorized_client", "access_denied") else ErrorCode.MEETING_ASR_STREAM_ERROR
        raise _asr_err(code, f"Provider '{provider}' OAuth token exchange failed (HTTP {resp.status_code}).", provider, extra={"status_code": resp.status_code})
    token = str(resp.json().get("access_token", "")).strip() if resp.headers.get("content-type", "").startswith("application/json") else ""
    if not token:
        raise _asr_err(ErrorCode.MEETING_ASR_AUTH_FAILED, f"Provider '{provider}' OAuth response omitted access_token.", provider)
    return token


def classify_vertex_error(exc: Exception, *, provider: str, had_partial: bool = False) -> RawTTSError:
    """Map GCP/Vertex transport & status exceptions into strict non-fallback RawTTSError."""
    if isinstance(exc, RawTTSError):
        return exc
    status_code = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None) or getattr(exc, "code", None)
    if callable(status_code):
        try:
            status_code = status_code()
        except Exception:
            status_code = None
    hint = f"{status_code or ''} {exc}".upper()
    if status_code in (401, 403) or any(t in hint for t in ("UNAUTHENTICATED", "PERMISSION_DENIED", "401", "403")):
        return _asr_err(ErrorCode.MEETING_ASR_AUTH_FAILED, f"Provider '{provider}' authentication or IAM authorization failed; silent fallback is disabled.", provider)
    if status_code == 429 or any(t in hint for t in ("RESOURCE_EXHAUSTED", "429", "QUOTA")):
        return _asr_err(ErrorCode.MEETING_ASR_QUOTA_EXCEEDED, f"Provider '{provider}' quota or rate limit exceeded; silent fallback is disabled.", provider)
    return _asr_err(
        ErrorCode.MEETING_ASR_STREAM_ERROR,
        f"Provider '{provider}' upstream stream failed ({type(exc).__name__}); silent fallback is disabled.",
        provider, outcome=OutcomeClass.INDETERMINATE if had_partial else OutcomeClass.FAILED, extra={"had_partial": had_partial},
    )


@dataclass(frozen=True, slots=True)
class VertexAsrConfig:
    """Container-isolated GCP Vertex STT v2 & Gemini Live configuration."""

    sa_json_path: str = ""
    project: str = ""
    location: str = "global"
    recognizer: str = "_"
    stt_model: str = "latest_long"
    gemini_location: str = "us-central1"
    gemini_model: str = "gemini-2.0-flash-live-preview-04-09"
    gemini_ws_url: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> VertexAsrConfig:
        src = env if env is not None else os.environ
        sa_path = src.get("RAWTTS_GCP_SA_JSON_PATH", "").strip() or src.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        if not sa_path and os.path.isfile(DEFAULT_GCP_SA_JSON_PATH):
            sa_path = DEFAULT_GCP_SA_JSON_PATH
        loc = src.get("RAWTTS_GCP_LOCATION", "").strip() or "global"
        return cls(
            sa_json_path=sa_path, project=src.get("RAWTTS_GCP_PROJECT", "").strip(), location=loc,
            recognizer=src.get("RAWTTS_GCP_STT_RECOGNIZER", "").strip() or "_",
            stt_model=src.get("RAWTTS_GCP_STT_MODEL", "").strip() or "latest_long",
            gemini_location=src.get("RAWTTS_GCP_GEMINI_LOCATION", "").strip() or (loc if loc != "global" else "us-central1"),
            gemini_model=src.get("RAWTTS_GCP_GEMINI_LIVE_MODEL", "").strip() or "gemini-2.0-flash-live-preview-04-09",
            gemini_ws_url=src.get("RAWTTS_GCP_GEMINI_LIVE_URL", "").strip() or None,
        )

    def missing_reason(self, *, provider: str) -> str | None:
        if self.sa_json_path and _is_forbidden_gcloud_path(self.sa_json_path):
            return f"Provider '{provider}' refuses host ~/.config/gcloud credentials; mount a container-isolated SA JSON."
        missing = [
            msg for cond, msg in (
                (not self.sa_json_path, "RAWTTS_GCP_SA_JSON_PATH / GOOGLE_APPLICATION_CREDENTIALS"),
                (bool(self.sa_json_path) and not os.path.isfile(self.sa_json_path), f"GCP SA JSON missing at {self.sa_json_path}"),
                (not self.project, "RAWTTS_GCP_PROJECT"),
                (not self.recognizer, "RAWTTS_GCP_STT_RECOGNIZER"),
            ) if cond
        ]
        return f"Provider '{provider}' requires container-isolated GCP config ({', '.join(missing)}); silent fallback to mock is disabled." if missing else None


class VertexSttStreamTransport(Protocol):
    async def send_audio(self, pcm16_bytes: bytes) -> None: ...
    async def finish(self) -> None: ...
    async def close(self) -> None: ...
    def responses(self) -> AsyncIterator[Mapping[str, Any]]: ...


class GeminiWsConnection(Protocol):
    async def send(self, data: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


TokenMinterFn = Callable[[ServiceAccountKey, str], Awaitable[str]]
SttStreamFactoryFn = Callable[[str, dict[str, Any], str], Awaitable[VertexSttStreamTransport]]
WsConnectFactoryFn = Callable[[str, dict[str, str]], Awaitable[GeminiWsConnection]]


async def _default_stt_stream_factory(recognizer: str, req_cfg: dict[str, Any], access_token: str) -> VertexSttStreamTransport:
    try:
        from google.cloud.speech_v2 import SpeechAsyncClient  # type: ignore[import-not-found]
        from google.cloud.speech_v2.types import cloud_speech  # type: ignore[import-not-found]
        from google.oauth2.credentials import Credentials  # type: ignore[import-not-found]
    except ImportError as exc:
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, "Provider 'vertex-stt-v2' requires google-cloud-speech installed in the runtime.", StreamingAsrProviderName.VERTEX_STT_V2.value) from exc
    client = SpeechAsyncClient(credentials=Credentials(token=access_token))
    audio_q: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def _req_iter() -> AsyncIterator[Any]:
        yield cloud_speech.StreamingRecognizeRequest(
            recognizer=recognizer,
            streaming_config=cloud_speech.StreamingRecognitionConfig(
                config=cloud_speech.RecognitionConfig(**req_cfg["config"]),
                streaming_features=cloud_speech.StreamingRecognitionFeatures(interim_results=True),
            ),
        )
        while (chunk := await audio_q.get()) is not None:
            yield cloud_speech.StreamingRecognizeRequest(audio=chunk)

    stream = await client.streaming_recognize(requests=_req_iter())

    class _GrpcTransport:
        async def send_audio(self, pcm16_bytes: bytes) -> None: await audio_q.put(pcm16_bytes)
        async def finish(self) -> None: await audio_q.put(None)
        async def close(self) -> None: await audio_q.put(None)
        async def responses(self) -> AsyncIterator[Mapping[str, Any]]:
            async for resp in stream:
                yield resp  # type: ignore[misc]

    return _GrpcTransport()


async def _default_ws_connect(url: str, headers: dict[str, str]) -> GeminiWsConnection:
    try:
        import websockets  # type: ignore[import-not-found]
    except ImportError as exc:
        raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, "Provider 'gemini-live' requires websockets installed in the runtime.", StreamingAsrProviderName.GEMINI_LIVE.value) from exc
    return await websockets.connect(url, additional_headers=headers)  # type: ignore[return-value]


class _VertexProviderBase:
    """Shared container-isolated config & in-memory token minting for GCP Vertex providers."""

    _provider_name: StreamingAsrProviderName

    def __init__(self, config: VertexAsrConfig | None = None, *, token_minter: TokenMinterFn | None = None) -> None:
        self._config, self._token_minter = config or VertexAsrConfig.from_env(), token_minter

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Any:
        return cls(VertexAsrConfig.from_env(env))

    @property
    def name(self) -> StreamingAsrProviderName:
        return self._provider_name

    def is_configured(self) -> bool:
        return self.unconfigured_reason() is None

    def unconfigured_reason(self) -> str | None:
        return self._config.missing_reason(provider=self.name.value)

    async def _acquire_token(self) -> str:
        if (reason := self.unconfigured_reason()) is not None:
            raise _asr_err(ErrorCode.MEETING_ASR_UNCONFIGURED, reason, self.name.value)
        sa = load_isolated_service_account(self._config.sa_json_path, provider=self.name.value)
        return await self._token_minter(sa, self.name.value) if self._token_minter else await mint_gcp_access_token(sa, provider=self.name.value)


class _VertexSessionBase:
    """Shared lifecycle error wrapping, event creation, and close cleanup for Vertex sessions."""

    _provider: str

    def __init__(self, config: StreamingAsrSessionConfig, closer: Callable[[], Awaitable[None]]) -> None:
        self._config, self._closer = config, closer
        self._norm = SpeakerLabelNormalizer(diarization_enabled=config.diarization_enabled)
        self._seq, self._uid, self._had_partial, self._closed = 0, new_utterance_id(), False, False

    async def _guard(self, coro: Awaitable[Any]) -> Any:
        try:
            return await coro
        except Exception as exc:
            raise classify_vertex_error(exc, provider=self._provider, had_partial=self._had_partial) from exc

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                await self._closer()
            except Exception:
                pass

    def _next_event(
        self, *, speaker: str, start_ms: int, end_ms: int, is_final: bool, text: str, confidence: float
    ) -> TranscriptEvent:
        self._seq += 1
        self._had_partial = True
        return TranscriptEvent(
            event_seq=self._seq, meeting_id=self._config.meeting_id, utterance_id=self._uid,
            speaker_label=speaker, start_ms=start_ms, end_ms=max(start_ms, end_ms),
            is_final=is_final, text=text, confidence=confidence,
        )


class _VertexSttV2Session(_VertexSessionBase):
    """Active StreamingAsrSession backed by GCP Speech-to-Text v2 streaming transport."""

    _provider = StreamingAsrProviderName.VERTEX_STT_V2.value

    def __init__(self, config: StreamingAsrSessionConfig, transport: VertexSttStreamTransport) -> None:
        super().__init__(config, transport.close)
        self._transport, self._last_end_ms = transport, 0

    async def send_audio(self, pcm16_bytes: bytes) -> None:
        if not self._closed and pcm16_bytes:
            await self._guard(self._transport.send_audio(pcm16_bytes))

    async def finish(self) -> None:
        if not self._closed:
            await self._guard(self._transport.finish())

    def _extract_events(self, raw_resp: Any) -> list[TranscriptEvent]:
        out: list[TranscriptEvent] = []
        for res in _field(raw_resp, "results", []) or []:
            alts = _field(res, "alternatives", []) or []
            if not alts or not (transcript := str(_field(alts[0], "transcript", "") or "").strip()):
                continue
            alt, is_final = alts[0], bool(_field(res, "is_final", False))
            words = _field(alt, "words", []) or []
            start_ms, end_ms = self._last_end_ms, _parse_duration_ms(_field(res, "result_end_offset"))
            raw_speaker: Any = None
            if words:
                start_ms = _parse_duration_ms(_field(words[0], "start_offset"))
                end_ms = max(end_ms, _parse_duration_ms(_field(words[-1], "end_offset")))
                raw_speaker = next((c for w in reversed(words) if (c := _field(w, "speaker_label") or _field(w, "speaker_tag")) is not None and str(c).strip()), None)
            raw_speaker = raw_speaker if raw_speaker is not None else (_field(res, "speaker_label") or _field(res, "speaker_tag"))
            conf = min(1.0, max(0.0, float(_field(alt, "confidence", 0.9 if is_final else 0.75) or (0.9 if is_final else 0.75))))
            ev = self._next_event(speaker=self._norm.normalize(raw_speaker), start_ms=start_ms, end_ms=end_ms, is_final=is_final, text=transcript, confidence=conf)
            out.append(ev)
            if is_final:
                self._last_end_ms, self._uid = ev.end_ms, new_utterance_id()
        return out

    async def events(self) -> AsyncIterator[TranscriptEvent]:
        try:
            async for raw_resp in self._transport.responses():
                for ev in self._extract_events(raw_resp):
                    yield ev
        except Exception as exc:
            raise classify_vertex_error(exc, provider=self._provider, had_partial=self._had_partial) from exc


class VertexSttV2StreamingProvider(_VertexProviderBase):
    """GCP Cloud Speech-to-Text v2 streaming provider with native diarization (A22)."""

    _provider_name = StreamingAsrProviderName.VERTEX_STT_V2

    def __init__(
        self, config: VertexAsrConfig | None = None, *,
        stream_factory: SttStreamFactoryFn | None = None, token_minter: TokenMinterFn | None = None,
    ) -> None:
        super().__init__(config, token_minter=token_minter)
        self._stream_factory = stream_factory or _default_stt_stream_factory

    def build_recognition_request_config(self, session_cfg: StreamingAsrSessionConfig) -> dict[str, Any]:
        features: dict[str, Any] = {"enable_automatic_punctuation": True, "enable_word_time_offsets": True}
        if session_cfg.diarization_enabled:
            features["diarization_config"] = {"min_speaker_count": 1, "max_speaker_count": max(1, session_cfg.max_speakers)}
        return {
            "recognizer": f"projects/{self._config.project}/locations/{self._config.location}/recognizers/{self._config.recognizer}",
            "config": {
                "explicit_decoding_config": {"encoding": "LINEAR16", "sample_rate_hertz": session_cfg.sample_rate, "audio_channel_count": 1},
                "language_codes": list(session_cfg.language_hints) or ["zh-TW", "en-US"],
                "model": self._config.stt_model, "features": features,
            },
            "streaming_features": {"interim_results": True},
        }

    async def open_session(self, config: StreamingAsrSessionConfig) -> StreamingAsrSession:
        token, req_cfg = await self._acquire_token(), self.build_recognition_request_config(config)
        try:
            transport = await self._stream_factory(req_cfg["recognizer"], req_cfg, token)
        except Exception as exc:
            raise classify_vertex_error(exc, provider=self.name.value, had_partial=False) from exc
        return _VertexSttV2Session(config, transport)


class _GeminiLiveAsrSession(_VertexSessionBase):
    """Active StreamingAsrSession backed by Vertex AI Gemini Live Multimodal WebSocket."""

    _provider = StreamingAsrProviderName.GEMINI_LIVE.value

    def __init__(self, config: StreamingAsrSessionConfig, ws: GeminiWsConnection) -> None:
        super().__init__(config, ws.close)
        self._ws, self._total_audio_ms, self._turn_start_ms, self._buffer = ws, 0, 0, ""

    async def send_audio(self, pcm16_bytes: bytes) -> None:
        if self._closed or not pcm16_bytes:
            return
        self._total_audio_ms += max(1, len(pcm16_bytes) // PCM16_BYTES_PER_MS)
        payload = {"realtimeInput": {"mediaChunks": [{"mimeType": f"audio/pcm;rate={self._config.sample_rate}", "data": base64.b64encode(pcm16_bytes).decode("ascii")}]}}
        await self._guard(self._ws.send(json.dumps(payload, separators=(",", ":"))))

    async def finish(self) -> None:
        if not self._closed:
            await self._guard(self._ws.send(json.dumps({"clientContent": {"turnComplete": True}})))

    def _emit_buffer(self, *, is_final: bool) -> TranscriptEvent | None:
        if not (raw_text := self._buffer.strip()):
            return None
        speaker, clean_text = self._norm.split_prefixed_text(raw_text)
        if not clean_text:
            return None
        ev = self._next_event(speaker=speaker, start_ms=self._turn_start_ms, end_ms=self._total_audio_ms, is_final=is_final, text=clean_text, confidence=0.92 if is_final else 0.78)
        if is_final:
            self._buffer, self._turn_start_ms, self._uid = "", ev.end_ms, new_utterance_id()
        return ev

    async def events(self) -> AsyncIterator[TranscriptEvent]:
        try:
            while True:
                try:
                    raw = await self._ws.recv()
                except StopAsyncIteration:
                    break
                if not raw:
                    break
                data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                if isinstance(data.get("error"), Mapping):
                    err, code = data["error"], data["error"].get("code") or data["error"].get("status")
                    exc = RuntimeError(f"{code}: {err.get('message', 'Gemini Live error')}")
                    if isinstance(code, int):
                        setattr(exc, "status_code", code)
                    raise classify_vertex_error(exc, provider=self._provider, had_partial=self._had_partial)
                if not isinstance(sc := data.get("serverContent"), Mapping):
                    continue
                delta = str(sc["inputTranscription"].get("text", "")) if isinstance(sc.get("inputTranscription"), Mapping) else ""
                if isinstance(sc.get("modelTurn"), Mapping):
                    delta += "".join(str(p.get("text", "")) for p in sc["modelTurn"].get("parts", []) if isinstance(p, Mapping))
                if delta:
                    self._buffer += delta
                if bool(sc.get("turnComplete", False)):
                    if (ev := self._emit_buffer(is_final=True)) is not None:
                        yield ev
                elif delta and (ev := self._emit_buffer(is_final=False)) is not None:
                    yield ev
        except Exception as exc:
            raise classify_vertex_error(exc, provider=self._provider, had_partial=self._had_partial) from exc
        if self._buffer.strip() and (tail := self._emit_buffer(is_final=True)) is not None:
            yield tail


class GeminiLiveAsrProvider(_VertexProviderBase):
    """Vertex AI Gemini Live Multimodal WebSocket ASR adapter (A22)."""

    _provider_name = StreamingAsrProviderName.GEMINI_LIVE

    def __init__(
        self, config: VertexAsrConfig | None = None, *,
        ws_connect_factory: WsConnectFactoryFn | None = None, token_minter: TokenMinterFn | None = None,
    ) -> None:
        super().__init__(config, token_minter=token_minter)
        self._ws_connect_factory = ws_connect_factory or _default_ws_connect

    def _ws_endpoint(self) -> str:
        return self._config.gemini_ws_url or f"wss://{self._config.gemini_location}-aiplatform.googleapis.com/ws/google.cloud.aiplatform.v1beta1.LlmBidiService/BidiGenerateContent"

    async def open_session(self, config: StreamingAsrSessionConfig) -> StreamingAsrSession:
        token = await self._acquire_token()
        try:
            ws = await self._ws_connect_factory(self._ws_endpoint(), {"Authorization": f"Bearer {token}"})
            hints = ", ".join(config.language_hints) or "zh-TW, en-US"
            setup_msg = {
                "setup": {
                    "model": f"projects/{self._config.project}/locations/{self._config.gemini_location}/publishers/google/models/{self._config.gemini_model}",
                    "generationConfig": {"responseModalities": ["TEXT"], "temperature": 0.0},
                    "systemInstruction": {"parts": [{"text": f"Transcribe live meeting speech verbatim ({hints}). Prefix each speaker turn with 'Speaker 1:', 'Speaker 2:', etc. Output transcript text only without commentary."}]},
                }
            }
            await ws.send(json.dumps(setup_msg, separators=(",", ":")))
        except Exception as exc:
            raise classify_vertex_error(exc, provider=self.name.value, had_partial=False) from exc
        return _GeminiLiveAsrSession(config, ws)
