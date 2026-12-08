# Proposal: RawTTS Phase 1 Architecture (`core/phase1-architecture`)

## Why

Building custom voices for Traditional Chinese (Taiwanese Mandarin) and Taiwanese workplace Chinese-English code-switching currently requires stitching together fragmented single-machine Gradio scripts, manual audio prep, and incompatible APIs. Creators and internal teams need a unified Web SaaS platform where an operator can create a voice profile, invite someone to record online via a guided teleprompter, publish the resulting voice as a live endpoint for instant text-to-speech testing, and connect external AI agent sessions (such as teaching slide-deck or video-production agents) over Streamable-HTTP MCP without leaking raw audio blobs into LLM context windows.

Following a "ship working value first, iterate to excellence" strategy, Phase 1 delivers the full end-to-end closed loop—voice onboarding, recording quality gate, zero-shot preview and logical publish, Taiwanese Mandarin text normalization, real-time Web Playground, OpenAI-compatible REST, and Streamable-HTTP MCP—while running on zero-external-account local persistence (`SQLite + LocalFS`) packaged via Docker for `dockerlab`, and cleanly abstracting persistence and GPU satellite compute (`http-worker` / `dockerlab`, `dginfra-cli` ModaOne batch, `vgpumcp` Colab slot) for seamless Phase 2 LoRA fine-tuning and Phase 3 singing extensions.

## What Changes

- Establishes the `rawtts` independent repository architecture anchored by a 6-level IDEF0 functional/code map (`A0`..`A5`) and a 3-level GRAFCET execution state machine (`G0`, `G1`, `G2`).
- Defines **A1 (Voices & Invites)**: voice profile creation, time-limited no-login recording invite links, client-side + server-side audio quality/consent verification, and immutable logical voice release publishing (`voice_id`).
- Defines **A2 (TW Speech Synthesis)**: Taiwanese Mandarin & code-switching text normalizer with per-voice and per-request pronunciation dictionaries, pluggable GPU satellite `InferenceRouter` (`mock`, `http-worker`, `dginfra-batch`, `vgpumcp-slot`), and parallel slide-deck batch synthesis emitting per-slide durations, `.srt` timestamps, and ZIP archives.
- Defines **A3 (Storage Abstraction)**: `VoiceRepository` / `JobRepository` (`SQLite` default, `PostgreSQL`-ready) and `BlobStore` (`LocalBlobStore` with HMAC signed download URLs default, `S3BlobStore` for Cloudflare R2 / ModaOne S3 ready), with Phase 2 LoRA and Phase 3 singing artifact columns pre-provisioned in schema.
- Defines **A4 (Web, REST & MCP Surfaces)**: Next.js Web Studio (utilitarian minimalist UI + stealth `paired-only` UXBR), FastAPI REST + OpenAI-compatible `/v1/audio/speech` + SSE progress stream, and FastMCP Streamable-HTTP `/mcp` server (`tts_list_voices`, `tts_synthesize`, `tts_synthesize_deck`, `tts_job_status`, `tts_pronunciation_dict`).
- Defines **A5 (Dockerlab Packaging & Verification)**: reproducible Dockerfiles, `docker-compose.yml` for `dockerlab`, and automated E2E + negative security test suite.

## Capabilities

- **Online Voice Onboarding & No-Login Recording Invites**: Operators open a new voice profile and share a scoped invite link so any speaker can record via browser teleprompter with live SNR/clipping checks and spoken consent capture.
- **Logical Zero-Cost Voice Publishing**: Verified reference audio, pronunciation rules, and synthesis defaults are frozen into a stable `voice_id` without provisioning dedicated idle GPU instances per voice.
- **Real-Time Web Playground & Dictionary Tuning**: Online text input with Taiwanese Mandarin normalization, inline pause markers (`[0.5s]`), custom pronunciation override editing, and immediate playback.
- **Agent-Ready Streamable-HTTP MCP Integration**: External agent sessions (e.g., slide-deck narration workflows) discover published voices and run single or batch slide synthesis, receiving signed download URLs, exact `duration_sec`, and `.srt` files rather than Base64 blobs.
- **Pluggable Satellite GPU & Storage Topology**: Local development runs immediately with `SQLite + LocalFS + mock/http-worker`; production deployment packages cleanly as Docker containers on `dockerlab` and integrates with `dginfra-cli` (ModaOne GPU/S3) and a future `vgpumcp` TTS backend slot.

## Impact

- **Repository**: Initializes `~/projects/rawtts` with strict IDEF0-driven modular layout (`backend/app/{voices,synthesis,storage,api,mcp}`, `frontend/src`, `deploy/`, `scripts/`).
- **Downstream Agent Consumers**: Enables any OpenCode / Antigravity agent session to connect to `https://<dockerlab-or-gateway>/mcp` via Bearer token and generate narration audio + synchronized `.srt` captions for teaching decks or videos.
- **Forward Compatibility**: Pre-provisions database and adapter contracts for Phase 2 (`Qwen3-TTS` LoRA fine-tuning via `dginfra-cli` / GPU batch workers) and Phase 3 (singing voice conversion/synthesis via `Seed-VC` / `SoulX-Singer` / `ACE-Step`) with zero breaking schema rewrites.
