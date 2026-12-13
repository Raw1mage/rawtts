# Tasks: RawTTS Phase 1 Architecture

All tasks below map 1:1 to `idef0.json` activities (`A1`..`A5`). Close every completed checkbox with its machine-verifiable `artifact:` on the same line.

## 1. Storage & Domain Contracts (`A3`)

- [x] 1.1 Implement storage factory and environment config loader (`SQLite + LocalFS` default, `PostgreSQL + S3/R2/ModaOne S3` config hooks) — artifact: backend/app/storage/factory.py
- [x] 1.2 Implement `VoiceRepository` and `JobRepository` on SQLite (WAL mode) with Phase 2 LoRA and Phase 3 singing nullable columns — artifact: backend/app/storage/repository.py
- [x] 1.3 Implement `BlobStore` protocol and `LocalBlobStore` with SHA-256 verification, path-traversal guard, and HMAC expiring download URLs — artifact: backend/app/storage/blob_store.py

## 2. Voice Lifecycle & No-Login Invite Capture (`A1`)

- [x] 2.1 Implement `VoiceService` for voice CRUD, status state machine, and time-limited hashed recording invite tokens + random consent codes — artifact: backend/app/voices/service.py
- [x] 2.2 Implement `AudioIngestService` enforcing WAV validation, 5–30s duration check, peak clipping check, SNR >= 18 dB check, and `-23 LUFS` loudness normalization — artifact: backend/app/voices/ingest.py
- [x] 2.3 Implement `VoicePublisher` freezing verified reference clip, transcript, and dictionary snapshot into immutable `PUBLISHED` releases — artifact: backend/app/voices/publisher.py
- [x] 2.4 Wire `A1` voice REST facade router exposing `/api/voices/*` and `/api/invites/*` — artifact: backend/app/voices/router.py

## 3. Taiwanese Mandarin Normalizer & GPU Satellite Synthesis (`A2`)

- [x] 3.1 Implement `TaiwanTextNormalizer` with Taiwanese date/number/percent expansion, local polyphone defaults, per-voice/override dictionary merge, and `[0.5s]` pause tag parsing — artifact: backend/app/synthesis/normalizer.py
- [x] 3.2 Implement `InferenceRouter` and `InferenceProvider` adapters (`mock`, `http-worker` for Qwen3-TTS Docker worker, `dginfra-batch` adapter contract with SU teardown hooks, and fail-fast `vgpumcp-slot`) — artifact: backend/app/synthesis/providers/router.py
- [x] 3.3 Implement `DeckBatchService` for parallel slide synthesis, exact duration computation, `.srt` generation, and downloadable ZIP/manifest packaging — artifact: backend/app/synthesis/deck_batch.py
- [x] 3.4 Wire `A2` synthesis facade coordinating single, preview, warmup, and batch execution — artifact: backend/app/synthesis/service.py

## 4. Unified REST, Streamable-HTTP MCP & Web Studio (`A4`)

- [x] 4.1 Implement REST API router, Bearer token authentication, OpenAI-compatible `/v1/audio/speech`, signed `/blobs/{token}` download route, and `/api/events` SSE stream — artifact: backend/app/api/rest.py
- [x] 4.2 Implement FastMCP Streamable-HTTP `/mcp` server exposing `tts_list_voices`, `tts_synthesize`, `tts_synthesize_deck`, `tts_job_status`, and `tts_pronunciation_dict` (zero Base64 blobs) — artifact: backend/app/mcp/server.py
- [x] 4.3 Wire unified FastAPI + FastMCP application entrypoint (`backend/app/main.py`) with `/health` and `/metrics` — artifact: backend/app/main.py
- [x] 4.4 Build Next.js Web Studio (voice list, invite link generator, no-login teleprompter recorder with live Web Audio SNR/clipping meter, Playground with real-time dictionary editor, and default-on stealth `paired-only` UXBR with kill-switch) — artifact: frontend/src/app/page.tsx

## 5. Dockerlab Packaging & Independent Verification (`A5`)

- [x] 5.1 Author `Dockerfile` (backend + frontend + optional Qwen3-TTS `http-worker`), `deploy/docker-compose.yml` for `dockerlab`, `.env.example`, and stack contract verifier — artifact: deploy/build_check.py
- [x] 5.2 Implement automated E2E and negative security test suite covering `TV-01`..`TV-06` (invite capture, publish, TW normalization, MCP slide-deck batch, signed blob security, fail-fast satellite probes) — artifact: backend/tests/test_e2e_mcp.py
- [x] 5.3 Implement top-level release verification runner and record clean passing test + mobile CDP visual verification evidence — artifact: scripts/verify_release.py

## 6. Post-Phase-1 Amendments (External MCP Exposure & Studio Publishing)

- [x] 6.1 Support `RAWTTS_PUBLIC_BASE_URL` in `StorageConfig` and `LocalBlobStore.sign_url` for absolute HTTPS blob URLs, and expose MCP/blob headers in CORS (`DD-11`) — artifact: backend/app/storage/blob_store.py
- [x] 6.2 Allow `VoicePublisher.publish_voice` to publish Studio-recorded `PREVIEW_READY` voices with verified `ref_audio_key` (`DD-12`) — artifact: backend/app/voices/publisher.py
- [x] 6.3 Update MCP `tts_list_voices` (default `PUBLISHED`, include `samples[]`) and thread `sample_id` + quality params through `tts_synthesize` and `tts_synthesize_deck` (`DD-13`) — artifact: backend/app/mcp/server.py
- [x] 6.4 Add unit/E2E tests for Studio publish, `RAWTTS_PUBLIC_BASE_URL`, and MCP voice/sample listing & synthesis, then verify `dockerlab` deployment — artifact: backend/tests/test_api_mcp.py
