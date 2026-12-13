"""Long-audio media validation, BlobStore raw persistence, and bounded ffmpeg extraction (A11)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.storage.blob_store import BlobStore

DEFAULT_MAX_IMPORT_BYTES = 512 * 1024 * 1024  # 512 MiB
DEFAULT_MIN_DURATION_SEC = 30.0
DEFAULT_MAX_DURATION_SEC = 3600.0
DEFAULT_FFMPEG_TIMEOUT_SEC = 300.0

ALLOWED_MIME_TO_EXT: dict[str, str] = {
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
}

ALLOWED_EXTENSIONS: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/x-m4a",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
}


@dataclass(frozen=True, slots=True)
class ExtractedTracks:
    """Paths and metadata produced by LongAudioImporter.extract_tracks."""

    import_id: str
    voice_id: str
    raw_blob_key: str
    master_wav_key: str
    scratch_dir: Path
    master_48k_path: Path
    analysis_16k_path: Path
    duration_sec: float


def resolve_corpus_scratch_root() -> Path:
    """Resolve scratch root strictly under $XDG_CACHE_HOME/scratch/rawtts-corpus (never /tmp)."""
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    root = (base / "scratch" / "rawtts-corpus").resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


class LongAudioImporter:
    """Validates long audio/video uploads and extracts mono 48kHz/16kHz WAV tracks (A11)."""

    def __init__(
        self,
        blob_store: BlobStore,
        *,
        max_import_bytes: int | None = None,
        min_duration_sec: float | None = None,
        max_duration_sec: float | None = None,
        ffmpeg_timeout_sec: float | None = None,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
    ) -> None:
        self._blobs = blob_store
        self._max_import_bytes = (
            max_import_bytes
            if max_import_bytes is not None
            else int(os.environ.get("RAWTTS_MAX_IMPORT_BYTES", str(DEFAULT_MAX_IMPORT_BYTES)))
        )
        self._min_duration_sec = (
            min_duration_sec
            if min_duration_sec is not None
            else float(
                os.environ.get("RAWTTS_IMPORT_MIN_DURATION_SEC", str(DEFAULT_MIN_DURATION_SEC))
            )
        )
        self._max_duration_sec = (
            max_duration_sec
            if max_duration_sec is not None
            else float(
                os.environ.get("RAWTTS_IMPORT_MAX_DURATION_SEC", str(DEFAULT_MAX_DURATION_SEC))
            )
        )
        self._ffmpeg_timeout_sec = (
            ffmpeg_timeout_sec
            if ffmpeg_timeout_sec is not None
            else float(
                os.environ.get("RAWTTS_FFMPEG_TIMEOUT_SEC", str(DEFAULT_FFMPEG_TIMEOUT_SEC))
            )
        )
        self._ffmpeg_bin = ffmpeg_bin
        self._ffprobe_bin = ffprobe_bin

    def validate_upload(
        self,
        *,
        filename: str,
        content_type: str | None,
        size_bytes: int,
    ) -> tuple[str, str]:
        """Validate MIME/extension and byte size; return (canonical_mime, ext)."""
        if size_bytes <= 0:
            raise RawTTSError(
                ErrorCode.IMPORT_FORMAT_UNSUPPORTED,
                "Uploaded media file is empty",
                outcome=OutcomeClass.NOT_RUN,
            )
        if size_bytes > self._max_import_bytes:
            raise RawTTSError(
                ErrorCode.IMPORT_TOO_LARGE,
                f"Upload size {size_bytes} bytes exceeds cap {self._max_import_bytes} bytes",
                outcome=OutcomeClass.NOT_RUN,
                details={"size_bytes": size_bytes, "max_bytes": self._max_import_bytes},
            )

        clean_name = Path(filename or "").name
        ext = Path(clean_name).suffix.lower()
        mime = (content_type or "").split(";", 1)[0].strip().lower()

        if mime and mime != "application/octet-stream":
            if mime not in ALLOWED_MIME_TO_EXT:
                raise RawTTSError(
                    ErrorCode.IMPORT_FORMAT_UNSUPPORTED,
                    f"Unsupported media MIME type: {mime}",
                    outcome=OutcomeClass.NOT_RUN,
                )
            resolved_ext = ext if ext in ALLOWED_EXTENSIONS else ALLOWED_MIME_TO_EXT[mime]
            canonical_mime = "audio/wav" if mime == "audio/wave" else (
                "audio/flac" if mime == "audio/x-flac" else mime
            )
            return canonical_mime, resolved_ext

        if ext in ALLOWED_EXTENSIONS:
            return ALLOWED_EXTENSIONS[ext], ext

        raise RawTTSError(
            ErrorCode.IMPORT_FORMAT_UNSUPPORTED,
            f"Unsupported media filename/extension: {clean_name or '<unnamed>'}",
            outcome=OutcomeClass.NOT_RUN,
        )

    async def persist_raw_media(
        self,
        *,
        voice_id: str,
        import_id: str,
        raw_bytes: bytes,
        mime_type: str,
        ext: str,
    ) -> str:
        """Persist original uploaded media bytes into BlobStore and return blob key."""
        clean_ext = ext if ext.startswith(".") else f".{ext}"
        raw_key = f"voices/{voice_id}/raw_imports/{import_id}{clean_ext}"
        await self._blobs.put_blob(raw_key, raw_bytes, content_type=mime_type)
        return raw_key

    def allocate_scratch_dir(self, import_id: str) -> Path:
        """Create a 0700 per-import scratch directory under $XDG_CACHE_HOME/scratch/rawtts-corpus."""
        scratch_dir = (resolve_corpus_scratch_root() / import_id).resolve()
        scratch_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(scratch_dir, 0o700)
        except OSError:
            pass
        return scratch_dir

    @staticmethod
    def cleanup_scratch(scratch_dir: Path | None) -> None:
        """Deterministically purge scratch artifacts for an import."""
        if scratch_dir is not None and scratch_dir.exists():
            shutil.rmtree(scratch_dir, ignore_errors=True)

    async def _run_subprocess(self, args: list[str]) -> tuple[bytes, bytes]:
        """Run an external media command with strict timeout and zero shell interpretation."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                f"Required media binary not found: {args[0]}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self._ffmpeg_timeout_sec
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                f"Media subprocess timed out after {self._ffmpeg_timeout_sec:.0f}s: {args[0]}",
                outcome=OutcomeClass.FAILED,
            ) from exc

        if proc.returncode != 0:
            err_tail = stderr.decode("utf-8", errors="replace").strip()[-400:]
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                f"{args[0]} exited with status {proc.returncode}: {err_tail}",
                outcome=OutcomeClass.FAILED,
            )
        return stdout, stderr

    async def probe_duration(self, media_path: Path) -> float:
        """Probe audio stream presence and duration in seconds via ffprobe."""
        stdout, _ = await self._run_subprocess(
            [
                self._ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_type,duration:format=duration",
                "-of",
                "json",
                str(media_path),
            ]
        )
        try:
            parsed = json.loads(stdout.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                f"ffprobe returned unreadable JSON: {exc}",
            ) from exc

        streams = parsed.get("streams") or []
        if not streams:
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                "Uploaded media contains no decodable audio stream",
            )
        raw_dur = streams[0].get("duration") or (parsed.get("format") or {}).get("duration")
        if raw_dur is None:
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                "Could not determine audio duration from media container",
            )
        try:
            duration_sec = float(raw_dur)
        except (TypeError, ValueError) as exc:
            raise RawTTSError(
                ErrorCode.IMPORT_DECODE_FAILED,
                f"Invalid duration reported by ffprobe: {raw_dur}",
            ) from exc

        if duration_sec < self._min_duration_sec:
            raise RawTTSError(
                ErrorCode.IMPORT_TOO_SHORT,
                f"Audio duration {duration_sec:.2f}s is below minimum {self._min_duration_sec:.1f}s",
                details={"duration_sec": duration_sec, "min_duration_sec": self._min_duration_sec},
            )
        if duration_sec > self._max_duration_sec:
            raise RawTTSError(
                ErrorCode.IMPORT_TOO_LONG,
                f"Audio duration {duration_sec:.2f}s exceeds maximum {self._max_duration_sec:.1f}s",
                details={"duration_sec": duration_sec, "max_duration_sec": self._max_duration_sec},
            )
        return round(duration_sec, 3)

    async def extract_tracks(
        self,
        *,
        voice_id: str,
        import_id: str,
        raw_blob_key: str,
        ext: str,
    ) -> ExtractedTracks:
        """Download raw media to scratch, verify duration, and extract 48kHz & 16kHz mono WAVs."""
        scratch_dir = self.allocate_scratch_dir(import_id)
        clean_ext = ext if ext.startswith(".") else f".{ext}"
        raw_local = scratch_dir / f"source{clean_ext}"
        master_48k = scratch_dir / "master_48k.wav"
        analysis_16k = scratch_dir / "analysis_16k.wav"

        raw_bytes, _ = await self._blobs.get_blob(raw_blob_key)
        raw_local.write_bytes(raw_bytes)

        duration_sec = await self.probe_duration(raw_local)

        await self._run_subprocess(
            [
                self._ffmpeg_bin,
                "-y",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(raw_local),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "48000",
                "-c:a",
                "pcm_s16le",
                str(master_48k),
            ]
        )
        await self._run_subprocess(
            [
                self._ffmpeg_bin,
                "-y",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(master_48k),
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(analysis_16k),
            ]
        )

        master_wav_key = f"voices/{voice_id}/raw_imports/{import_id}_master_48k.wav"
        await self._blobs.put_blob(
            master_wav_key,
            master_48k.read_bytes(),
            content_type="audio/wav",
        )
        return ExtractedTracks(
            import_id=import_id,
            voice_id=voice_id,
            raw_blob_key=raw_blob_key,
            master_wav_key=master_wav_key,
            scratch_dir=scratch_dir,
            master_48k_path=master_48k,
            analysis_16k_path=analysis_16k,
            duration_sec=duration_sec,
        )
