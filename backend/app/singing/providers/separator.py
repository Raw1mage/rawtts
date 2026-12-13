"""VocalSeparatorProvider, non-fallback SeparatorRouter, LlmserverSeparatorProvider, and MockSeparatorProvider (A12 leaf)."""

from __future__ import annotations

import asyncio
import io
import os
import time
import wave
import zipfile
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import httpx
import numpy as np

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.singing.pitch_align import measure_wav_rms_dbfs, probe_wav_info


@dataclass(frozen=True, slots=True)
class SeparatedStems:
    """Dry vocal and accompaniment WAV bytes returned by a vocal separator."""

    vocals_wav: bytes
    instrumental_wav: bytes
    driver_id: str
    vram_peak_mb: int | None = None


@runtime_checkable
class VocalSeparatorProvider(Protocol):
    """Pluggable vocal/instrumental stem separation adapter."""

    @property
    def name(self) -> ProviderName: ...
    async def separate(self, *, audio_bytes: bytes, filename: str, mime_type: str) -> SeparatedStems: ...
    async def health(self) -> dict[str, Any]: ...


def _extract_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        data = resp.json()
        if isinstance(data, dict):
            d = data.get("detail")
            code = str(data.get("error_code") or data.get("code") or (d.get("error_code") if isinstance(d, dict) else "") or "").strip()
            msg = str(data.get("error_message") or data.get("message") or (d.get("message") if isinstance(d, dict) else d) or resp.text).strip()
            return code, msg
    except ValueError:
        pass
    return "", (resp.text or f"HTTP {resp.status_code}").strip()


def _raise_for_upstream_status(resp: httpx.Response, *, context: str) -> None:
    if resp.status_code < 400:
        return
    code, msg = _extract_error(resp)
    if resp.status_code in (409, 503) or code in ("WORKLOAD_INFLIGHT", "SINGING_VRAM_BUSY"):
        raise RawTTSError(
            ErrorCode.SINGING_GPU_BUSY,
            f"Separator GPU busy during {context} (HTTP {resp.status_code} {code}): {msg}",
            http_status=503, outcome=OutcomeClass.FAILED,
            details={"upstream_status": resp.status_code, "upstream_code": code},
        )
    raise RawTTSError(
        ErrorCode.SINGING_SEPARATION_FAILED,
        f"BS-RoFormer failed during {context} (HTTP {resp.status_code}): {msg}",
        http_status=502, outcome=OutcomeClass.FAILED,
    )


def _extract_zip_stems(zip_bytes: bytes) -> tuple[bytes, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            vocals, inst = None, None
            for info in zf.infolist():
                if info.is_dir() or ".." in info.filename or info.filename.startswith("/"):
                    continue
                low = info.filename.lower()
                if low.endswith(".wav") and "vocal" in low and vocals is None:
                    vocals = zf.read(info)
                elif low.endswith(".wav") and ("inst" in low or "accomp" in low) and inst is None:
                    inst = zf.read(info)
            if vocals is None or inst is None:
                raise RawTTSError(ErrorCode.SINGING_SEPARATION_FAILED, "Separator ZIP missing vocals.wav or instrumental.wav")
            return vocals, inst
    except zipfile.BadZipFile as exc:
        raise RawTTSError(ErrorCode.SINGING_SEPARATION_FAILED, f"Corrupt separator ZIP result: {exc}") from exc


def _synth_wav(freq_hz: float, duration_sec: float, *, amplitude: float, sample_rate: int = 48000) -> bytes:
    n = max(int(sample_rate * max(duration_sec, 0.2)), 480)
    t = np.arange(n, dtype=np.float64) / sample_rate
    pcm = (amplitude * np.sin(2.0 * np.pi * freq_hz * t) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


class MockSeparatorProvider:
    """Deterministic zero-GPU stem separator for CI and contract testing."""

    def __init__(self, *, force_silent_vocals: bool = False) -> None:
        self._force_silent_vocals = force_silent_vocals

    @property
    def name(self) -> ProviderName:
        return ProviderName.MOCK

    async def separate(self, *, audio_bytes: bytes, filename: str, mime_type: str) -> SeparatedStems:
        dur, silent = 1.0, self._force_silent_vocals
        if len(audio_bytes) >= 44 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
            info = probe_wav_info(audio_bytes)
            dur = min(max(info.duration_sec, 0.2), 10.0)
            if measure_wav_rms_dbfs(audio_bytes) < -55.0:
                silent = True
        vocals_wav = _synth_wav(330.0, dur, amplitude=(0.0 if silent else 0.22), sample_rate=48000)
        inst_wav = _synth_wav(165.0, dur, amplitude=0.14, sample_rate=48000)
        return SeparatedStems(vocals_wav=vocals_wav, instrumental_wav=inst_wav, driver_id="mock_bs_roformer", vram_peak_mb=0)

    async def health(self) -> dict[str, Any]:
        return {"ready": True, "driver": "mock_bs_roformer", "vram_peak_mb": 0}


class LlmserverSeparatorProvider:
    """Async multipart HTTP adapter for llmserver :8110 /singing/separate/* (:7736 bs_roformer)."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        request_timeout_sec: float = 60.0,
        poll_interval_sec: float = 0.5,
        poll_timeout_sec: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        env_url = os.environ.get("RAWTTS_HTTP_WORKER_URL") or os.environ.get("RAWTTS_WORKER_URL", "")
        self._base_url = (base_url if base_url is not None else env_url).strip().rstrip("/")
        self._request_timeout_sec = request_timeout_sec
        self._poll_interval_sec = poll_interval_sec
        self._poll_timeout_sec = poll_timeout_sec
        self._transport = transport

    @property
    def name(self) -> ProviderName:
        return ProviderName.HTTP_WORKER

    def _require_url(self) -> str:
        if not self._base_url:
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                "RAWTTS_HTTP_WORKER_URL is not configured for llmserver bs_roformer separation",
                outcome=OutcomeClass.NOT_RUN,
            )
        return self._base_url

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self._require_url(), timeout=self._request_timeout_sec, transport=self._transport)

    async def separate(self, *, audio_bytes: bytes, filename: str, mime_type: str) -> SeparatedStems:
        try:
            async with self._client() as client:
                submit = await client.post("/singing/separate/jobs", files={"file": (filename or "song.wav", audio_bytes, mime_type)})
                _raise_for_upstream_status(submit, context="submit")
                remote_id = str(submit.json().get("job_id") or "").strip()
                if not remote_id:
                    raise RawTTSError(ErrorCode.SINGING_SEPARATION_FAILED, "Separator submit response missing job_id")

                deadline, vram_peak = time.monotonic() + self._poll_timeout_sec, None
                while True:
                    poll = await client.get(f"/singing/separate/jobs/{remote_id}")
                    _raise_for_upstream_status(poll, context="poll")
                    pdata = poll.json()
                    status = str(pdata.get("status") or "").strip().lower()
                    if pdata.get("vram_peak_mb") is not None:
                        vram_peak = int(pdata["vram_peak_mb"])
                    if status == "completed":
                        break
                    if status == "failed":
                        ec, em = str(pdata.get("error_code") or ""), str(pdata.get("error_message") or "remote separation failed")
                        if ec in ("WORKLOAD_INFLIGHT", "SINGING_VRAM_BUSY"):
                            raise RawTTSError(ErrorCode.SINGING_GPU_BUSY, em, http_status=503, outcome=OutcomeClass.FAILED)
                        raise RawTTSError(ErrorCode.SINGING_SEPARATION_FAILED, f"BS-RoFormer job {remote_id} failed ({ec}): {em}")
                    if time.monotonic() >= deadline:
                        raise RawTTSError(
                            ErrorCode.SINGING_UPSTREAM_TIMEOUT,
                            f"BS-RoFormer job {remote_id} timed out after {self._poll_timeout_sec:.0f}s",
                            outcome=OutcomeClass.INDETERMINATE,
                        )
                    await asyncio.sleep(self._poll_interval_sec)

                voc_resp = await client.get(f"/singing/separate/jobs/{remote_id}/result", params={"stem": "vocals"})
                _raise_for_upstream_status(voc_resp, context="result:vocals")
                ctype = voc_resp.headers.get("content-type", "").lower()
                if "application/zip" in ctype or voc_resp.content[:4] == b"PK\x03\x04":
                    vocals_wav, inst_wav = _extract_zip_stems(voc_resp.content)
                else:
                    vocals_wav = voc_resp.content
                    inst_resp = await client.get(f"/singing/separate/jobs/{remote_id}/result", params={"stem": "instrumental"})
                    _raise_for_upstream_status(inst_resp, context="result:instrumental")
                    inst_wav = inst_resp.content

                probe_wav_info(vocals_wav)
                probe_wav_info(inst_wav)
                return SeparatedStems(vocals_wav=vocals_wav, instrumental_wav=inst_wav, driver_id="bs_roformer", vram_peak_mb=vram_peak)
        except httpx.TimeoutException as exc:
            raise RawTTSError(ErrorCode.SINGING_UPSTREAM_TIMEOUT, f"BS-RoFormer timed out: {exc}", outcome=OutcomeClass.INDETERMINATE) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(ErrorCode.SINGING_SEPARATION_FAILED, f"BS-RoFormer transport error: {exc}", outcome=OutcomeClass.FAILED) from exc

    async def health(self) -> dict[str, Any]:
        if not self._base_url:
            return {"ready": False, "driver": "bs_roformer", "detail": "unconfigured"}
        try:
            async with self._client() as client:
                resp = await client.get("/singing/separate/health")
                return {"ready": resp.status_code == 200, "driver": "bs_roformer", "status_code": resp.status_code}
        except httpx.HTTPError as exc:
            return {"ready": False, "driver": "bs_roformer", "detail": str(exc)}


class SeparatorRouter:
    """Strict non-fallback router across VocalSeparatorProvider backends."""

    def __init__(
        self,
        *,
        default_provider: ProviderName = ProviderName.MOCK,
        providers: dict[ProviderName, VocalSeparatorProvider] | None = None,
    ) -> None:
        self._default_provider = default_provider
        self._providers: dict[ProviderName, VocalSeparatorProvider] = (
            dict(providers) if providers is not None
            else {ProviderName.MOCK: MockSeparatorProvider(), ProviderName.HTTP_WORKER: LlmserverSeparatorProvider()}
        )

    @property
    def default_provider(self) -> ProviderName:
        return self._default_provider

    def resolve(self, provider: ProviderName | None = None) -> VocalSeparatorProvider:
        target = provider or self._default_provider
        adapter = self._providers.get(target)
        if adapter is None:
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                f"Vocal separator provider '{target.value}' is not configured (zero silent fallback)",
                outcome=OutcomeClass.NOT_RUN,
            )
        return adapter

    async def separate(self, *, audio_bytes: bytes, filename: str, mime_type: str, provider: ProviderName | None = None) -> SeparatedStems:
        return await self.resolve(provider).separate(audio_bytes=audio_bytes, filename=filename, mime_type=mime_type)
