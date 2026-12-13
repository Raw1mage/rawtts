"""Deterministic ffmpeg stem remixing, gain balance, and -14 LUFS 48kHz WAV mastering (A23 leaf)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.singing.pitch_align import probe_wav_info

DEFAULT_MIX_TIMEOUT_SEC = 180.0
TARGET_SAMPLE_RATE = 48000
TARGET_CHANNELS = 2
_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


@dataclass(frozen=True, slots=True)
class RemixSpec:
    """Bounded vocal/instrumental gain and EBU R128 mastering parameters."""

    vocal_gain_db: float = 0.0
    instrumental_gain_db: float = 0.0
    target_lufs: float = -14.0
    true_peak_db: float = -1.0
    lra: float = 11.0


@dataclass(frozen=True, slots=True)
class MasteredSongBundle:
    """Verified 48kHz PCM mastered mix output from StemRemixMaster."""

    mix_wav: bytes
    sample_rate: int
    channels: int
    duration_sec: float
    lufs_integrated: float | None


def _parse_loudnorm_lufs(stderr_text: str) -> float | None:
    match = _LOUDNORM_JSON_RE.search(stderr_text)
    if not match:
        return None
    try:
        payload = json.loads(match.group(0))
        raw = payload.get("output_i")
        if raw is None or str(raw).strip().lower() in ("-inf", "inf", "nan"):
            return None
        return round(float(raw), 2)
    except (ValueError, TypeError):
        return None


class StemRemixMaster:
    """Mixes converted vocal + instrumental via bounded real ffmpeg filtergraph (-14 LUFS, 48kHz)."""

    def __init__(
        self,
        *,
        ffmpeg_bin: str = "ffmpeg",
        timeout_sec: float | None = None,
    ) -> None:
        self._ffmpeg_bin = ffmpeg_bin
        self._timeout_sec = (
            timeout_sec
            if timeout_sec is not None
            else float(os.environ.get("RAWTTS_SINGING_MIX_TIMEOUT_SEC", str(DEFAULT_MIX_TIMEOUT_SEC)))
        )

    def _require_ffmpeg(self) -> str:
        resolved = shutil.which(self._ffmpeg_bin)
        if not resolved:
            raise RawTTSError(
                ErrorCode.SINGING_MIX_FAILED,
                f"Required mastering binary '{self._ffmpeg_bin}' not found on PATH",
                http_status=500,
                outcome=OutcomeClass.FAILED,
            )
        return resolved

    async def master(
        self,
        *,
        converted_vocals_path: Path,
        instrumental_path: Path,
        output_mix_path: Path,
        spec: RemixSpec | None = None,
    ) -> MasteredSongBundle:
        """Run bounded ffmpeg filtergraph to blend stems and master at -14 LUFS 48kHz PCM WAV."""
        ffmpeg = self._require_ffmpeg()
        cfg = spec or RemixSpec()
        if not (-12.0 <= cfg.vocal_gain_db <= 12.0) or not (-18.0 <= cfg.instrumental_gain_db <= 6.0):
            raise RawTTSError(
                ErrorCode.INVALID_PITCH_SHIFT,
                f"Mix gain out of bounds: vocal={cfg.vocal_gain_db}dB, inst={cfg.instrumental_gain_db}dB",
                outcome=OutcomeClass.NOT_RUN,
            )

        filter_complex = (
            f"[0:a]aresample={TARGET_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"highpass=f=80,volume={cfg.vocal_gain_db:.2f}dB[voc];"
            f"[1:a]aresample={TARGET_SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={cfg.instrumental_gain_db:.2f}dB[inst];"
            f"[voc][inst]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            f"loudnorm=I={cfg.target_lufs:.1f}:TP={cfg.true_peak_db:.1f}:LRA={cfg.lra:.1f}:print_format=json[out]"
        )
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-nostats",
            "-i",
            str(converted_vocals_path),
            "-i",
            str(instrumental_path),
            "-filter_complex",
            filter_complex,
            "-map",
            "[out]",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-ac",
            str(TARGET_CHANNELS),
            "-c:a",
            "pcm_s16le",
            str(output_mix_path),
        ]

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self._timeout_sec
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise RawTTSError(
                ErrorCode.SINGING_MIX_FAILED,
                f"ffmpeg stem mastering timed out after {self._timeout_sec:.0f}s",
                http_status=500,
                outcome=OutcomeClass.FAILED,
            ) from exc

        stderr_text = stderr.decode("utf-8", errors="replace")
        if proc.returncode != 0 or not output_mix_path.exists():
            tail = stderr_text.strip().splitlines()[-4:] if stderr_text.strip() else []
            raise RawTTSError(
                ErrorCode.SINGING_MIX_FAILED,
                f"ffmpeg stem mastering failed (exit={proc.returncode}): {' | '.join(tail)}",
                http_status=500,
                outcome=OutcomeClass.FAILED,
            )

        mix_bytes = output_mix_path.read_bytes()
        try:
            info = probe_wav_info(mix_bytes)
        except RawTTSError as exc:
            raise RawTTSError(
                ErrorCode.SINGING_MIX_FAILED,
                f"Mastered mix.wav failed WAV verification: {exc.message}",
                http_status=500,
                outcome=OutcomeClass.FAILED,
            ) from exc

        return MasteredSongBundle(
            mix_wav=mix_bytes,
            sample_rate=info.sample_rate,
            channels=info.channels,
            duration_sec=info.duration_sec,
            lufs_integrated=_parse_loudnorm_lufs(stderr_text),
        )
