# Handoff: RawTTS Phase 1 Architecture

## Execution Contract

- **Objective**: Implement RawTTS Phase 1 in `/home/pkcs12/projects/rawtts` strictly following the 1:1 module map in `idef0.json` (`A1`..`A5`) and runtime state transitions in `grafcet.json` (`G0`, `G1`, `G2`), delivering a verified Dockerlab-ready Web Studio + FastAPI/FastMCP backend running on `SQLite + LocalFS` with pluggable GPU satellite adapters (`mock`, `http-worker`, `dginfra-batch`, `vgpumcp-slot`).
- **Definition of Done**:
  1. Every module declared in `idef0.json` exists within its facade (`<= 500` LOC, target `300`) and leaf (`<= 1000` LOC, target `300–800`) bounds.
  2. All test vectors (`TV-01`..`TV-06`) pass via `pytest` against a live local server, proving voice invite -> capture -> publish -> Playground -> Streamable-HTTP MCP `tts_synthesize_deck` -> signed WAV + SRT retrieval with zero inline Base64 audio.
  3. Frontend passes real-phone CDP layout checks (`390x844` `overflowX === 0`, `headerH <= 64px`), default-on `paired-only` UXBR visibility check, and `NEXT_PUBLIC_UXBR_ENABLED=false` kill-switch verification.
  4. `deploy/build_check.py` validates Dockerfiles and `docker-compose.yml` cleanly for `dockerlab`.
  5. Every task in `tasks.md` is ticked with its exact `artifact:` path, `plan-validate.ts` passes with zero blockers, and `plan-promote.ts --to verified` succeeds before notifying the user.

## Required Reads

- `AGENTS.md` (repository boundaries, IDEF0 modularization, UXBR & security rules)
- `plans/core_phase1-architecture/proposal.md`
- `plans/core_phase1-architecture/spec.md`
- `plans/core_phase1-architecture/design.md`
- `plans/core_phase1-architecture/idef0.json` (authoritative 1:1 code map SSOT)
- `plans/core_phase1-architecture/grafcet.json` (runtime state machine)
- `plans/core_phase1-architecture/data-schema.json`
- `plans/core_phase1-architecture/errors.md` (mandatory outcome codomain & error codes)
- `plans/core_phase1-architecture/test-vectors.json`
- Skills before touching their domains: `uxbr-integrate`, `frontend-design`, `mcp-implementation`, `dginfra-discipline` / `dginfra-batch`, `vgpumcp`

## Stop Gates In Force

- **No Silent Satellite Fallback**: Never silently fall back from a failed or unsupported provider (`vgpumcp-slot`, unreachable `http-worker`) to `mock`. Return the exact typed error code from `errors.md`.
- **No Foreign Repo Mutation**: Do not edit `vgpumcp`, `dginfra-cli`, `opencode`, or `ideas` from this repo. If a `qwen3-tts-colab` backend is needed in `vgpumcp`, pause and dispatch `[BRNS-ASK]` / report to operator.
- **No Unapproved Live Dockerlab Deployment**: Building and validating Docker images locally is permitted; pushing, starting, or restarting live containers on `dockerlab` requires explicit operator approval.
- **No Unapproved Plan Graduation**: Never run `plan_graduate` (`verified -> living`); report readiness and stop for user approval.
- **No Secrets in Git or Logs**: Never commit `.env*`, Bearer tokens, HMAC signing secrets, ModaOne keys, or Google ADC files.

## Execution-Ready Checklist

- [x] Independent Git repository initialized at `/home/pkcs12/projects/rawtts` with `.gitignore` (including `issues/assets/`) and `AGENTS.md`.
- [x] `idef0.json` validated (6 levels, 18 activities, 62 arrows) and rendered to `idef0.A0.svg`..`idef0.A5.svg`.
- [x] `grafcet.json` validated (3 levels: root, S1, S2) and rendered to `grafcet.svg`, `grafcet.S1.svg`, `grafcet.S2.svg`.
- [x] Full `software` profile artifacts authored (`proposal.md`, `spec.md`, `design.md`, `sequence.json`, `data-schema.json`, `test-vectors.json`, `errors.md`, `observability.md`, `tasks.md`, `handoff.md`).
- [x] `plan-validate.ts --target-state planned --placeholders block` passes with 0 blockers and package promoted `proposed -> designed -> planned`.
