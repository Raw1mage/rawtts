# Proposal: gpu_fish-speech-worker

## Why

- RawTTS Control Plane (`dockerlab`) currently runs with `RAWTTS_DEFAULT_PROVIDER=mock` because no real GPU TTS satellite worker is deployed.
- The operator selected Fish Speech (`OpenAudio S1-mini` / `Fish Speech 1.5`) for their dedicated RTX 3090 (24 GB VRAM) GPU server to provide high-quality Taiwanese Mandarin and Chinese-English code-switching voice cloning.
- `HttpWorkerProvider` in `backend/app/synthesis/providers/router.py` expects a standardized RawTTS worker wire contract (`GET /health`, `POST /warmup`, `POST /synthesize` returning raw `audio/wav` bytes), whereas Fish Speech upstream `tools/api_server.py` exposes `GET /v1/health` and `POST /v1/tts` (msgpack/json).

## Original Requirement Wording (Baseline)

- "The user selected Fish Speech (`OpenAudio S1-mini` / `Fish Speech 1.5`) for their RTX 3090 (24 GB VRAM) GPU server. Deliver a complete, production-ready, self-contained RTX 3090 deployment package + adapter + plan + tests."

## Requirement Revision History

- 2026-12-09: initial draft created via `plan-init.ts` for `WO-rawtts-fish-speech-worker-package`.

## Effective Requirement Description

1. Deliver a self-contained RTX 3090 Docker Compose deployment package under `deploy/gpu-worker-fish-speech/` with two containers: `fish-speech` (CUDA inference server) and `rawtts-adapter` (FastAPI bridge).
2. Implement `rawtts-adapter` to translate RawTTS `HttpWorkerProvider` requests (`/health`, `/warmup`, `/synthesize`) into Fish Speech `/v1/health` and `/v1/tts` (`application/msgpack` default, `application/json` optional), concatenate speech segments + exact PCM silence pauses, handle speed adjustment, and fail loudly on errors.
3. Align `HttpWorkerProvider` in `backend/app/synthesis/providers/router.py` with `RAWTTS_HTTP_WORKER_TIMEOUT_SEC` (default `120.0`s) and document worker configuration in `.env.example`.
4. Add deterministic unit and loopback integration tests in `backend/tests/test_fish_speech_adapter.py`.

## Scope

### IN
- `plans/gpu_fish-speech-worker/` specification package (`proposal.md`, `spec.md`, `design.md`, `tasks.md`, `idef0.json`)
- `deploy/gpu-worker-fish-speech/` (`docker-compose.yml`, `.env.example`, `scripts/download-model.sh`, `adapter/Dockerfile`, `adapter/requirements.txt`, `adapter/app.py`, `README.md`)
- `backend/app/synthesis/providers/router.py` (`RAWTTS_HTTP_WORKER_TIMEOUT_SEC` env override, default `120.0`)
- `.env.example` (`RAWTTS_HTTP_WORKER_URL`, `RAWTTS_HTTP_WORKER_TIMEOUT_SEC`)
- `backend/tests/test_fish_speech_adapter.py`

### OUT
- Modifying `frontend/**`
- Live deployment to `dockerlab` or RTX 3090 GPU host in this work order
- Modifying `backend/pyproject.toml` dependencies

## Non-Goals

- Hosting GPU inference directly inside the `dockerlab` Control Plane
- Implementing `dginfra-batch` or `vgpumcp-slot` adapters

## Constraints

- Control Plane (`HttpWorkerProvider`) wire contract must remain backward-compatible (`GET /health`, `POST /warmup`, `POST /synthesize` -> `audio/wav`).
- Fail-loud error policy: never silently fall back to `mock` audio on upstream failure or timeout.
- VRAM budget on RTX 3090 (24 GB): ~3-5 GB for `OpenAudio S1-mini` / `Fish Speech 1.5` in `api_server.py`.

## What Changes

- New `deploy/gpu-worker-fish-speech/` self-contained RTX 3090 deployment package.
- Updated `HttpWorkerProvider` default timeout (`120.0`s) with `RAWTTS_HTTP_WORKER_TIMEOUT_SEC` override.
- New `backend/tests/test_fish_speech_adapter.py` covering msgpack/json wire modes, pause synthesis, speed adjustment, fail-loud errors, and `HttpWorkerProvider` loopback.

## Capabilities

### New Capabilities
- `fish-speech-gpu-satellite`: Self-contained RTX 3090 Fish Speech inference + FastAPI adapter bridging RawTTS Control Plane over HTTP.

### Modified Capabilities
- `http-worker-provider`: Configurable `RAWTTS_HTTP_WORKER_TIMEOUT_SEC` (default `120.0`s) for GPU synthesis latency.

## Impact

- Operators can spin up the Fish Speech GPU worker on an RTX 3090 host and connect `dockerlab` by setting `RAWTTS_DEFAULT_PROVIDER=http-worker` and `RAWTTS_HTTP_WORKER_URL`.
