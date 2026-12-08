# Specification: RawTTS Phase 1 Architecture

## Purpose

Define verifiable functional, protocol, security, and operational requirements for RawTTS Phase 1 so that engineering workers can implement and verify the Web Studio, FastAPI/FastMCP backend, pluggable GPU satellite adapters, and Dockerlab deployment package deterministically.

## Requirements

### Requirement: Voice Profile Onboarding and No-Login Recording Invites

The system MUST allow an authenticated operator to create a voice profile in `DRAFT` state and mint a cryptographically random, time-limited recording invite token so a speaker can record reference and consent audio in a browser without creating a user account.

#### Scenario: Operator creates voice and speaker submits valid reference and consent audio

- **GIVEN** an authenticated operator creates voice `pincy-lecture` with invite TTL `24h`
- **WHEN** the invited speaker opens the invite URL, passes the 3-second ambient noise check, records a spoken consent clip matching the displayed verification code, and records a 10-second Taiwanese Mandarin reference clip (24kHz+ mono WAV, duration `5s..30s`, peak `< -0.5 dBFS`, SNR `>= 18 dB`)
- **THEN** `AudioIngestService` normalizes loudness to `-23 LUFS`, stores both clips in `BlobStore`, marks the voice `PREVIEW_READY`, and returns a signed preview status without requiring speaker login.

#### Scenario: Speaker uploads clipped or expired invite audio

- **GIVEN** an expired/revoked invite token OR an uploaded clip shorter than `3s`, clipped (`>= 0.99` full scale over `> 5` consecutive samples), or non-WAV payload
- **WHEN** the speaker submits the upload
- **THEN** the API rejects the request with a typed error (`INVITE_EXPIRED`, `AUDIO_CLIPPED`, `AUDIO_TOO_SHORT`, or `AUDIO_FORMAT_UNSUPPORTED`) and performs zero state mutation.

### Requirement: Logical Voice Release Publishing

The system MUST freeze a verified voice's reference clip, transcript, pronunciation dictionary snapshot, and default synthesis parameters into an immutable `PUBLISHED` release (`voice_id`) without allocating a dedicated persistent GPU instance per voice.

#### Scenario: Publish voice and list across Web, REST, and MCP

- **GIVEN** a voice in `PREVIEW_READY` state with verified consent and reference clip
- **WHEN** the operator invokes `POST /api/voices/{voice_id}/publish`
- **THEN** the voice transitions to `PUBLISHED` with monotonically incremented `release_version`, becomes immediately visible to Web Playground, `/v1/audio/speech`, and MCP `tts_list_voices`, and leaves prior `DRAFT` voices excluded from published listings.

### Requirement: Taiwanese Mandarin and Code-Switching Text Normalization

The system MUST normalize Traditional Chinese (Taiwanese Mandarin) and English code-switching text deterministically prior to synthesis, supporting numeric/date verbalization, Taiwanese polyphone defaults, per-voice pronunciation dictionaries, per-request overrides, and explicit pause tags (`[0.5s]`).

#### Scenario: Normalize Taiwanese workplace code-switching script with dictionary override

- **GIVEN** input `"2026/12/09 這個 PR 的 API latency 大概 200ms [0.5s] 請 review"` and dictionary entry `{"PR": "P-R", "API": "A-P-I"}`
- **WHEN** `TaiwanTextNormalizer.normalize()` executes
- **THEN** it expands the date to Taiwanese spoken phrasing, preserves English tokens with dictionary substitutions, parses `[0.5s]` into a structured `500ms` silence segment, and returns deterministic normalized segments with zero Mainland vocabulary substitution.

### Requirement: Pluggable GPU Satellite Inference Routing

The system MUST route synthesis jobs through an abstract `InferenceProvider` interface supporting `mock` (deterministic WAV generator for local/CI verification), `http-worker` (Qwen3-TTS Docker worker deployed on `dockerlab` or LAN GPU host), `dginfra-batch` (ModaOne GPU batch adapter following `dginfra-discipline` SU guardrails and mandatory teardown), and `vgpumcp-slot` (explicitly typed non-fallback slot respecting `vgpumcp/service` contract until a TTS Colab backend is registered in `vgpumcp`).

#### Scenario: Switch inference provider via environment configuration without code edits

- **GIVEN** `RAWTTS_INFERENCE_PROVIDER=mock` in local CI or `RAWTTS_INFERENCE_PROVIDER=http-worker` with `RAWTTS_WORKER_URL` on `dockerlab`
- **WHEN** a synthesis request arrives for a published `voice_id`
- **THEN** `InferenceRouter` dispatches to the configured provider, validates WAV header and non-zero duration, stores the output in `BlobStore`, and returns typed `ok` outcome; if a provider is unconfigured or unavailable (including `vgpumcp-slot` lacking a registered TTS backend), it fails fast with a typed error (`PROVIDER_UNAVAILABLE` / `PROVIDER_BACKEND_UNSUPPORTED`) and NEVER silently falls back.

### Requirement: Streamable-HTTP MCP Server for Agent Slide-Deck Narration

The system MUST expose a Bearer-authenticated Streamable-HTTP MCP endpoint at `/mcp` implementing `tts_list_voices`, `tts_synthesize`, `tts_synthesize_deck`, `tts_job_status`, and `tts_pronunciation_dict`, delivering audio strictly via signed download URLs (never inline Base64 audio in tool results).

#### Scenario: Slide-deck agent synthesizes multi-slide narration batch via MCP

- **GIVEN** an external agent session authenticated with a valid Bearer token calling `tts_synthesize_deck(voice_id, slides=[P01..P05], format="wav")`
- **WHEN** `DeckBatchService` executes normalization and synthesis across all slides
- **THEN** each slide produces a stored audio clip, exact `duration_sec`, and aligned `.srt` subtitle file, plus a downloadable ZIP archive and JSON manifest; the MCP response contains only compact JSON metadata and HMAC-signed download URLs (zero Base64 audio payloads).

#### Scenario: Unauthenticated or unauthorized MCP tool invocation

- **GIVEN** a missing, malformed, or revoked Bearer token on `/mcp`
- **WHEN** any MCP JSON-RPC request is sent
- **THEN** the server rejects the request with HTTP `401 Unauthorized` before executing any tool handler.

### Requirement: Persistence Abstraction and Forward-Compatible Schema

The system MUST default to `SQLite + LocalBlobStore` for zero-external-account development and Dockerlab MVP deployment, while isolating all DB and blob I/O behind `VoiceRepository`, `JobRepository`, and `BlobStore` interfaces that support `PostgreSQL` and `S3/R2/ModaOne S3` via configuration, and pre-provisioning nullable Phase 2 (`lora_artifact_uri`, `training_status`) and Phase 3 (`singing_artifact_uri`) fields.

#### Scenario: Local blob downloads enforce HMAC expiry and prevent path traversal

- **GIVEN** a signed URL generated by `LocalBlobStore.sign_url(key, ttl_seconds=900)`
- **WHEN** a caller fetches with a valid unexpired signature, the server streams the exact bytes with matching `Content-Type` and `ETag`; WHEN a caller tampers with the key (e.g. `../etc/passwd`), omits the signature, or uses an expired token, the server returns HTTP `403 Forbidden`.

### Requirement: Utilitarian Web Studio with Stealth Paired-Only UXBR

The Web frontend MUST follow utilitarian minimalist ergonomics (mobile chrome `<= 64px`, zero horizontal overflow at `390x844`, SSE event-driven updates without clock polling) and embed CMSAI Stealth UXBR (`data-visibility="paired-only"`) by default with an explicit `NEXT_PUBLIC_UXBR_ENABLED=false` build kill-switch.

#### Scenario: Production build with UXBR default vs kill-switch

- **GIVEN** default build configuration, unpaired visitors see zero UXBR FAB footprint until woken via `Ctrl+Shift+B` or `?uxbr=1`
- **WHEN** built with `NEXT_PUBLIC_UXBR_ENABLED=false`
- **THEN** the compiled bundle contains zero references to `feedback/overlay.js`.

## Acceptance Checks

- [ ] `idef0.json` and `grafcet.json` pass `specbase_diagram_validate` and render all SVGs with zero errors.
- [ ] `plan-validate.ts plans/core_phase1-architecture --target-state planned --placeholders block` exits `0` with zero blockers.
- [ ] End-to-end automated suite passes: voice create -> invite upload (valid + negative rejected cases) -> publish -> Web/REST `/v1/audio/speech` -> MCP `tts_list_voices`, `tts_pronunciation_dict`, `tts_synthesize`, `tts_synthesize_deck`, `tts_job_status` -> signed download byte & SHA-256 verification.
- [ ] Security negative probes pass: expired invite `403/410`, bad Bearer `401`, tampered blob signature / path traversal `403`, unconfigured satellite provider fail-fast (no silent fallback).
- [ ] Dockerlab `docker compose config` and image build succeed cleanly with non-root runtime user, persistent volume mount, and `/health` readiness check.
