# Design: gpu_fish-speech-worker

## Context

RawTTS Control Plane (`dockerlab`) delegates TTS synthesis to pluggable GPU satellites via `InferenceProvider`. `HttpWorkerProvider` in `backend/app/synthesis/providers/router.py` communicates with an HTTP worker over three endpoints (`GET /health`, `POST /warmup`, `POST /synthesize`). Fish Speech (`OpenAudio S1-mini` / `Fish Speech 1.5`) runs on an RTX 3090 (24 GB VRAM) and exposes `/v1/health` and `/v1/tts` using `ServeTTSRequest` / `ServeReferenceAudio` over `application/msgpack` or `application/json`.

## Goals / Non-Goals

**Goals**

- Provide a self-contained RTX 3090 deployment package under `deploy/gpu-worker-fish-speech/` using a 2-container architecture (`fish-speech` + `rawtts-adapter`).
- Preserve the exact `HttpWorkerProvider` wire contract without modifying Control Plane request/response schemas.
- Support both `application/msgpack` (default, lower overhead for binary reference audio) and `application/json` (base64 reference audio) wire modes.
- Keep VRAM usage well within RTX 3090 24 GB (~3-5 GB for `OpenAudio S1-mini` or `Fish Speech 1.5`).
- Enforce fail-loud error mapping (422 invalid input, 502 upstream error, 504 upstream timeout, 503 unhealthy).

**Non-Goals**

- Streaming chunked audio over `/synthesize` (RawTTS expects a complete `audio/wav` payload).
- Managing GPU weights inside the `dockerlab` repository (weights are downloaded on the RTX 3090 host via `scripts/download-model.sh`).

## Decisions

- **DD-1**: Use a 2-container sidecar architecture (`fish-speech` CUDA server + `rawtts-adapter` FastAPI bridge) instead of embedding RawTTS adapter code inside the upstream `fishaudio/fish-speech` image. Rationale: cleanly decouples upstream Fish Speech image upgrades from RawTTS segment concatenation, pause insertion, and speed adjustment logic.
- **DD-2**: Default `FISH_SPEECH_WIRE_FORMAT=msgpack` with `FISH_SPEECH_WIRE_FORMAT=json` option. Rationale: Fish Speech `/v1/tts` natively accepts `application/msgpack` with raw `bytes` in `ServeReferenceAudio.audio`, avoiding base64 bloat on 5-30s reference WAVs while retaining JSON compatibility for debugging.
- **DD-3**: Increase `HttpWorkerProvider` default timeout from `60.0`s to `120.0`s and expose `RAWTTS_HTTP_WORKER_TIMEOUT_SEC`. Rationale: multi-segment long-form synthesis and first-request CUDA warmup on RTX 3090 can exceed 60s.
- **DD-4**: When `speed != 1.0`, apply linear numpy resampling in `rawtts-adapter` after concatenating segments at a uniform sample rate. Rationale: guarantees deterministic duration scaling without requiring `torchaudio`/`librosa` in the lightweight adapter container.
- **DD-5**: Keep `GET /health` (and `GET /metrics`) non-throwing in `backend/app/main.py` when `inference_router.warmup()` raises `RawTTSError` (e.g., GPU worker busy returning `503`), returning HTTP `200` with `default_provider` and `provider_health.ready = false` while keeping `HttpWorkerProvider.warmup()` and `synthesize()` fail-loud. Add RFC 7233 single-byte `Range` / `206 Partial Content` + `Accept-Ranges: bytes` support on `GET /blobs/{token}` in `backend/app/api/rest.py` for browser `<audio>` playback and seeking.
- **DD-6**: Add `PATCH /api/voices/{voice_id}` (`UpdateVoiceRequest`) for updating `ref_transcript` (including clearing to `""`), `display_name`, and `default_speed` without re-uploading audio; add optional synthesis decoding quality & engine params (`engine`, `temperature`, `top_p`, `repetition_penalty`, `chunk_length`, `seed`) threaded via `quality_params` through `SynthesisService` -> `InferenceRouter` -> `HttpWorkerProvider` (forwarding only non-None fields for backward compatibility); surface optional worker `default_engine`, `available_engines`, and `engine` in `ProviderHealthResult` and `GET /health` `provider_health`.
- **DD-7**: Add `RAWTTS_HTTP_WORKER_ENGINE` (default `"cosyvoice2"`) in Control Plane config and `.env.example`, and have `HttpWorkerProvider.synthesize` always send `"engine": resolved_engine` (using per-request `engine` when non-empty and not `"auto"`, otherwise falling back to `RAWTTS_HTTP_WORKER_ENGINE`) while keeping RawTTS DB, UI, `.srt`, and original voice samples strictly in Taiwanese Traditional Chinese (`zh-TW`). Harden the standalone Fish Speech adapter (`deploy/gpu-worker-fish-speech/adapter/app.py`) with: (a) Traditional-to-Simplified conversion on `text` and `ref_transcript` right before calling Fish Speech `/v1/tts`, (b) a `<= 15.0s` (`FISH_SPEECH_MAX_REF_DURATION_SEC`) PCM WAV reference audio trim guard, and (c) conservative decoding defaults (`temperature=0.35`, `top_p=0.65`, `repetition_penalty=1.15`, `chunk_length=150`) with per-request override pass-through.

## Risks / Trade-offs

- `OpenAudio S1-mini` HuggingFace repo is gated and requires `HF_TOKEN` — mitigation: `scripts/download-model.sh` checks `HF_TOKEN` and documents `fish-speech-1.5` as an ungated alternative.
- `torch.compile` (`COMPILE=1`) increases first-request startup latency — mitigation: default `COMPILE=0` in `.env.example` with opt-in flag in `docker-compose.yml`.

## Critical Files

- `deploy/gpu-worker-fish-speech/docker-compose.yml` — RTX 3090 2-container stack definition
- `deploy/gpu-worker-fish-speech/adapter/app.py` — FastAPI bridge translating RawTTS `/synthesize` to Fish Speech `/v1/tts`
- `deploy/gpu-worker-fish-speech/scripts/download-model.sh` — Model weight downloader for `s1-mini` and `1.5`
- `backend/app/synthesis/providers/router.py` — `HttpWorkerProvider` timeout configurability
- `backend/tests/test_fish_speech_adapter.py` — Deterministic unit and loopback integration tests
