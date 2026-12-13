# AGENTS.md — RawTTS (`~/projects/rawtts`)

RawTTS is a multi-tenant Web + MCP custom voice cloning and TTS platform targeting Traditional Chinese (Taiwanese Mandarin) and Chinese-English code-switching, deployed via Docker to `dockerlab` and backed by pluggable GPU satellite adapters (`local-http`, `dginfra-cli` / ModaOne batch, and `vgpumcp` Colab service slot).

## 1. Specification-Driven Development (`plan-builder` SSOT)

- All architecture and implementation work is governed by `plan-builder` packages under `/plans/<cat>_<topic>/` (draft zone) and graduated `/specs/<cat>/<topic>/` (user-only graduation gate).
- Follow IDEF0-first modularization (`idef0.json` is the single code map SSOT; facade modules `<= 500` LOC target `300`, leaf modules `<= 1000` LOC target `300-800`). Never write a standalone `CODE_MAP.md`.
- Update the owning plan (`design.md`, `tasks.md`) and record decisions/events via `producer.ts` before changing product code.

## 2. Architecture & Storage Invariants

- **Persistence abstraction**: Phase 1 runs on SQLite + local filesystem storage for zero-external-account development, behind strict repository (`VoiceRepository`, `JobRepository`) and object-storage (`BlobStore`) interfaces so PostgreSQL and S3/Cloudflare R2/ModaOne S3 swap in via config without modifying domain services.
- **GPU Satellite Compute Separation**: Control Plane (Web + FastAPI + FastMCP) never holds GPU VRAM directly. All TTS synthesis and future LoRA training route through `InferenceProvider` / `TrainingProvider` adapters (`mock`, `http-worker`, `dginfra-batch`, `vgpumcp-slot`). Never hardcode vendor credentials or assume unverified backends exist.
- **MCP Discipline**: Expose Streamable HTTP at `/mcp` with Bearer token auth. Never return raw Base64 audio blobs in MCP tool responses; return signed/scoped download URLs (or MCP Resource URIs) with duration, sample rate, SHA-256, and `.srt` metadata.

## 3. Frontend, Security & Deployment Discipline

- **Web UI**: Follow utilitarian minimalist standards (`frontend-design` skill) — no decorative SaaS fluff, lazy event-driven updates (SSE), mobile chrome `<= 64px`.
- **Stealth UXBR**: Embed `data-visibility="paired-only"` UXBR overlay by default with `NEXT_PUBLIC_UXBR_ENABLED=false` kill-switch; keep `issues/assets/` gitignored.
- **Voice Consent & Safety**: Spoken consent recording is optional and no longer a hard gate across onboarding, publish, training, or singing (`consent_verified_at` is auto-stamped on ingest as an audit timestamp); never commit `.env*`, API keys, bearer tokens, or Google ADC files.
- **Dockerlab Deployment**: Package reproducible `Dockerfile` + `docker-compose.yml` for `dockerlab`. Live deployment or service restarts require explicit operator approval.
