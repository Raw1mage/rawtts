# Spec: gpu_fish-speech-worker

## Purpose

This specification defines the self-contained RTX 3090 GPU satellite deployment package (`deploy/gpu-worker-fish-speech/`) and Control Plane alignment for Fish Speech (`OpenAudio S1-mini` / `Fish Speech 1.5`), bridging RawTTS `HttpWorkerProvider` requests to Fish Speech's `/v1/tts` API with deterministic audio assembly and fail-loud error semantics.

## Requirements

### Requirement: 2-Container RTX 3090 Deployment Stack

The deployment package SHALL define a two-service Docker Compose stack (`fish-speech` and `rawtts-adapter`) under `deploy/gpu-worker-fish-speech/docker-compose.yml` where `fish-speech` reserves 1 NVIDIA GPU and runs `tools/api_server.py`, and `rawtts-adapter` depends on `fish-speech` (`condition: service_healthy`) and exposes `${RAWTTS_WORKER_PORT:-8116}:8090`.

#### Scenario: Healthy stack startup

- **WHEN** `docker compose -f deploy/gpu-worker-fish-speech/docker-compose.yml up -d` starts on an RTX 3090 host with valid checkpoints
- **THEN** `fish-speech` passes `GET http://127.0.0.1:8080/v1/health` and `rawtts-adapter` becomes healthy on `GET http://127.0.0.1:8090/health`.

### Requirement: Health and Warmup Probes

`rawtts-adapter` SHALL expose `GET /health` and `POST /warmup` that probe upstream Fish Speech `GET /v1/health` and fail loudly with HTTP 503 if upstream is unreachable or returns non-200.

#### Scenario: Upstream unreachable on health or warmup

- **WHEN** `fish-speech` is unreachable or returns HTTP 500/503
- **THEN** `GET /health` and `POST /warmup` return HTTP 503 with structured error detail (never HTTP 200).

### Requirement: Synthesis Wire Translation and Audio Assembly

`rawtts-adapter` SHALL expose `POST /synthesize` accepting `{segments, speed, ref_transcript, ref_audio_b64}`, validate non-empty speech segments and valid base64 (HTTP 422 on invalid input), call Fish Speech `POST /v1/tts` using `application/msgpack` (default) or `application/json` (when `FISH_SPEECH_WIRE_FORMAT=json`) with `ServeReferenceAudio` (`references=[{"audio": ref_bytes, "text": ref_transcript or ""}]`), insert exact PCM16 silence for `pause` segments, align sample rates, apply `speed` resampling when `speed != 1.0`, and return PCM16 RIFF/WAVE `audio/wav` bytes with `X-RawTTS-Engine: fish-speech`, `X-RawTTS-Sample-Rate`, and `X-RawTTS-Duration-Sec` headers.

#### Scenario: Multi-segment synthesis with pause and reference audio

- **WHEN** `POST /synthesize` receives speech and pause segments with valid `ref_audio_b64` and `ref_transcript`
- **THEN** each speech segment is synthesized via `POST /v1/tts`, silence frames matching `pause_ms` are interleaved, and a valid PCM16 WAV stream is returned with HTTP 200.

#### Scenario: Upstream timeout or error during synthesis

- **WHEN** Fish Speech `/v1/tts` times out or returns an HTTP error
- **THEN** `POST /synthesize` fails loudly with HTTP 504 (timeout) or HTTP 502 (upstream error) and never returns mock audio.

### Requirement: Control Plane Timeout Configuration

`HttpWorkerProvider` in `backend/app/synthesis/providers/router.py` SHALL read `RAWTTS_HTTP_WORKER_TIMEOUT_SEC` from environment (defaulting to `120.0` seconds) when `timeout_sec` is not explicitly passed.

#### Scenario: Default and overridden worker timeout

- **WHEN** `HttpWorkerProvider()` is instantiated without explicit `timeout_sec`
- **THEN** it uses `float(os.environ.get("RAWTTS_HTTP_WORKER_TIMEOUT_SEC", "120.0"))`.

## Acceptance Checks

- [x] `plans/gpu_fish-speech-worker/` contains `proposal.md`, `spec.md`, `design.md`, `tasks.md`, `idef0.json`
- [x] `docker compose -f deploy/gpu-worker-fish-speech/docker-compose.yml config -q` exits 0
- [x] `backend/.venv/bin/pytest backend/tests/test_fish_speech_adapter.py backend/tests/test_synthesis.py -v` passes all tests
