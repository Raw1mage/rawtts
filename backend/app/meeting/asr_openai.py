"""OpenAI Realtime Transcription WebSocket ASR adapter with server VAD (A23 leaf)."""

from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.meeting.asr_protocol import (
    PCM16_BYTES_PER_MS,
    StreamingAsrProviderName,
    StreamingAsrSession,
    StreamingAsrSessionConfig,
    TranscriptEvent,
    new_utterance_id,
)

DEFAULT_OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
DEFAULT_OPENAI_ASR_MODEL = "gpt-4o-transcribe"
_SPEAKER_NUM_RE = re.compile(r"(?:speaker|spk|s)[_\-\s]*(\d+)", re.IGNORECASE)


def _float_env(source: Mapping[str, str], key: str, default: float) -> float:
    raw = source.get(key, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _int_env(source: Mapping[str, str], key: str, default: int) -> int:
    raw = source.get(key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _primary_iso_language(hints: tuple[str, ...]) -> str | None:
    if not hints:
        return None
    primary = hints[0].strip()
    if not primary:
        return None
    return primary.split("-", 1)[0].lower()


def _normalize_speaker(
    raw: Any, *, diarization_enabled: bool, slot_map: dict[str, str]
) -> str:
    if not diarization_enabled or raw is None:
        return "Speaker 1"
    if isinstance(raw, int):
        if raw > 0:
            return f"Speaker {raw}"
        key = f"int:{raw}"
    else:
        text = str(raw).strip()
        if not text:
            return "Speaker 1"
        if text.isdigit():
            num = int(text)
            if num > 0:
                return f"Speaker {num}"
            key = f"int:{num}"
        else:
            match = _SPEAKER_NUM_RE.fullmatch(text)
            if match:
                num = int(match.group(1))
                if num > 0:
                    return f"Speaker {num}"
            key = text.lower()
    existing = slot_map.get(key)
    if existing is not None:
        return existing
    label = f"Speaker {len(slot_map) + 1}"
    slot_map[key] = label
    return label


def classify_openai_error(
    exc: Exception, *, had_partial: bool = False, error_code_hint: str = ""
) -> RawTTSError:
    """Map OpenAI Realtime transport/API failures to strict non-fallback RawTTSError."""
    if isinstance(exc, RawTTSError):
        return exc
    provider = StreamingAsrProviderName.OPENAI_REALTIME.value
    status_code = (
        getattr(exc, "status_code", None)
        or getattr(getattr(exc, "response", None), "status_code", None)
    )
    hint = f"{error_code_hint} {exc}".lower()
    if (
        status_code in (401, 403)
        or "401" in hint
        or "403" in hint
        or "invalid_api_key" in hint
        or "authentication" in hint
        or "unauthorized" in hint
        or "permission_denied" in hint
    ):
        return RawTTSError(
            ErrorCode.MEETING_ASR_AUTH_FAILED,
            "Streaming ASR provider 'openai-realtime' rejected API key or authorization; silent fallback is disabled.",
            outcome=OutcomeClass.FAILED,
            details={"provider": provider, "fallback_used": False},
        )
    if (
        status_code == 429
        or "429" in hint
        or "rate_limit" in hint
        or "insufficient_quota" in hint
        or "quota" in hint
    ):
        return RawTTSError(
            ErrorCode.MEETING_ASR_QUOTA_EXCEEDED,
            "Streaming ASR provider 'openai-realtime' rate limit or quota exceeded; silent fallback is disabled.",
            outcome=OutcomeClass.FAILED,
            details={"provider": provider, "fallback_used": False},
        )
    return RawTTSError(
        ErrorCode.MEETING_ASR_STREAM_ERROR,
        f"Streaming ASR provider 'openai-realtime' upstream stream failed ({type(exc).__name__}); silent fallback is disabled.",
        outcome=OutcomeClass.INDETERMINATE if had_partial else OutcomeClass.FAILED,
        details={"provider": provider, "fallback_used": False, "had_partial": had_partial},
    )


@dataclass(frozen=True, slots=True)
class OpenAIRealtimeAsrConfig:
    """Environment-derived configuration for OpenAI Realtime Transcription WS."""

    api_key: str = ""
    realtime_url: str = DEFAULT_OPENAI_REALTIME_URL
    model: str = DEFAULT_OPENAI_ASR_MODEL
    vad_threshold: float = 0.5
    vad_prefix_padding_ms: int = 300
    vad_silence_duration_ms: int = 500

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OpenAIRealtimeAsrConfig:
        source = env if env is not None else os.environ
        return cls(
            api_key=source.get("RAWTTS_OPENAI_API_KEY", "").strip(),
            realtime_url=source.get("RAWTTS_OPENAI_REALTIME_URL", "").strip()
            or DEFAULT_OPENAI_REALTIME_URL,
            model=source.get("RAWTTS_OPENAI_ASR_MODEL", "").strip() or DEFAULT_OPENAI_ASR_MODEL,
            vad_threshold=_float_env(source, "RAWTTS_OPENAI_VAD_THRESHOLD", 0.5),
            vad_prefix_padding_ms=_int_env(source, "RAWTTS_OPENAI_VAD_PREFIX_PADDING_MS", 300),
            vad_silence_duration_ms=_int_env(source, "RAWTTS_OPENAI_VAD_SILENCE_MS", 500),
        )


class OpenAIWsConnection(Protocol):
    """Minimal async WebSocket interface for OpenAI Realtime transcription."""

    async def send(self, data: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


OpenAIWsConnectFactoryFn = Callable[[str, dict[str, str]], Awaitable[OpenAIWsConnection]]


async def _default_openai_ws_connect(
    url: str, headers: dict[str, str]
) -> OpenAIWsConnection:
    try:
        import websockets  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RawTTSError(
            ErrorCode.MEETING_ASR_UNCONFIGURED,
            "Streaming ASR provider 'openai-realtime' requires websockets installed in the runtime.",
            outcome=OutcomeClass.FAILED,
            details={"provider": StreamingAsrProviderName.OPENAI_REALTIME.value, "fallback_used": False},
        ) from exc
    return await websockets.connect(url, additional_headers=headers)  # type: ignore[return-value]


class _OpenAIRealtimeAsrSession:
    """Active StreamingAsrSession communicating with OpenAI Realtime Transcription WS."""

    def __init__(self, config: StreamingAsrSessionConfig, ws: OpenAIWsConnection) -> None:
        self._config = config
        self._ws = ws
        self._slot_map: dict[str, str] = {}
        self._item_buffers: dict[str, str] = {}
        self._item_utterance_ids: dict[str, str] = {}
        self._event_seq = 0
        self._total_audio_ms = 0
        self._speech_start_ms = 0
        self._speech_end_ms = 0
        self._had_partial = False
        self._closed = False

    async def send_audio(self, pcm16_bytes: bytes) -> None:
        if self._closed or not pcm16_bytes:
            return
        self._total_audio_ms += max(1, len(pcm16_bytes) // PCM16_BYTES_PER_MS)
        frame = {
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(pcm16_bytes).decode("ascii"),
        }
        try:
            await self._ws.send(json.dumps(frame, separators=(",", ":")))
        except Exception as exc:
            raise classify_openai_error(exc, had_partial=self._had_partial) from exc

    async def finish(self) -> None:
        if self._closed:
            return
        try:
            await self._ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
        except Exception as exc:
            raise classify_openai_error(exc, had_partial=self._had_partial) from exc

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._ws.close()
        except Exception:
            pass

    def _utterance_id_for(self, item_id: str) -> str:
        uid = self._item_utterance_ids.get(item_id)
        if uid is None:
            uid = new_utterance_id()
            self._item_utterance_ids[item_id] = uid
        return uid

    def _handle_payload(self, data: Mapping[str, Any]) -> TranscriptEvent | None:
        ev_type = str(data.get("type", "")).strip()
        if ev_type == "input_audio_buffer.speech_started":
            self._speech_start_ms = max(0, int(data.get("audio_start_ms", self._total_audio_ms)))
            return None
        if ev_type == "input_audio_buffer.speech_stopped":
            self._speech_end_ms = max(
                self._speech_start_ms, int(data.get("audio_end_ms", self._total_audio_ms))
            )
            return None
        if ev_type in ("error", "conversation.item.input_audio_transcription.failed"):
            err = data.get("error") if isinstance(data.get("error"), Mapping) else data
            code = str(err.get("code") or err.get("type") or "")
            msg = str(err.get("message") or "OpenAI Realtime transcription failed")
            raise classify_openai_error(
                RuntimeError(msg), had_partial=self._had_partial, error_code_hint=code
            )
        if ev_type == "conversation.item.input_audio_transcription.delta":
            item_id = str(data.get("item_id") or "default")
            delta = str(data.get("delta") or "")
            if not delta:
                return None
            accum = self._item_buffers.get(item_id, "") + delta
            self._item_buffers[item_id] = accum
            text = accum.strip()
            if not text:
                return None
            self._event_seq += 1
            self._had_partial = True
            end_ms = max(self._speech_start_ms, self._total_audio_ms)
            speaker = _normalize_speaker(
                data.get("speaker") or data.get("speaker_label"),
                diarization_enabled=self._config.diarization_enabled,
                slot_map=self._slot_map,
            )
            return TranscriptEvent(
                event_seq=self._event_seq,
                meeting_id=self._config.meeting_id,
                utterance_id=self._utterance_id_for(item_id),
                speaker_label=speaker,
                start_ms=self._speech_start_ms,
                end_ms=end_ms,
                is_final=False,
                text=text,
                confidence=0.82,
            )
        if ev_type == "conversation.item.input_audio_transcription.completed":
            item_id = str(data.get("item_id") or "default")
            transcript = str(data.get("transcript") or self._item_buffers.get(item_id, "")).strip()
            uid = self._utterance_id_for(item_id)
            self._item_buffers.pop(item_id, None)
            self._item_utterance_ids.pop(item_id, None)
            if not transcript:
                return None
            self._event_seq += 1
            self._had_partial = True
            end_ms = max(self._speech_start_ms, self._speech_end_ms, self._total_audio_ms)
            speaker = _normalize_speaker(
                data.get("speaker") or data.get("speaker_label"),
                diarization_enabled=self._config.diarization_enabled,
                slot_map=self._slot_map,
            )
            event = TranscriptEvent(
                event_seq=self._event_seq,
                meeting_id=self._config.meeting_id,
                utterance_id=uid,
                speaker_label=speaker,
                start_ms=self._speech_start_ms,
                end_ms=end_ms,
                is_final=True,
                text=transcript,
                confidence=0.94,
            )
            self._speech_start_ms = end_ms
            return event
        return None

    async def events(self) -> AsyncIterator[TranscriptEvent]:
        try:
            while True:
                try:
                    raw = await self._ws.recv()
                except StopAsyncIteration:
                    break
                if raw is None or raw == "" or raw == b"":
                    break
                data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                if not isinstance(data, Mapping):
                    continue
                ev = self._handle_payload(data)
                if ev is not None:
                    yield ev
        except Exception as exc:
            raise classify_openai_error(exc, had_partial=self._had_partial) from exc


class OpenAIRealtimeAsrProvider:
    """OpenAI Realtime Transcription WebSocket provider with server VAD (A23)."""

    def __init__(
        self,
        config: OpenAIRealtimeAsrConfig | None = None,
        *,
        ws_connect_factory: OpenAIWsConnectFactoryFn | None = None,
    ) -> None:
        self._config = config or OpenAIRealtimeAsrConfig.from_env()
        self._ws_connect_factory = ws_connect_factory or _default_openai_ws_connect

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OpenAIRealtimeAsrProvider:
        return cls(OpenAIRealtimeAsrConfig.from_env(env))

    @property
    def name(self) -> StreamingAsrProviderName:
        return StreamingAsrProviderName.OPENAI_REALTIME

    def is_configured(self) -> bool:
        return bool(self._config.api_key)

    def unconfigured_reason(self) -> str | None:
        if self._config.api_key:
            return None
        return (
            "Streaming ASR provider 'openai-realtime' requires RAWTTS_OPENAI_API_KEY; "
            "silent fallback to mock is disabled."
        )

    def build_session_update_payload(
        self, session_cfg: StreamingAsrSessionConfig
    ) -> dict[str, Any]:
        transcription_cfg: dict[str, Any] = {"model": self._config.model}
        lang = _primary_iso_language(session_cfg.language_hints)
        if lang:
            transcription_cfg["language"] = lang
        return {
            "type": "transcription_session.update",
            "session": {
                "input_audio_format": "pcm16",
                "input_audio_transcription": transcription_cfg,
                "turn_detection": {
                    "type": "server_vad",
                    "threshold": self._config.vad_threshold,
                    "prefix_padding_ms": self._config.vad_prefix_padding_ms,
                    "silence_duration_ms": self._config.vad_silence_duration_ms,
                },
            },
        }

    async def open_session(self, config: StreamingAsrSessionConfig) -> StreamingAsrSession:
        reason = self.unconfigured_reason()
        if reason is not None:
            raise RawTTSError(
                ErrorCode.MEETING_ASR_UNCONFIGURED,
                reason,
                outcome=OutcomeClass.FAILED,
                details={"provider": self.name.value, "fallback_used": False},
            )
        headers = {
            "Authorization": f"Bearer {self._config.api_key}",
            "OpenAI-Beta": "realtime=v1",
        }
        try:
            ws = await self._ws_connect_factory(self._config.realtime_url, headers)
            await ws.send(
                json.dumps(self.build_session_update_payload(config), separators=(",", ":"))
            )
        except Exception as exc:
            raise classify_openai_error(exc, had_partial=False) from exc
        return _OpenAIRealtimeAsrSession(config, ws)
