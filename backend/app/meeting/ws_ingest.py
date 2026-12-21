"""FastAPI WebSocket PCM16 ingest, frame validation, and XDG scratch WAV archiver (A13 leaf)."""

from __future__ import annotations

import json
import os
import secrets
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.storage.blob_store import BlobStore

PCM16_SAMPLE_RATE = 16000
PCM16_CHANNELS = 1
PCM16_BITS_PER_SAMPLE = 16
PCM16_BYTES_PER_SEC = PCM16_SAMPLE_RATE * PCM16_CHANNELS * (PCM16_BITS_PER_SAMPLE // 8)
AUDIO_HEADER_STRUCT = struct.Struct("<IQ")  # uint32 seq + uint64 client_ts_ms (12 bytes)
MIN_PCM_FRAME_BYTES = 320  # 10 ms at 16kHz mono PCM16
MAX_PCM_FRAME_BYTES = 64000  # 2000 ms at 16kHz mono PCM16
MAX_SEQ_JUMP = 10000
DEFAULT_MAX_MEETING_DURATION_SEC = 7200  # 120 minutes


@dataclass(frozen=True, slots=True)
class AudioFrameHeader:
    """Decoded 12-byte binary WebSocket audio frame header."""

    seq: int
    client_ts_ms: int
    pcm16_bytes_len: int


@dataclass(frozen=True, slots=True)
class ArchivedMeetingAudio:
    """Result of finalizing a meeting WebSocket audio capture session."""

    outcome: str  # "archived_ok" | "capture_empty" | "capture_not_run" | "capture_failed"
    blob_key: str | None = None
    sha256: str | None = None
    size_bytes: int = 0
    duration_ms: int = 0
    frames_received: int = 0
    pcm_bytes_received: int = 0
    scratch_path: Path | None = None
    clean_stop: bool = False


def resolve_meeting_scratch_dir(override: Path | None = None) -> Path:
    """Resolve 0700 XDG scratch directory for meeting PCM spools (never /tmp)."""
    if override is not None:
        base = override
    else:
        xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
        cache_root = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
        base = cache_root / "scratch" / "rawtts-meeting"
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base


def build_riff_wav_header(
    pcm_byte_len: int,
    *,
    sample_rate: int = PCM16_SAMPLE_RATE,
    channels: int = PCM16_CHANNELS,
    bits_per_sample: int = PCM16_BITS_PER_SAMPLE,
) -> bytes:
    """Construct a canonical 44-byte RIFF/WAVE PCM header."""
    byte_rate = sample_rate * channels * (bits_per_sample // 8)
    block_align = channels * (bits_per_sample // 8)
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + pcm_byte_len,
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        pcm_byte_len,
    )


def parse_audio_frame(data: bytes) -> tuple[AudioFrameHeader, bytes]:
    """Validate and unpack a binary WebSocket PCM16 audio frame."""
    if len(data) < AUDIO_HEADER_STRUCT.size:
        raise RawTTSError(
            ErrorCode.MEETING_AUDIO_FRAME_INVALID,
            f"Binary audio frame too short ({len(data)} bytes; need >= 12-byte header).",
            outcome=OutcomeClass.FAILED,
        )
    seq, client_ts_ms = AUDIO_HEADER_STRUCT.unpack_from(data, 0)
    pcm_bytes = data[AUDIO_HEADER_STRUCT.size :]
    pcm_len = len(pcm_bytes)
    if pcm_len < MIN_PCM_FRAME_BYTES or pcm_len > MAX_PCM_FRAME_BYTES or (pcm_len % 2 != 0):
        raise RawTTSError(
            ErrorCode.MEETING_AUDIO_FRAME_INVALID,
            f"Invalid PCM16 frame payload length: {pcm_len} bytes (expected even 320..64000).",
            outcome=OutcomeClass.FAILED,
        )
    return AudioFrameHeader(seq=seq, client_ts_ms=client_ts_ms, pcm16_bytes_len=pcm_len), pcm_bytes


class MeetingWsIngestHandler:
    """Handles WS PCM16 streaming, frame validation, XDG scratch spooling, and BlobStore archival."""

    def __init__(
        self,
        blob_store: BlobStore,
        *,
        scratch_dir: Path | None = None,
        max_duration_sec: int = DEFAULT_MAX_MEETING_DURATION_SEC,
    ) -> None:
        self._blob_store = blob_store
        self._scratch_dir = scratch_dir
        self._max_pcm_bytes = max(PCM16_BYTES_PER_SEC, max_duration_sec * PCM16_BYTES_PER_SEC)

    async def handle_stream(
        self,
        websocket: WebSocket,
        *,
        tenant_id: str,
        meeting_id: str,
        on_hello: Callable[[dict[str, Any]], Awaitable[None]],
        on_pcm_chunk: Callable[[AudioFrameHeader, bytes], Awaitable[None]],
        on_pause: Callable[[], Awaitable[None]] | None = None,
        on_resume: Callable[[], Awaitable[None]] | None = None,
    ) -> ArchivedMeetingAudio:
        """Run the WebSocket receive loop, spool PCM16 to XDG scratch, and archive WAV on close."""
        scratch_root = resolve_meeting_scratch_dir(self._scratch_dir)
        spool_path = scratch_root / f"{meeting_id}_{secrets.token_hex(4)}.pcm"
        hello_received = False
        paused = False
        clean_stop = False
        last_seq: int | None = None
        frames_received = 0
        total_pcm_bytes = 0
        spool_file = None

        try:
            while True:
                try:
                    message = await websocket.receive()
                except WebSocketDisconnect:
                    break

                msg_type = message.get("type")
                if msg_type == "websocket.disconnect":
                    break

                text_data = message.get("text")
                bytes_data = message.get("bytes")

                if text_data is not None:
                    control = self._parse_control_json(text_data)
                    ctrl_type = str(control.get("type", "")).strip().lower()
                    if ctrl_type == "hello":
                        self._validate_hello(control)
                        if not hello_received:
                            hello_received = True
                            spool_file = open(spool_path, "wb")
                            await on_hello(control)
                            await websocket.send_json(
                                {"type": "ack", "status": "recording", "meeting_id": meeting_id}
                            )
                    elif ctrl_type == "pause":
                        paused = True
                        if on_pause is not None:
                            await on_pause()
                        await websocket.send_json({"type": "ack", "status": "paused"})
                    elif ctrl_type == "resume":
                        paused = False
                        if on_resume is not None:
                            await on_resume()
                        await websocket.send_json({"type": "ack", "status": "recording"})
                    elif ctrl_type == "ping":
                        await websocket.send_json({"type": "pong"})
                    elif ctrl_type == "stop":
                        clean_stop = True
                        break
                    else:
                        raise RawTTSError(
                            ErrorCode.MEETING_AUDIO_FRAME_INVALID,
                            f"Unsupported WebSocket control frame type: {ctrl_type!r}",
                            outcome=OutcomeClass.FAILED,
                        )
                elif bytes_data is not None:
                    if not hello_received:
                        hello_received = True
                        spool_file = open(spool_path, "wb")
                        await on_hello(
                            {
                                "type": "hello",
                                "sample_rate": PCM16_SAMPLE_RATE,
                                "channels": PCM16_CHANNELS,
                                "format": "pcm_s16le",
                            }
                        )
                    header, pcm_bytes = parse_audio_frame(bytes_data)
                    if last_seq is not None:
                        if header.seq < last_seq or (header.seq - last_seq) > MAX_SEQ_JUMP:
                            raise RawTTSError(
                                ErrorCode.MEETING_AUDIO_FRAME_INVALID,
                                f"Out-of-order or invalid frame seq={header.seq} after seq={last_seq}.",
                                outcome=OutcomeClass.FAILED,
                            )
                    last_seq = header.seq
                    if paused:
                        continue
                    if total_pcm_bytes + len(pcm_bytes) > self._max_pcm_bytes:
                        raise RawTTSError(
                            ErrorCode.MEETING_AUDIO_FRAME_INVALID,
                            "Maximum meeting recording duration ceiling exceeded.",
                            outcome=OutcomeClass.FAILED,
                        )
                    if spool_file is not None:
                        spool_file.write(pcm_bytes)
                    total_pcm_bytes += len(pcm_bytes)
                    frames_received += 1
                    await on_pcm_chunk(header, pcm_bytes)

            if spool_file is not None:
                spool_file.flush()
                spool_file.close()
                spool_file = None

            return await self._finalize_session(
                tenant_id=tenant_id,
                meeting_id=meeting_id,
                spool_path=spool_path,
                hello_received=hello_received,
                total_pcm_bytes=total_pcm_bytes,
                frames_received=frames_received,
                clean_stop=clean_stop,
            )
        finally:
            if spool_file is not None:
                try:
                    spool_file.close()
                except OSError:
                    pass
            try:
                if spool_path.exists():
                    spool_path.unlink()
            except OSError:
                pass

    async def _finalize_session(
        self,
        *,
        tenant_id: str,
        meeting_id: str,
        spool_path: Path,
        hello_received: bool,
        total_pcm_bytes: int,
        frames_received: int,
        clean_stop: bool,
    ) -> ArchivedMeetingAudio:
        if not hello_received and total_pcm_bytes == 0:
            return ArchivedMeetingAudio(
                outcome="capture_not_run",
                scratch_path=spool_path,
                clean_stop=clean_stop,
            )
        if total_pcm_bytes == 0 or not spool_path.exists():
            return ArchivedMeetingAudio(
                outcome="capture_empty",
                frames_received=frames_received,
                pcm_bytes_received=0,
                scratch_path=spool_path,
                clean_stop=clean_stop,
            )
        raw_pcm = spool_path.read_bytes()
        wav_bytes = build_riff_wav_header(len(raw_pcm)) + raw_pcm
        blob_key = f"meetings/{tenant_id}/{meeting_id}/recording.wav"
        meta = await self._blob_store.put_blob(
            blob_key,
            wav_bytes,
            content_type="audio/wav",
        )
        duration_ms = int(len(raw_pcm) * 1000 // PCM16_BYTES_PER_SEC)
        return ArchivedMeetingAudio(
            outcome="archived_ok",
            blob_key=meta.key,
            sha256=meta.sha256,
            size_bytes=meta.size_bytes,
            duration_ms=duration_ms,
            frames_received=frames_received,
            pcm_bytes_received=len(raw_pcm),
            scratch_path=spool_path,
            clean_stop=clean_stop,
        )

    def _parse_control_json(self, raw_text: str) -> dict[str, Any]:
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise RawTTSError(
                ErrorCode.MEETING_AUDIO_FRAME_INVALID,
                f"Malformed WebSocket JSON control frame: {exc}",
                outcome=OutcomeClass.FAILED,
            ) from exc
        if not isinstance(parsed, dict):
            raise RawTTSError(
                ErrorCode.MEETING_AUDIO_FRAME_INVALID,
                "WebSocket control frame must be a JSON object.",
                outcome=OutcomeClass.FAILED,
            )
        return parsed

    def _validate_hello(self, control: dict[str, Any]) -> None:
        sample_rate = int(control.get("sample_rate", PCM16_SAMPLE_RATE))
        channels = int(control.get("channels", PCM16_CHANNELS))
        audio_format = str(control.get("format", "pcm_s16le")).strip().lower()
        if sample_rate != PCM16_SAMPLE_RATE or channels != PCM16_CHANNELS or audio_format != "pcm_s16le":
            raise RawTTSError(
                ErrorCode.MEETING_AUDIO_FRAME_INVALID,
                f"Unsupported audio format in hello frame: sample_rate={sample_rate}, "
                f"channels={channels}, format={audio_format!r} (required 16000Hz, 1ch, pcm_s16le).",
                outcome=OutcomeClass.FAILED,
            )
