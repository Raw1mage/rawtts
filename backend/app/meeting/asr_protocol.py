"""StreamingAsrProvider protocol, TranscriptEvent schema, and MockStreamingAsrProvider (A21 leaf)."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

PCM16_SAMPLE_RATE = 16000
PCM16_BYTES_PER_MS = 32  # 16000 samples/sec * 2 bytes/sample / 1000 ms


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_utterance_id() -> str:
    """Return a canonical utterance identifier matching ^utt_[a-f0-9]{16}$."""
    return f"utt_{secrets.token_hex(8)}"


class StreamingAsrProviderName(StrEnum):
    """Canonical streaming ASR provider identifiers."""

    MOCK = "mock"
    VERTEX_STT_V2 = "vertex-stt-v2"
    GEMINI_LIVE = "gemini-live"
    OPENAI_REALTIME = "openai-realtime"


@dataclass(frozen=True, slots=True)
class StreamingAsrSessionConfig:
    """Per-meeting configuration passed when opening a StreamingAsrSession."""

    meeting_id: str
    language_hints: tuple[str, ...] = ("zh-TW", "en-US")
    diarization_enabled: bool = True
    max_speakers: int = 6
    sample_rate: int = PCM16_SAMPLE_RATE


class TranscriptEvent(BaseModel):
    """Canonical partial or finalized diarized transcript event (data-schema.json)."""

    event_seq: int = Field(default=1, ge=1)
    meeting_id: str
    utterance_id: str = Field(default_factory=new_utterance_id)
    speaker_label: str = Field(min_length=1, max_length=48)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    is_final: bool
    text: str = Field(min_length=1)
    confidence: float = Field(default=0.95, ge=0.0, le=1.0)
    emitted_at: datetime = Field(default_factory=_utcnow)

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "event_seq": self.event_seq,
            "meeting_id": self.meeting_id,
            "utterance_id": self.utterance_id,
            "speaker_label": self.speaker_label,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "is_final": self.is_final,
            "text": self.text,
            "confidence": self.confidence,
            "emitted_at": self.emitted_at.isoformat(),
        }


@runtime_checkable
class StreamingAsrSession(Protocol):
    """Active bidirectional audio-to-transcript streaming session."""

    async def send_audio(self, pcm16_bytes: bytes) -> None: ...
    async def finish(self) -> None: ...
    async def close(self) -> None: ...
    def events(self) -> AsyncIterator[TranscriptEvent]: ...


@runtime_checkable
class StreamingAsrProvider(Protocol):
    """Pluggable real-time streaming ASR adapter contract."""

    @property
    def name(self) -> StreamingAsrProviderName: ...

    def is_configured(self) -> bool: ...

    def unconfigured_reason(self) -> str | None: ...

    async def open_session(
        self, config: StreamingAsrSessionConfig
    ) -> StreamingAsrSession: ...


_DEFAULT_MOCK_SCRIPT: tuple[tuple[str, str], ...] = (
    (
        "Speaker 1",
        "今天我們確認 RawTTS 會議實錄系統的端到端架構，包含雙來源收音與即時串流辨識。",
    ),
    (
        "Speaker 2",
        "第二個重點是透過 cmsgw ext 通道串接 CMSAI 代理人，即時產出結構化簡報。",
    ),
    (
        "Speaker 1",
        "安全性採用後端 HTML 與 SVG 白名單淨化，前端以零同源沙盒 iframe 隔離渲染。",
    ),
    (
        "Speaker 2",
        "最後提供自動跟隨暫停、全螢幕簡報模式，以及可離線開啟的獨立 HTML 與 PDF 列印匯出。",
    ),
)


@dataclass
class _MockSessionState:
    config: StreamingAsrSessionConfig
    script: tuple[tuple[str, str], ...]
    segment_ms: int
    total_audio_ms: int = 0
    segment_start_ms: int = 0
    segment_index: int = 0
    current_utterance_id: str = field(default_factory=new_utterance_id)
    partial_emitted: bool = False
    event_seq: int = 0
    closed: bool = False


class _MockStreamingAsrSession:
    """Deterministic in-process streaming ASR session emitting partial then final diarized events."""

    def __init__(
        self,
        config: StreamingAsrSessionConfig,
        *,
        script: tuple[tuple[str, str], ...],
        segment_ms: int = 1600,
    ) -> None:
        self._state = _MockSessionState(
            config=config,
            script=script if script else _DEFAULT_MOCK_SCRIPT,
            segment_ms=max(400, segment_ms),
        )
        self._queue: asyncio.Queue[TranscriptEvent | None] = asyncio.Queue()

    def _current_line(self) -> tuple[str, str]:
        speaker, text = self._state.script[self._state.segment_index % len(self._state.script)]
        if not self._state.config.diarization_enabled:
            return ("Speaker 1", text)
        return (speaker, text)

    def _next_seq(self) -> int:
        self._state.event_seq += 1
        return self._state.event_seq

    async def send_audio(self, pcm16_bytes: bytes) -> None:
        if self._state.closed or not pcm16_bytes:
            return
        chunk_ms = max(1, len(pcm16_bytes) // PCM16_BYTES_PER_MS)
        self._state.total_audio_ms += chunk_ms

        while self._state.total_audio_ms - self._state.segment_start_ms >= self._state.segment_ms:
            end_ms = self._state.segment_start_ms + self._state.segment_ms
            speaker, text = self._current_line()
            if not self._state.partial_emitted:
                midpoint = max(1, len(text) // 2)
                await self._queue.put(
                    TranscriptEvent(
                        event_seq=self._next_seq(),
                        meeting_id=self._state.config.meeting_id,
                        utterance_id=self._state.current_utterance_id,
                        speaker_label=speaker,
                        start_ms=self._state.segment_start_ms,
                        end_ms=self._state.segment_start_ms + self._state.segment_ms // 2,
                        is_final=False,
                        text=f"{text[:midpoint]}…",
                        confidence=0.82,
                    )
                )
            await self._queue.put(
                TranscriptEvent(
                    event_seq=self._next_seq(),
                    meeting_id=self._state.config.meeting_id,
                    utterance_id=self._state.current_utterance_id,
                    speaker_label=speaker,
                    start_ms=self._state.segment_start_ms,
                    end_ms=end_ms,
                    is_final=True,
                    text=text,
                    confidence=0.96,
                )
            )
            self._state.segment_start_ms = end_ms
            self._state.segment_index += 1
            self._state.current_utterance_id = new_utterance_id()
            self._state.partial_emitted = False

        elapsed = self._state.total_audio_ms - self._state.segment_start_ms
        if not self._state.partial_emitted and elapsed >= self._state.segment_ms // 2:
            speaker, text = self._current_line()
            midpoint = max(1, len(text) // 2)
            self._state.partial_emitted = True
            await self._queue.put(
                TranscriptEvent(
                    event_seq=self._next_seq(),
                    meeting_id=self._state.config.meeting_id,
                    utterance_id=self._state.current_utterance_id,
                    speaker_label=speaker,
                    start_ms=self._state.segment_start_ms,
                    end_ms=self._state.total_audio_ms,
                    is_final=False,
                    text=f"{text[:midpoint]}…",
                    confidence=0.84,
                )
            )

    async def finish(self) -> None:
        if self._state.closed:
            return
        elapsed = self._state.total_audio_ms - self._state.segment_start_ms
        if elapsed >= 200:
            speaker, text = self._current_line()
            await self._queue.put(
                TranscriptEvent(
                    event_seq=self._next_seq(),
                    meeting_id=self._state.config.meeting_id,
                    utterance_id=self._state.current_utterance_id,
                    speaker_label=speaker,
                    start_ms=self._state.segment_start_ms,
                    end_ms=self._state.total_audio_ms,
                    is_final=True,
                    text=text,
                    confidence=0.94,
                )
            )
        await self.close()

    async def close(self) -> None:
        if self._state.closed:
            return
        self._state.closed = True
        await self._queue.put(None)

    async def events(self) -> AsyncIterator[TranscriptEvent]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item


class MockStreamingAsrProvider:
    """Deterministic offline StreamingAsrProvider for Milestone 1 thin slice and CI tests."""

    def __init__(
        self,
        *,
        script: Sequence[tuple[str, str]] | None = None,
        segment_ms: int = 1600,
    ) -> None:
        self._script = tuple(script) if script is not None else _DEFAULT_MOCK_SCRIPT
        self._segment_ms = segment_ms

    @property
    def name(self) -> StreamingAsrProviderName:
        return StreamingAsrProviderName.MOCK

    def is_configured(self) -> bool:
        return True

    def unconfigured_reason(self) -> str | None:
        return None

    async def open_session(
        self, config: StreamingAsrSessionConfig
    ) -> StreamingAsrSession:
        return _MockStreamingAsrSession(
            config,
            script=self._script,
            segment_ms=self._segment_ms,
        )
