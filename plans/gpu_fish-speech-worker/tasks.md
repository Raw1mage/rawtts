# Tasks: gpu_fish-speech-worker

## 1. Specification & Design

- [x] 1.1 Create `plans/gpu_fish-speech-worker/` (`proposal.md`, `spec.md`, `design.md`, `tasks.md`, `idef0.json`) — artifact: spec.md, design.md, idef0.json

## 2. RTX 3090 Deployment Package

- [x] 2.1 Create `deploy/gpu-worker-fish-speech/docker-compose.yml` and `.env.example` — artifact: deploy/gpu-worker-fish-speech/docker-compose.yml
- [x] 2.2 Create `deploy/gpu-worker-fish-speech/scripts/download-model.sh` (`chmod +x`) — artifact: deploy/gpu-worker-fish-speech/scripts/download-model.sh
- [x] 2.3 Create `deploy/gpu-worker-fish-speech/adapter/` (`Dockerfile`, `requirements.txt`, `app.py`) — artifact: deploy/gpu-worker-fish-speech/adapter/app.py
- [x] 2.4 Create `deploy/gpu-worker-fish-speech/README.md` — artifact: deploy/gpu-worker-fish-speech/README.md

## 3. Control Plane Alignment & Verification

- [x] 3.1 Add `RAWTTS_HTTP_WORKER_TIMEOUT_SEC` (default `120.0`) in `backend/app/synthesis/providers/router.py` and document in `.env.example` — artifact: backend/app/synthesis/providers/router.py:176
- [x] 3.2 Add deterministic tests in `backend/tests/test_fish_speech_adapter.py` and run pytest + compose config validation — artifact: backend/tests/test_fish_speech_adapter.py
- [x] 3.3 Make `GET /health` non-throwing on busy/unreachable worker (`backend/app/main.py`) and add RFC 7233 `Range` / `206` support to `GET /blobs/{token}` (`backend/app/api/rest.py`) — artifact: backend/app/main.py:128, backend/app/api/rest.py:526
- [x] 3.4 Add `PATCH /api/voices/{voice_id}`, optional synthesis quality/engine params (`engine`, `temperature`, `top_p`, `repetition_penalty`, `chunk_length`, `seed`), worker engine metadata in `GET /health`, and adapter parameter forwarding — artifact: backend/app/voices/router.py, backend/app/api/rest.py, backend/app/synthesis/providers/router.py, deploy/gpu-worker-fish-speech/adapter/app.py
- [x] 3.5 Add `RAWTTS_HTTP_WORKER_ENGINE` (default `cosyvoice2`) in `HttpWorkerProvider` and `.env.example`, plus standalone Fish Speech adapter hardening (`tw2s` conversion before `/v1/tts`, `<= 15.0s` reference WAV trim guard, conservative decoding defaults) — artifact: backend/app/synthesis/providers/router.py, .env.example, deploy/gpu-worker-fish-speech/adapter/app.py, backend/tests/test_fish_speech_adapter.py
