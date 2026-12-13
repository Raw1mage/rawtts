# Design: RawTTS Phase 1 Architecture

## Context

RawTTS is a standalone multi-tenant Web Studio and Streamable-HTTP MCP server (`~/projects/rawtts`) enabling operators to open voice profiles, invite speakers to record online, publish custom Taiwanese Mandarin + English code-switching voices, test them live in a Web Playground, and invoke them programmatically from other AI agent sessions (for example, teaching slide-deck or video-production pipelines).

Deployment targets `dockerlab` via Docker Compose for the Control Plane + Web Studio, while offloading heavy GPU synthesis (Phase 1) and LoRA fine-tuning (Phase 2) to existing infrastructure satellites (`http-worker` on GPU hosts, `dginfra-cli` ModaOne batch containers + S3, and a reserved `vgpumcp` Colab service adapter slot). All architecture modules map 1:1 to `idef0.json` (`A0`..`A5`) and runtime execution transitions follow `grafcet.json` (`G0`, `G1`, `G2`).

```mermaid
flowchart LR
    Web["Next.js Web Studio\n(Invite Recorder + Playground + UXBR)"] -->|REST / SSE| App["FastAPI + FastMCP\n(Dockerlab Control Plane)"]
    Agent["External Agent Sessions\n(Slide / Video Workflows)"] -->|Streamable-HTTP /mcp| App
    App -->|VoiceRepository / JobRepository| DB["SQLite WAL\n(Postgres-ready)"]
    App -->|BlobStore HMAC Signed URLs| Blobs["LocalFS Blobs\n(R2 / ModaOne S3-ready)"]
    App -->|InferenceRouter| Sat1["http-worker\n(Qwen3-TTS Docker)"]
    App -->|InferenceRouter| Sat2["dginfra-batch\n(ModaOne GPU + S3)"]
    App -.->|Reserved Slot| Sat3["vgpumcp-slot\n(Pending TTS Backend)"]
```

## Goals / Non-Goals

### Goals
- Ship a complete, verifiable Phase 1 closed loop ("先求有、再求好"): voice creation, no-login invite recording with audio/consent validation, zero-shot logical publish, real-time Web Playground, OpenAI-compatible `/v1/audio/speech`, and Streamable-HTTP `/mcp`.
- Deliver first-class Taiwanese Mandarin (`繁體中文`) and Chinese-English code-switching text normalization with per-voice and per-request pronunciation dictionaries.
- Keep local development zero-dependency (`SQLite + LocalFS + mock/http-worker`) while preserving clean repository and `BlobStore` interfaces for `PostgreSQL` and `S3 / Cloudflare R2 / ModaOne S3`.
- Provide batch slide-deck synthesis (`tts_synthesize_deck`) returning signed download URLs, exact `duration_sec`, and `.srt` files so downstream agents never bloat context with Base64 audio.
- Pre-provision schema and adapter extension slots for Phase 2 (`Qwen3-TTS` LoRA training via `dginfra-cli`) and Phase 3 (singing engines `Seed-VC` / `SoulX-Singer` / `ACE-Step`).

### Non-Goals
- No Phase 2 LoRA fine-tuning GPU pipeline execution in Phase 1 (schema & provider hooks only).
- No Phase 3 singing voice conversion/synthesis execution in Phase 1 (multi-artifact voice profile slots only).
- No modification of foreign repositories (`vgpumcp`, `dginfra-cli`, `opencode`, `ideas`); cross-repo satellite extensions must use `[BRNS-ASK]` / `[BRNS-DISPATCH]`.
- No live deployment or restart of `dockerlab` services without explicit operator approval.

## Decisions

### DD-1: IDEF0-First 5-Domain Modular Topology
- **Decision**: Decompose RawTTS Phase 1 into 5 orthogonal top-level domains (`A1 Voices`, `A2 Synthesis`, `A3 Storage`, `A4 Interfaces`, `A5 Packaging/Verification`) with thin facades (`<= 300` LOC target, `500` hard cap) and dedicated leaf modules (`<= 700` LOC target, `1000` hard cap) mapped 1:1 in `idef0.json`.
- **Rationale**: Prevents monolithic FastAPI/Next.js files and makes every worker task independently testable and traceable.

### DD-2: Dual-Track Engine Anchor (`Qwen3-TTS Base`) Behind Pluggable Satellite Adapters
- **Decision**: Target `Qwen3-TTS (1.7B Base)` (Apache 2.0) as the canonical TTS engine behind an abstract `InferenceProvider` protocol (`backend/app/synthesis/providers/router.py`), shipping four named provider bindings:
  1. `mock`: deterministic offline PCM/WAV synthesizer for local dev, unit tests, and CI without GPU.
  2. `http-worker`: standard HTTP/Docker GPU worker contract (`POST /synthesize`, `GET /health`, `POST /warmup`) deployable on `dockerlab` or any LAN/cloud GPU container.
  3. `dginfra-batch`: adapter invoking `dginfra-cli` batch containers + ModaOne S3 (`afspod-cloudstorage.dginfra.gov.tw`) for headless batch synthesis / Phase 2 LoRA training, strictly enforcing `dginfra-discipline` (SU preflight, run ledger, S3 heartbeat, deadman teardown, and orphan reconciliation).
  4. `vgpumcp-slot`: typed integration slot aligned with `vgpumcp/service` (`VgpuServiceClient`, pinned TLS `192.168.100.141:8100/mcp`, bearer registry, single-charge invariants). Because `vgpumcp` currently registers image/video Colab backends only (`minimax-h3-colab`, `interior-*`, `txt2img-sdxl-colab`) and has no TTS backend yet, invoking `vgpumcp-slot` in Phase 1 fails fast with `PROVIDER_BACKEND_UNSUPPORTED` rather than fabricating a fake call or silently falling back.
- **Rationale**: Honors the user's satellite ecosystem honestly without violating no-silent-fallback rules or assuming unbuilt foreign backends.

### DD-3: Logical Publishing & Zero-Idle Multi-Voice Architecture
- **Decision**: Publishing a voice (`A13`) freezes an immutable release row (`voice_id`, `release_version`, `ref_audio_key`, `ref_transcript`, `dict_snapshot`, `default_speed`) in metadata storage. All published voices share the configured synthesis pool; no per-voice GPU allocation occurs.
- **Rationale**: Allows dozens of published voices with zero idle compute burn.

### DD-4: Unified FastAPI + FastMCP Server with Reference-Based Audio Delivery
- **Decision**: Mount REST (`/api/*`), OpenAI-compatible (`/v1/audio/speech`), signed blob download (`/blobs/{token}`), SSE events (`/api/events`), and Streamable-HTTP MCP (`/mcp`) within one FastAPI application (`backend/app/main.py`) sharing identical Bearer auth and domain services. MCP tools NEVER return Base64 audio; they return HMAC-signed (LocalFS) or presigned (S3) URLs with `duration_sec`, `sample_rate`, `sha256`, and `srt_url`.
- **Rationale**: Eliminates auth/dictionary drift between Web Playground and MCP agents and protects agent context windows from multi-megabyte binary bloat.

### DD-5: SQLite + LocalFS Default Behind Strict Repository & BlobStore Interfaces
- **Decision**: Implement `SQLiteVoiceRepository` / `SQLiteJobRepository` (via SQLAlchemy async or parameterized `aiosqlite`) and `LocalBlobStore` (storing blobs under `RAWTTS_DATA_DIR/blobs/` with HMAC-SHA256 expiring download URLs) as Phase 1 defaults. Keep `PostgresRepository` and `S3BlobStore` (Cloudflare R2 / ModaOne S3 SigV4) as configuration-selected implementations behind the same abstract interfaces.
- **Rationale**: Zero external account friction during Phase 1 development and `dockerlab` initial rollout, while keeping cloud SaaS migration a pure config/adapter swap.

### DD-6: Mandatory Spoken Consent & Client/Server Audio Quality Gate
- **Decision**: Every voice invite generates a one-time random verification phrase (e.g., `"我同意授權 RawTTS 建立我的語音聲線，驗證碼 4829"`). Both client-side Web Audio API (ambient 3s noise floor, live clipping indicator) and server-side `AudioIngestService` (WAV container check, duration `5s..30s`, peak clipping, SNR >= 18 dB, `-23 LUFS` loudness normalization) gate ingestion before `PREVIEW_READY` / `PUBLISHED`.
- **Rationale**: Bad room audio ruins zero-shot timbre, and consent logging mitigates unauthorized voice cloning risk from day one.

### DD-7: Utilitarian Minimalist Frontend + Default-On Stealth UXBR (`paired-only`)
- **Decision**: Build the Next.js Web Studio following `frontend-design` (compact utilitarian layout, mobile chrome `<= 64px`, zero horizontal overflow, SSE lazy updates with zero polling) and `uxbr-integrate` (embed `data-visibility="paired-only"` overlay by default with `NEXT_PUBLIC_UXBR_ENABLED=false` build kill-switch, and gitignore `issues/assets/`).
- **Rationale**: Aligns with fleet frontend and visual feedback standards while keeping zero visual footprint for external unpaired visitors.
- **DD-8**: Open-by-default self-hosted auth: when RAWTTS_API_TOKEN is unset or empty (default), /api/*, /api/events, /v1/audio/speech, and /mcp allow unauthenticated requests directly without 401; HMAC blob signature verification (RAWTTS_SIGNING_SECRET) and spoken consent gates remain enforced.
- **DD-9**: Add direct Studio mic recording and WAV upload endpoint (POST /api/voices/{voice_id}/upload) with optimal TW-Mandarin+EN training script so users can record or upload directly on the main Studio page without invite links.
- **DD-10**: Remove the 5.0-30.0s min/max audio duration cap in AudioIngestService so any non-empty WAV with detectable active speech is accepted regardless of duration, while keeping silence, clipping, format, and SNR gates intact.
- **DD-11**: DD-11: Support optional RAWTTS_PUBLIC_BASE_URL in StorageConfig and LocalBlobStore.sign_url so deployed MCP/REST responses emit absolute HTTPS download URLs (while defaulting to empty for relative /blobs/{token} in local tests); expose Mcp-Session-Id and blob metadata headers in CORS.
- **DD-12**: DD-12: Allow VoicePublisher.publish_voice to promote Studio-recorded PREVIEW_READY voices (direct upload or prompt-bank samples) that hold a valid ref_audio_key blob even when consent_audio_key is null, while preserving CONSENT_MISSING rejection when ref_audio_key is absent or when an invite consent_audio_key is present but missing from BlobStore.
- **DD-13**: DD-13: In MCP tts_list_voices, default status filtering to PUBLISHED (with explicit status='ALL' or specific VoiceStatus allowed) and include recorded style samples (samples[]) per voice; thread optional sample_id through MCP tts_synthesize and tts_synthesize_deck.

## Risks / Trade-offs

- **Risk 1 — GPU Satellite Cold Start Latency**: On-demand `dginfra-cli` batch containers or cold `http-worker` containers can add 15–90s startup latency.
  - *Mitigation*: Expose non-blocking `POST /api/warmup` triggered on Playground mount / `tts_list_voices`; use async `job_id` + SSE / `tts_job_status` for multi-slide `tts_synthesize_deck` jobs so HTTP MCP calls never time out.
- **Risk 2 — `vgpumcp` Lacks a TTS Colab Backend Today**: Attempting to call `vgpumcp` directly for TTS would fail with unknown backend.
  - *Mitigation*: Document this explicitly as an integration boundary; use `http-worker` (on `dockerlab` / LAN GPU) or `dginfra-batch` for live GPU execution in Phase 1, and send a `[BRNS-ASK]` to `vgpumcp` when ready to register a `qwen3-tts-colab` backend.
- **Risk 3 — SQLite Write Contention Under Multi-Tenant Burst**: Concurrent batch deck jobs updating status rows could hit SQLite lock contention.
  - *Mitigation*: Enable SQLite `WAL` mode + `busy_timeout=5000` in Phase 1, and switch to PostgreSQL via `RAWTTS_DB_URL` before opening public high-concurrency SaaS traffic.
- **Risk 4 — Pronunciation Drift on Taiwanese Technical Jargon**: General TTS models misread local polyphones and mixed English acronyms.
  - *Mitigation*: Enforce deterministic `TaiwanTextNormalizer` + editable per-voice dictionary + per-call MCP `dict_overrides`.

## Critical Files

| Activity | Module Path | Role | Responsibility |
| --- | --- | --- | --- |
| `A1` | `backend/app/voices/router.py` | facade | Voice REST router & lifecycle orchestration |
| `A11` | `backend/app/voices/service.py` | leaf | Voice CRUD & time-limited no-login invite tokens |
| `A12` | `backend/app/voices/ingest.py` | leaf | WAV validation, SNR/clipping checks, `-23 LUFS` normalization |
| `A13` | `backend/app/voices/publisher.py` | leaf | Immutable voice release publishing (`voice_id`) |
| `A2` | `backend/app/synthesis/service.py` | facade | Synthesis coordination facade |
| `A21` | `backend/app/synthesis/normalizer.py` | leaf | Taiwanese Mandarin + code-switching normalizer & pause parser |
| `A22` | `backend/app/synthesis/providers/router.py` | leaf | Pluggable GPU satellite router (`mock`, `http-worker`, `dginfra-batch`, `vgpumcp-slot`) |
| `A23` | `backend/app/synthesis/deck_batch.py` | leaf | Parallel slide-deck synthesis, duration calc, `.srt` & ZIP packaging |
| `A3` | `backend/app/storage/factory.py` | facade | Config-driven storage bundle factory |
| `A31` | `backend/app/storage/repository.py` | leaf | SQLite/PostgreSQL repositories with Phase 2/3 extension columns |
| `A32` | `backend/app/storage/blob_store.py` | leaf | LocalFS HMAC-signed BlobStore + S3/R2/ModaOne interface |
| `A4` | `backend/app/main.py` | facade | FastAPI + FastMCP unified entry point |
| `A41` | `backend/app/api/rest.py` | leaf | Bearer auth, `/v1/audio/speech`, signed download route, SSE events |
| `A42` | `backend/app/mcp/server.py` | leaf | Streamable-HTTP `/mcp` tools for external agents |
| `A43` | `frontend/src/app/page.tsx` | leaf | Next.js Web Studio, invite recorder, Playground, stealth UXBR |
| `A5` | `scripts/verify_release.py` | facade | Release verification runner |
| `A51` | `deploy/build_check.py` | leaf | Dockerlab compose/image contract verifier |
| `A52` | `backend/tests/test_e2e_mcp.py` | leaf | Full E2E REST + MCP + negative security test suite |

## Code anchors

- `backend/app/storage/factory.py` — `create_storage_bundle` — A3 storage bundle factory and env config loader
- `backend/app/storage/repository.py` — `SQLiteVoiceRepository,SQLiteJobRepository` — A31 SQLite WAL repositories with Phase 2/3 extension columns
- `backend/app/storage/blob_store.py` — `LocalBlobStore` — A32 LocalFS BlobStore with SHA-256 integrity, traversal guard, and HMAC URLs
- `backend/app/voices/service.py` — `VoiceService` — A11 voice CRUD, state transitions, and hashed recording invites
- `backend/app/voices/ingest.py` — `AudioIngestService` — A12 WAV validation, clipping/SNR gates, and -23 LUFS normalization
- `backend/app/voices/publisher.py` — `VoicePublisher` — A13 consent-gated immutable voice release publisher
- `backend/app/voices/router.py` — `create_voice_router,router` — A1 REST facade router for /api/voices/* and /api/invites/*
- `backend/app/synthesis/normalizer.py` — `TaiwanTextNormalizer` — A21 Taiwanese Mandarin normalizer, TW lexicon/dict precedence, and pause tag parser
- `backend/app/synthesis/providers/router.py` — `InferenceRouter,InferenceProvider` — A22 non-fallback GPU satellite router (mock, http-worker, dginfra-batch, vgpumcp-slot)
- `backend/app/synthesis/deck_batch.py` — `DeckBatchService` — A23 bounded-parallel slide-deck TTS, SRT generation, and ZIP archive builder
- `backend/app/synthesis/service.py` — `SynthesisFacade,SynthesisService` — A2 synthesis orchestration facade for single, preview, warmup, and deck batch
- `backend/app/api/rest.py` — `create_rest_router, verify_bearer_token, BearerAuthMiddleware, EventBus, MetricsRegistry` — A41 REST API, Bearer auth, OpenAI /v1/audio/speech, signed /blobs/{token}, and SSE EventBus
- `backend/app/mcp/server.py` — `mcp_app, register_mcp_tools, create_mcp_server` — A42 Streamable-HTTP /mcp server exposing 5 TTS tools with signed URLs and zero Base64 blobs
- `backend/app/main.py` — `create_app, app` — A4 Unified FastAPI + Streamable-HTTP MCP entrypoint with /health and /metrics
- `frontend/src/app/page.tsx` — `StudioPage` — A43 Next.js Web Studio, invite recorder, Playground, and stealth paired-only UXBR
- `deploy/build_check.py` — `check_docker_stack` — A51 Dockerlab packaging & contract verifier
- `backend/tests/test_e2e_mcp.py` — `test_full_voice_to_mcp_flow` — A52 E2E & negative security suite (TV-01..TV-06)
- `scripts/verify_release.py` — `main` — A5 release verification facade
