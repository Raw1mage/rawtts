"""SongComposerProvider, non-fallback ComposerRouter, LlmserverAceStepProvider, DginfraAceStepProvider, and MockSongComposerProvider (A32 leaf)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import time
import wave
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import httpx
import numpy as np

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.singing.pitch_align import probe_wav_info


@dataclass(frozen=True, slots=True)
class SongComposeRequest:
    """Typed payload submitted to a SongComposerProvider backend."""

    singing_job_id: str
    lyrics: str
    style_prompt: str
    language: str = "zh-TW"
    duration_sec: int = 90
    composer_tier: str = "2b-turbo"
    seed: int | None = None


@dataclass(frozen=True, slots=True)
class SongComposeResult:
    """Composed base_song WAV bytes and telemetry returned by a song composer."""

    base_song_wav: bytes
    sample_rate: int
    duration_sec: float
    driver_id: str
    vram_peak_mb: int | None = None


@runtime_checkable
class SongComposerProvider(Protocol):
    """Pluggable original lyrics-to-song composition adapter."""

    @property
    def name(self) -> ProviderName: ...
    def ensure_configured(self, *, composer_tier: str = "2b-turbo") -> None: ...
    async def compose(self, request: SongComposeRequest) -> SongComposeResult: ...
    async def health(self) -> dict[str, Any]: ...


def _extract_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        data = resp.json()
        if isinstance(data, dict):
            d = data.get("detail")
            code = str(data.get("error_code") or data.get("code") or (d.get("error_code") if isinstance(d, dict) else "") or "").strip()
            msg = str(data.get("error_message") or data.get("message") or data.get("error") or (d.get("message") if isinstance(d, dict) else d) or resp.text).strip()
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
            f"ACE-Step-1.5 GPU busy during {context} (HTTP {resp.status_code} {code}): {msg}",
            http_status=503,
            outcome=OutcomeClass.FAILED,
            details={"upstream_status": resp.status_code, "upstream_code": code},
        )
    raise RawTTSError(
        ErrorCode.SINGING_COMPOSE_FAILED,
        f"ACE-Step-1.5 failed during {context} (HTTP {resp.status_code}): {msg}",
        http_status=502,
        outcome=OutcomeClass.FAILED,
    )


def _synth_stereo_song_wav(*, duration_sec: float, seed: int, sample_rate: int = 48000, silent: bool = False) -> bytes:
    """Synthesize deterministic 48kHz stereo PCM WAV with audible vocal-band harmonic energy."""
    n = max(int(sample_rate * max(duration_sec, 0.4)), 4800)
    t = np.arange(n, dtype=np.float64) / sample_rate
    if silent:
        stereo = np.zeros((n, 2), dtype=np.int16)
    else:
        base_f = 261.63 + float(seed % 5) * 18.0
        vocal = 0.22 * np.sin(2.0 * np.pi * (base_f * 1.25) * t) + 0.08 * np.sin(2.0 * np.pi * (base_f * 2.0) * t)
        left = np.clip(vocal + 0.12 * np.sin(2.0 * np.pi * (base_f * 0.5) * t), -0.95, 0.95)
        right = np.clip(vocal + 0.12 * np.sin(2.0 * np.pi * (base_f * 0.75) * t), -0.95, 0.95)
        stereo = np.column_stack([(left * 32767.0).astype(np.int16), (right * 32767.0).astype(np.int16)])

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(stereo.tobytes())
    return buf.getvalue()


class MockSongComposerProvider:
    """Deterministic zero-GPU song composer for CI and contract testing."""

    def __init__(self, *, force_silent: bool = False) -> None:
        self._force_silent = force_silent

    @property
    def name(self) -> ProviderName:
        return ProviderName.MOCK

    def ensure_configured(self, *, composer_tier: str = "2b-turbo") -> None:
        return None

    async def compose(self, request: SongComposeRequest) -> SongComposeResult:
        seed_val = (
            request.seed
            if request.seed is not None
            else int(hashlib.sha256(f"{request.lyrics}|{request.style_prompt}".encode("utf-8")).hexdigest()[:8], 16)
        )
        synth_dur = min(max(request.duration_sec / 60.0, 0.6), 1.5)
        wav_bytes = _synth_stereo_song_wav(duration_sec=synth_dur, seed=seed_val, sample_rate=48000, silent=self._force_silent)
        info = probe_wav_info(wav_bytes)
        return SongComposeResult(
            base_song_wav=wav_bytes,
            sample_rate=info.sample_rate,
            duration_sec=info.duration_sec,
            driver_id="mock_ace_step",
            vram_peak_mb=0,
        )

    async def health(self) -> dict[str, Any]:
        return {"ready": True, "driver": "mock_ace_step", "vram_peak_mb": 0}


def _extract_task_id(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("task_id", "job_id", "id"):
            if payload.get(key):
                return str(payload[key]).strip()
        if isinstance(payload.get("data"), dict):
            return _extract_task_id(payload["data"])
    return ""


def _parse_query_entry(payload: Any, task_id: str) -> dict[str, Any]:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list) and data:
            for item in data:
                if isinstance(item, dict) and str(item.get("task_id") or "") == task_id:
                    return item
            return data[0] if isinstance(data[0], dict) else {}
        return data if isinstance(data, dict) else payload
    return payload[0] if isinstance(payload, list) and payload and isinstance(payload[0], dict) else {}


def _extract_audio_ref(entry: dict[str, Any]) -> str | None:
    for key in ("audio_path", "file", "result_url", "audio_url"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    result = entry.get("result")
    if isinstance(result, str) and result.strip():
        try:
            result = json.loads(result)
        except ValueError:
            return result.strip()
    if isinstance(result, list) and result:
        first = result[0]
        if isinstance(first, dict):
            for key in ("file", "audio_path", "path", "url"):
                if isinstance(first.get(key), str) and first[key].strip():
                    return first[key].strip()
        elif isinstance(first, str) and first.strip():
            return first.strip()
    if isinstance(result, dict):
        for key in ("file", "audio_path", "path", "url"):
            if isinstance(result.get(key), str) and result[key].strip():
                return result[key].strip()
    return None


class LlmserverAceStepProvider:
    """Async HTTP adapter for llmserver :8110 /acestep/* (:7738 ace_step 2b-turbo)."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        request_timeout_sec: float = 60.0,
        poll_interval_sec: float = 0.5,
        poll_timeout_sec: float = 360.0,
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

    def ensure_configured(self, *, composer_tier: str = "2b-turbo") -> None:
        if not self._base_url:
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                "RAWTTS_HTTP_WORKER_URL is not configured for llmserver ace_step composer",
                outcome=OutcomeClass.NOT_RUN,
            )
        if composer_tier == "xl-4b":
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                "composer_tier='xl-4b' exceeds interactive :7738 2b-turbo VRAM budget; route via provider='dginfra-batch'",
                outcome=OutcomeClass.NOT_RUN,
            )

    def _client(self) -> httpx.AsyncClient:
        self.ensure_configured()
        return httpx.AsyncClient(base_url=self._base_url, timeout=self._request_timeout_sec, transport=self._transport)

    async def compose(self, request: SongComposeRequest) -> SongComposeResult:
        self.ensure_configured(composer_tier=request.composer_tier)
        body: dict[str, Any] = {
            "prompt": request.style_prompt,
            "style_prompt": request.style_prompt,
            "lyrics": request.lyrics,
            "audio_duration": request.duration_sec,
            "duration_sec": request.duration_sec,
            "language": request.language,
            "composer_tier": request.composer_tier,
            "audio_format": "wav",
        }
        if request.seed is not None:
            body["seed"] = request.seed

        try:
            async with self._client() as client:
                submit = await client.post("/acestep/release_task", json=body)
                _raise_for_upstream_status(submit, context="release_task")
                task_id = _extract_task_id(submit.json())
                if not task_id:
                    raise RawTTSError(ErrorCode.SINGING_COMPOSE_FAILED, "ACE-Step-1.5 release_task missing task_id", http_status=502)

                deadline, vram_peak, audio_ref = time.monotonic() + self._poll_timeout_sec, None, None
                while True:
                    poll = await client.post("/acestep/query_result", json={"task_id_list": [task_id], "task_id": task_id})
                    _raise_for_upstream_status(poll, context="query_result")
                    entry = _parse_query_entry(poll.json(), task_id)
                    if entry.get("vram_peak_mb") is not None:
                        vram_peak = int(entry["vram_peak_mb"])

                    raw_status = entry.get("status")
                    norm = str(raw_status).strip().lower() if raw_status is not None else ""
                    if raw_status == 1 or norm in ("1", "completed", "succeeded", "ok", "done"):
                        audio_ref = _extract_audio_ref(entry)
                        break
                    if raw_status == 2 or norm in ("2", "failed", "error"):
                        ec = str(entry.get("error_code") or "").strip()
                        em = str(entry.get("error_message") or entry.get("error") or "remote composition failed").strip()
                        if ec in ("WORKLOAD_INFLIGHT", "SINGING_VRAM_BUSY"):
                            raise RawTTSError(ErrorCode.SINGING_GPU_BUSY, em, http_status=503, outcome=OutcomeClass.FAILED)
                        raise RawTTSError(ErrorCode.SINGING_COMPOSE_FAILED, f"ACE-Step-1.5 task {task_id} failed ({ec}): {em}", http_status=502)
                    if time.monotonic() >= deadline:
                        raise RawTTSError(
                            ErrorCode.SINGING_UPSTREAM_TIMEOUT,
                            f"ACE-Step-1.5 task {task_id} timed out after {self._poll_timeout_sec:.0f}s",
                            outcome=OutcomeClass.INDETERMINATE,
                        )
                    await asyncio.sleep(self._poll_interval_sec)

                if audio_ref and audio_ref.startswith("/acestep/"):
                    audio_resp = await client.get(audio_ref)
                else:
                    audio_resp = await client.get("/acestep/v1/audio", params={"path": audio_ref} if audio_ref else {"task_id": task_id})
                _raise_for_upstream_status(audio_resp, context="v1/audio")

                wav_bytes = audio_resp.content
                try:
                    info = probe_wav_info(wav_bytes)
                except RawTTSError as exc:
                    raise RawTTSError(
                        ErrorCode.SINGING_COMPOSE_FAILED,
                        f"ACE-Step-1.5 returned invalid PCM WAV: {exc.message}",
                        http_status=502,
                        outcome=OutcomeClass.FAILED,
                    ) from exc

                return SongComposeResult(
                    base_song_wav=wav_bytes,
                    sample_rate=info.sample_rate,
                    duration_sec=info.duration_sec,
                    driver_id="ace_step",
                    vram_peak_mb=vram_peak,
                )
        except httpx.TimeoutException as exc:
            raise RawTTSError(ErrorCode.SINGING_UPSTREAM_TIMEOUT, f"ACE-Step-1.5 timed out: {exc}", outcome=OutcomeClass.INDETERMINATE) from exc
        except httpx.HTTPError as exc:
            raise RawTTSError(ErrorCode.SINGING_COMPOSE_FAILED, f"ACE-Step-1.5 transport error: {exc}", http_status=502) from exc

    async def health(self) -> dict[str, Any]:
        if not self._base_url:
            return {"ready": False, "driver": "ace_step", "detail": "unconfigured"}
        try:
            async with self._client() as client:
                resp = await client.get("/acestep/health")
                return {"ready": resp.status_code == 200, "driver": "ace_step", "status_code": resp.status_code}
        except httpx.HTTPError as exc:
            return {"ready": False, "driver": "ace_step", "detail": str(exc)}


class DginfraAceStepProvider:
    """Cloud/exclusive GPU composer for ACE-Step-1.5 xl-4b (zero silent fallback when unconfigured)."""

    def __init__(self, *, endpoint_url: str | None = None, control_token: str | None = None) -> None:
        self._endpoint_url = (
            endpoint_url if endpoint_url is not None else os.environ.get("RAWTTS_DGINFRA_ACE_STEP_URL", "")
        ).strip().rstrip("/")
        self._control_token = (
            control_token if control_token is not None else os.environ.get("RAWTTS_DGINFRA_TOKEN", "")
        ).strip()

    @property
    def name(self) -> ProviderName:
        return ProviderName.DG_INFRA_BATCH

    def ensure_configured(self, *, composer_tier: str = "xl-4b") -> None:
        if not self._endpoint_url:
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                "dginfra-batch ACE-Step xl-4b backend is not configured (set RAWTTS_DGINFRA_ACE_STEP_URL); zero silent fallback",
                outcome=OutcomeClass.NOT_RUN,
            )

    async def compose(self, request: SongComposeRequest) -> SongComposeResult:
        self.ensure_configured(composer_tier=request.composer_tier)
        raise RawTTSError(
            ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
            "dginfra-batch ACE-Step cloud batch runner is not yet provisioned in this environment; zero silent fallback",
            outcome=OutcomeClass.NOT_RUN,
        )

    async def health(self) -> dict[str, Any]:
        return {"ready": bool(self._endpoint_url), "driver": "dginfra_ace_step", "detail": "configured" if self._endpoint_url else "unconfigured"}


class ComposerRouter:
    """Strict non-fallback router across SongComposerProvider backends (A32)."""

    def __init__(
        self,
        *,
        default_provider: ProviderName = ProviderName.MOCK,
        providers: dict[ProviderName, SongComposerProvider] | None = None,
    ) -> None:
        self._default_provider = default_provider
        self._providers: dict[ProviderName, SongComposerProvider] = (
            dict(providers)
            if providers is not None
            else {
                ProviderName.MOCK: MockSongComposerProvider(),
                ProviderName.HTTP_WORKER: LlmserverAceStepProvider(),
                ProviderName.DG_INFRA_BATCH: DginfraAceStepProvider(),
            }
        )

    @property
    def default_provider(self) -> ProviderName:
        return self._default_provider

    def resolve(self, provider: ProviderName | None = None, *, composer_tier: str = "2b-turbo") -> SongComposerProvider:
        target = provider or self._default_provider
        adapter = self._providers.get(target)
        if adapter is None:
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                f"Song composer provider '{target.value}' is not configured (zero silent fallback)",
                outcome=OutcomeClass.NOT_RUN,
            )
        adapter.ensure_configured(composer_tier=composer_tier)
        return adapter

    async def compose(self, request: SongComposeRequest, *, provider: ProviderName | None = None) -> SongComposeResult:
        return await self.resolve(provider, composer_tier=request.composer_tier).compose(request)
