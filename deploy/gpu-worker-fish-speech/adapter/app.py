"""FastAPI adapter bridging RawTTS HttpWorkerProvider to Fish Speech /v1/tts."""

from __future__ import annotations

import base64
import binascii
import io
import os
import wave
from typing import Literal

import httpx
import numpy as np
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

try:
    import msgpack
except ImportError:  # pragma: no cover - installed in adapter Docker image
    msgpack = None  # type: ignore[assignment]

try:
    from opencc import OpenCC  # type: ignore[import-not-found]

    _OPENCC_TW2S: OpenCC | None = OpenCC("tw2s")
except ImportError:  # pragma: no cover - installed in adapter Docker image
    _OPENCC_TW2S = None

DEFAULT_SAMPLE_RATE = 44100
DEFAULT_MAX_REF_DURATION_SEC = 15.0

# Deterministic fallback table when opencc is unavailable in lightweight test venvs.
_TRAD_TO_SIMP_PAIRS: tuple[tuple[str, str], ...] = (
    ("歡", "欢"), ("灣", "湾"), ("語", "语"), ("們", "们"), ("專", "专"),
    ("簡", "简"), ("報", "报"), ("與", "与"), ("讀", "读"), ("氣", "气"),
    ("適", "适"), ("靜", "静"), ("錄", "录"), ("製", "制"), ("準", "准"),
    ("範", "范"), ("測", "测"), ("質", "质"), ("參", "参"), ("遞", "递"),
    ("體", "体"), ("對", "对"), ("開", "开"), ("關", "关"), ("發", "发"),
    ("聲", "声"), ("聽", "听"), ("點", "点"), ("號", "号"), ("時", "时"),
    ("幾", "几"), ("鐘", "钟"), ("萬", "万"), ("億", "亿"), ("這", "这"),
    ("為", "为"), ("說", "说"), ("會", "会"), ("學", "学"), ("國", "国"),
    ("來", "来"), ("過", "过"), ("進", "进"), ("還", "还"), ("後", "后"),
    ("裡", "里"), ("內", "内"), ("個", "个"), ("樣", "样"), ("見", "见"), ("現", "现"),
    ("問", "问"), ("題", "题"), ("動", "动"), ("機", "机"), ("系", "系"),
    ("統", "统"), ("經", "经"), ("網", "网"), ("連", "连"), ("線", "线"),
    ("數", "数"), ("據", "据"), ("庫", "库"), ("資", "资"), ("圖", "图"),
    ("檔", "档"), ("頁", "页"), ("請", "请"), ("寫", "写"), ("編", "编"),
    ("輯", "辑"), ("刪", "删"), ("檢", "检"), ("設", "设"), ("儲", "储"),
    ("傳", "传"), ("臺", "台"), ("書", "书"), ("畫", "画"), ("電", "电"),
    ("腦", "脑"), ("應", "应"), ("無", "无"), ("業", "业"), ("實", "实"),
    ("際", "际"), ("總", "总"), ("結", "结"), ("構", "构"), ("調", "调"),
    ("試", "试"), ("確", "确"), ("認", "认"), ("證", "证"), ("選", "选"),
    ("擇", "择"), ("條", "条"), ("件", "件"), ("優", "优"), ("化", "化"),
)
_TRAD_TO_SIMP_MAP = str.maketrans(dict(_TRAD_TO_SIMP_PAIRS))


class SegmentIn(BaseModel):
    """Single synthesis segment from RawTTS Control Plane."""

    kind: Literal["speech", "text", "pause"]
    text: str = ""
    pause_ms: int = Field(default=0, ge=0)


class SynthesizeRequest(BaseModel):
    """Payload sent by RawTTS HttpWorkerProvider.synthesize."""

    segments: list[SegmentIn]
    speed: float = 1.0
    ref_transcript: str | None = None
    ref_audio_b64: str | None = None
    engine: str | None = Field(default=None, max_length=64)
    temperature: float | None = Field(default=None, ge=0.05, le=1.5)
    top_p: float | None = Field(default=None, ge=0.1, le=1.0)
    repetition_penalty: float | None = Field(default=None, ge=1.0, le=2.0)
    chunk_length: int | None = Field(default=None, ge=50, le=500)
    seed: int | None = Field(default=None, ge=0, le=2147483647)


def _to_simplified_zh(text: str) -> str:
    """Convert Traditional Chinese to Simplified Chinese before Fish Speech /v1/tts."""
    if not text:
        return text
    if _OPENCC_TW2S is not None:
        return str(_OPENCC_TW2S.convert(text))
    return text.translate(_TRAD_TO_SIMP_MAP)


def _trim_ref_audio_wav(ref_bytes: bytes, max_duration_sec: float) -> tuple[bytes, bool]:
    """Trim PCM WAV reference audio to <= max_duration_sec; return (wav_bytes, was_trimmed)."""
    if max_duration_sec <= 0:
        return ref_bytes, False
    try:
        with wave.open(io.BytesIO(ref_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sample_rate = wf.getframerate()
            comptype = wf.getcomptype()
            nframes = wf.getnframes()
            if comptype != "NONE" or sample_rate <= 0 or nframes <= 0:
                return ref_bytes, False
            if (nframes / float(sample_rate)) <= max_duration_sec:
                return ref_bytes, False
            max_frames = max(1, int(round(max_duration_sec * sample_rate)))
            trimmed_frames = wf.readframes(max_frames)
    except (wave.Error, EOFError):
        return ref_bytes, False

    buf = io.BytesIO()
    with wave.open(buf, "wb") as out_wf:
        out_wf.setnchannels(channels)
        out_wf.setsampwidth(sampwidth)
        out_wf.setframerate(sample_rate)
        out_wf.writeframes(trimmed_frames)
    return buf.getvalue(), True


def _decode_ref_audio(ref_audio_b64: str | None) -> bytes | None:
    if ref_audio_b64 is None or ref_audio_b64 == "":
        return None
    try:
        raw = base64.b64decode(ref_audio_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid ref_audio_b64: {exc}") from exc
    if not raw:
        raise HTTPException(status_code=422, detail="ref_audio_b64 decoded to empty bytes")
    return raw


def _decode_wav_mono(wav_bytes: bytes) -> tuple[int, np.ndarray]:
    """Decode RIFF/WAVE bytes into (sample_rate, mono float32 array in [-1, 1])."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sample_rate = wf.getframerate()
            n_frames = wf.getnframes()
            frames = wf.readframes(n_frames)
    except (wave.Error, EOFError) as exc:
        raise HTTPException(status_code=502, detail=f"Invalid WAV from Fish Speech: {exc}") from exc

    if sample_rate <= 0 or channels <= 0 or n_frames <= 0:
        raise HTTPException(status_code=502, detail="Fish Speech returned empty WAV audio")

    if sampwidth == 2:
        arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 4:
        arr = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        arr = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise HTTPException(
            status_code=502,
            detail=f"Unsupported WAV sample width from Fish Speech: {sampwidth} bytes",
        )

    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    return sample_rate, arr


def _resample_linear(samples: np.ndarray, target_len: int) -> np.ndarray:
    if len(samples) == 0 or target_len <= 0 or len(samples) == target_len:
        return samples
    old_idx = np.linspace(0.0, len(samples) - 1, num=len(samples), dtype=np.float64)
    new_idx = np.linspace(0.0, len(samples) - 1, num=target_len, dtype=np.float64)
    return np.interp(new_idx, old_idx, samples).astype(np.float32)


def _encode_wav_pcm16(samples: np.ndarray, sample_rate: int) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _build_tts_request(
    *,
    text: str,
    wire_format: str,
    ref_audio_bytes: bytes | None,
    ref_audio_b64: str | None,
    ref_transcript: str | None,
    temperature: float | None = None,
    top_p: float | None = None,
    repetition_penalty: float | None = None,
    chunk_length: int | None = None,
    seed: int | None = None,
) -> tuple[dict[str, str], dict | bytes]:
    references: list[dict[str, object]] = []
    if ref_audio_bytes is not None:
        audio_val: object = ref_audio_bytes if wire_format == "msgpack" else ref_audio_b64
        references.append(
            {
                "audio": audio_val,
                "text": _to_simplified_zh(ref_transcript) if ref_transcript else "",
            }
        )

    payload: dict[str, object] = {
        "text": _to_simplified_zh(text),
        "format": "wav",
        "streaming": False,
        "normalize": True,
        "references": references,
        "temperature": 0.35 if temperature is None else temperature,
        "top_p": 0.65 if top_p is None else top_p,
        "repetition_penalty": 1.15 if repetition_penalty is None else repetition_penalty,
        "chunk_length": 150 if chunk_length is None else chunk_length,
    }
    if seed is not None:
        payload["seed"] = seed

    if wire_format == "msgpack":
        if msgpack is None:
            raise HTTPException(
                status_code=500,
                detail="FISH_SPEECH_WIRE_FORMAT=msgpack requires the 'msgpack' package",
            )
        return (
            {"Content-Type": "application/msgpack"},
            msgpack.packb(payload, use_bin_type=True),
        )
    if wire_format == "json":
        return ({"Content-Type": "application/json"}, payload)
    raise HTTPException(
        status_code=500,
        detail=f"Unsupported FISH_SPEECH_WIRE_FORMAT: {wire_format!r}",
    )


def create_app(
    *,
    upstream_url: str | None = None,
    wire_format: str | None = None,
    timeout_sec: float | None = None,
    max_ref_duration_sec: float | None = None,
    warmup_text: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Create the RawTTS Fish Speech FastAPI adapter application."""
    resolved_url = (
        (upstream_url if upstream_url is not None else os.environ.get("FISH_SPEECH_BASE_URL", "http://fish-speech:8080"))
        .strip()
        .rstrip("/")
    )
    resolved_wire = (
        (wire_format if wire_format is not None else os.environ.get("FISH_SPEECH_WIRE_FORMAT", "msgpack"))
        .strip()
        .lower()
    )
    resolved_timeout = (
        timeout_sec
        if timeout_sec is not None
        else float(os.environ.get("FISH_SPEECH_TIMEOUT_SEC", "120"))
    )
    resolved_max_ref_sec = (
        max_ref_duration_sec
        if max_ref_duration_sec is not None
        else float(
            os.environ.get(
                "FISH_SPEECH_MAX_REF_DURATION_SEC",
                str(DEFAULT_MAX_REF_DURATION_SEC),
            )
        )
    )
    resolved_warmup_text = (
        warmup_text if warmup_text is not None else os.environ.get("WARMUP_SYNTH_TEXT", "")
    ).strip()

    api = FastAPI(title="RawTTS Fish Speech Adapter", version="0.1.0")

    def _client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=resolved_url,
            timeout=resolved_timeout,
            transport=transport,
        )

    async def _call_tts(
        client: httpx.AsyncClient,
        text: str,
        ref_bytes: bytes | None,
        ref_b64: str | None,
        ref_tx: str | None,
        *,
        temperature: float | None = None,
        top_p: float | None = None,
        repetition_penalty: float | None = None,
        chunk_length: int | None = None,
        seed: int | None = None,
    ) -> bytes:
        headers, body = _build_tts_request(
            text=text,
            wire_format=resolved_wire,
            ref_audio_bytes=ref_bytes,
            ref_audio_b64=ref_b64,
            ref_transcript=ref_tx,
            temperature=temperature,
            top_p=top_p,
            repetition_penalty=repetition_penalty,
            chunk_length=chunk_length,
            seed=seed,
        )
        try:
            if isinstance(body, bytes):
                resp = await client.post("/v1/tts", content=body, headers=headers)
            else:
                resp = await client.post("/v1/tts", json=body, headers=headers)
            resp.raise_for_status()
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=504,
                detail=f"Fish Speech /v1/tts timed out after {resolved_timeout}s: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Fish Speech /v1/tts request failed: {exc}",
            ) from exc
        return resp.content

    @api.get("/health")
    async def health() -> dict[str, object]:
        try:
            async with _client() as client:
                resp = await client.get("/v1/health")
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Fish Speech upstream unhealthy at {resolved_url}: {exc}",
            ) from exc
        return {
            "status": "ok",
            "engine": "fish-speech",
            "upstream_url": resolved_url,
            "upstream_ok": True,
        }

    @api.post("/warmup")
    async def warmup() -> dict[str, object]:
        try:
            async with _client() as client:
                resp = await client.get("/v1/health")
                resp.raise_for_status()
                if resolved_warmup_text:
                    await _call_tts(client, resolved_warmup_text, None, None, None)
        except HTTPException as exc:
            raise HTTPException(status_code=503, detail=exc.detail) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Fish Speech warmup failed at {resolved_url}: {exc}",
            ) from exc
        return {"status": "ready", "engine": "fish-speech"}

    @api.post("/synthesize")
    async def synthesize(req: SynthesizeRequest) -> Response:
        if req.speed <= 0.0 or req.speed > 4.0:
            raise HTTPException(status_code=422, detail="speed must be in (0.0, 4.0]")
        speech_segments = [s for s in req.segments if s.kind in ("speech", "text") and s.text.strip()]
        if not speech_segments:
            raise HTTPException(status_code=422, detail="At least one non-empty speech segment is required")

        ref_bytes = _decode_ref_audio(req.ref_audio_b64)
        ref_b64_clean = req.ref_audio_b64 if ref_bytes is not None else None
        if ref_bytes is not None:
            ref_bytes, was_trimmed = _trim_ref_audio_wav(ref_bytes, resolved_max_ref_sec)
            if was_trimmed:
                ref_b64_clean = base64.b64encode(ref_bytes).decode("ascii")

        chunks: list[np.ndarray] = []
        pending_pauses_ms: list[int] = []
        target_sr: int | None = None

        async with _client() as client:
            for seg in req.segments:
                if seg.kind == "pause":
                    if seg.pause_ms <= 0:
                        continue
                    if target_sr is None:
                        pending_pauses_ms.append(seg.pause_ms)
                    else:
                        n_silence = max(1, int(round(target_sr * (seg.pause_ms / 1000.0))))
                        chunks.append(np.zeros(n_silence, dtype=np.float32))
                    continue

                text = seg.text.strip()
                if not text:
                    continue

                raw_wav = await _call_tts(
                    client,
                    text,
                    ref_bytes,
                    ref_b64_clean,
                    req.ref_transcript,
                    temperature=req.temperature,
                    top_p=req.top_p,
                    repetition_penalty=req.repetition_penalty,
                    chunk_length=req.chunk_length,
                    seed=req.seed,
                )
                seg_sr, samples = _decode_wav_mono(raw_wav)
                if target_sr is None:
                    target_sr = seg_sr
                    for p_ms in pending_pauses_ms:
                        n_silence = max(1, int(round(target_sr * (p_ms / 1000.0))))
                        chunks.append(np.zeros(n_silence, dtype=np.float32))
                    pending_pauses_ms.clear()
                elif seg_sr != target_sr:
                    new_len = max(1, int(round(len(samples) * (target_sr / seg_sr))))
                    samples = _resample_linear(samples, new_len)
                chunks.append(samples)

        final_sr = target_sr or DEFAULT_SAMPLE_RATE
        combined = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        if abs(req.speed - 1.0) > 1e-3 and len(combined) > 0:
            scaled_len = max(1, int(round(len(combined) / req.speed)))
            combined = _resample_linear(combined, scaled_len)

        wav_out = _encode_wav_pcm16(combined, final_sr)
        duration_sec = len(combined) / float(final_sr)
        return Response(
            content=wav_out,
            media_type="audio/wav",
            headers={
                "X-RawTTS-Engine": req.engine or "fish-speech",
                "X-RawTTS-Sample-Rate": str(final_sr),
                "X-RawTTS-Duration-Sec": f"{duration_sec:.3f}",
            },
        )

    return api


app = create_app()
