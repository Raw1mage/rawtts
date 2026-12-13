# Handoff: RawTTS Long-Audio Voice Training Workflow (Phase 2A & 2B)

## Execution Contract

- **Objective**: Deliver RawTTS's two-layer Long-Audio Voice Training Workflow in `/home/pkcs12/projects/rawtts` strictly following `idef0.json` (`A1`–`A4`), `grafcet.json` (`G0`, `G1`, `G3`), and the operator-approved 2026-12-13 decisions:
  - **Phase 2A (Layer A — Engine-Agnostic Long-Audio Corpus Curation)**: Long audio/video upload (5–60 min) -> `ffmpeg` mono master extraction -> CPU ONNX `silero-vad` 3–12s slicing -> `AudioIngestService` SNR/LUFS QC -> pluggable `faster-whisper` (`zh-TW` `initial_prompt`) / `WhisperX` ASR -> minimalist Web Studio Corpus Workbench -> frozen immutable `rawtts-corpus-v1` snapshots with multi-engine exporters (`voxcpm_jsonl`, `cosyvoice_kaldi`, `gptsovits_list`).
  - **Phase 2B (Layer B — Pluggable `TrainingProvider`, `OpenBMB/VoxCPM` Native LoRA & A/B Serving)**: Consent-gated `VoxCPM2` / `v1.5` LoRA (`r=32`, `safetensors`) training over `llmserver` local `rawbase` RTX 3090 24GB time-sharing (preserving `dginfra-batch` cloud GPU adapter & `mock` test adapter), versioned `VoiceCheckpoint` registry, and Zero-Shot vs LoRA A/B synthesis across Web Playground and `/mcp`.
- **Definition of Done**:
  1. Every module declared in `idef0.json` exists 1:1 within facade (`<= 500` LOC, target `300`) and leaf (`<= 1000` LOC, target `300–800`) limits.
  2. All test vectors (`TV-01`..`TV-09`) pass in `pytest` (`test_corpus_workflow.py` for Phase 2A; `test_training_workflow.py` for Phase 2B) with zero regressions across existing Phase 1 and prompt-bank tests.
  3. Frontend Corpus Workbench (`CorpusWorkbenchTab.tsx`) and Training Panel (`TrainingPanel.tsx`) pass Next.js standalone build, `390x844` mobile layout checks (`overflowX === 0`, `headerH <= 64px`), lazy SSE updates, and stealth `paired-only` UXBR checks.
  4. Phase 2B `LlmserverTrainingProvider` live rollout executes ONLY after `[BRNS-DISPATCH]` to `llmserver ★main` (Task `4.1`) implements the agreed `/train/jobs` (`POST`/`GET`/`DELETE`, `control_auth`, `allow_evict_pinned`, `max_duration_secs`, Snapshot+Restore, `409` mutex) + dedicated `127.0.0.1:7735` `voxcpm` sidecar and passes the RTX 3090 24GB VRAM smoke gate (`<= 8,500–9,000 MiB` 3-way coexistence cap within `10,340 MiB` live headroom, plus `VoxCPM2` 2B vs `VoxCPM1.5` training peak).
  5. `python3 scripts/verify_release.py` exits with `ok: true`, all `tasks.md` items are ticked with verified `artifact:` paths, and `plan-validate.ts` reports 0 blockers before proposing graduation (user-only gate).

## Required Reads

- `AGENTS.md` (repository boundaries, IDEF0 modularization, storage portability, UXBR & security rules)
- `plans/voice_long-audio-training-workflow/proposal.md`
- `plans/voice_long-audio-training-workflow/spec.md`
- `plans/voice_long-audio-training-workflow/design.md`
- `plans/voice_long-audio-training-workflow/idef0.json` (authoritative 1:1 module map SSOT)
- `plans/voice_long-audio-training-workflow/grafcet.json` (3-level runtime controller)
- `plans/voice_long-audio-training-workflow/data-schema.json`
- `plans/voice_long-audio-training-workflow/errors.md` (5-class outcome codomain & error catalogue)
- `plans/voice_long-audio-training-workflow/test-vectors.json`
- `plans/voice_long-audio-training-workflow/observability.md`
- Skills before touching their domains: `coding-discipline`, `frontend-design`, `uxbr-integrate`, `dginfra-discipline` / `dginfra-batch`, `a2a-d2d-protocol`

## Stop Gates In Force

- **Cross-Repo Rollout Gate (`llmserver` Contract Locked 2026-12-13)**: The `llmserver ★main` contract is finalized in `design.md` (`POST/GET/DELETE /train/jobs` with `Authorization: Bearer <control_token>`, `allow_evict_pinned: true`, `max_duration_secs`, `409` mutex, Snapshot+Restore — NEVER `POST /control/lease` or `POST .../cancel`; dedicated `127.0.0.1:7735` `voxcpm` sidecar — NEVER `:7731`; managed `checkpoint_id` + anti-SSRF `lora_url`; zero ASR on `rawbase`). However, `llmserver` holds 0 code changes yet — do NOT assume live `/train/jobs` or `:7735` until Task `4.1` dispatches `[BRNS-DISPATCH]` to `llmserver ★main` (post operator approval) and returns `[BRNS-DONE]`.
- **RTX 3090 24GB VRAM Smoke Gate (DD-5)**: Live `rawbase` RTX 3090 (`24,576 MiB`) has `10,340 MiB` free headroom after `llamacpp_qwen3vl_8b` (`7,500 MiB`, `pinned: true`, `:7734`), `cosyvoice2` (`5,200 MiB`, `:7733`), and `1,536 MiB` WDDM buffer. Do NOT enable 3-way coexistence above `8,500–9,000 MiB` (switch to `cosyvoice2` time-sharing) or set `VoxCPM2` (2B) training live without a measured VRAM + Snapshot+Restore smoke receipt; keep `dginfra-batch` ready for non-disruptive daytime training (avoids pausing `tubelooker`/`Qwen3-VL-8B`).
- **Zero Silent Fallback**: Never silently fall back from `http-worker` / `dginfra-batch` / `faster-whisper` to `mock`, and never silently drop `checkpoint_id` on engine mismatch.
- **No Control Plane GPU VRAM / No `/tmp`**: Keep GPU execution strictly on satellites and put all scratch audio in `$XDG_CACHE_HOME/scratch/rawtts-corpus/` (`0700`).
- **No Unapproved Foreign Repo Edits, Live Deployments, or Plan Graduation**: Never edit foreign repos (`llmserver`, `dginfra-cli`), never deploy to `dockerlab` without operator approval, and never call `plan_graduate` (`verified -> living`, user-only).

## Execution-Ready Checklist

- [x] `idef0.json` validated via `specbase_diagram_validate` (5 levels: `A0`, `A1`–`A4`; 16 activities; 53 arrows; 0 errors) and rendered to SVGs.
- [x] `grafcet.json` validated via `specbase_diagram_validate` (3 levels: root, `S1`, `S3`; 18 steps total; 0 errors) and rendered to SVGs.
- [x] Complete `software`-profile artifacts authored (`proposal.md`, `spec.md`, `design.md`, `tasks.md`, `sequence.json`, `data-schema.json`, `errors.md`, `observability.md`, `test-vectors.json`, `handoff.md`).
- [x] `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, 2026-12-13) `[BRNS-ASK]` contract reply reconciled into `design.md`, `spec.md`, `proposal.md`, `tasks.md`, `errors.md`, `sequence.json`, `data-schema.json`, `test-vectors.json`, and `handoff.md` (zero unresolved contract placeholders remain).
- [ ] Operator reviews and approves specification package to promote `proposed -> designed -> planned` and kick off Phase 2A implementation (zero dependency on `llmserver` VoxCPM sidecar).
- [ ] After operator approval, Duty Officer dispatches `[BRNS-DISPATCH]` to `llmserver ★main` (Task `4.1`) to implement `/train/jobs` (`POST`/`GET`/`DELETE`), dedicated `127.0.0.1:7735` `voxcpm` sidecar, and the RTX 3090 VRAM smoke gate in parallel with Phase 2A.
