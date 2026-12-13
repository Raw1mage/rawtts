# Handoff: RawTTS Custom-Voice Singing Synthesis Workflow (Phase 3A & 3B)

## Package Status

- **Slug**: `voice/singing-synthesis` (`plans/voice_singing-synthesis/`)
- **Lifecycle State**: `proposed` (initialized via `plan-init.ts`; `llmserver ★main` contract reconciled on 2026-12-13 with zero pending placeholders; ready for operator review and `plan-promote.ts` to `designed` / `implementing`)
- **Authoring Rounds**: Spec-only build (`WO-rawtts-plan-singing-synthesis-phase3`) + `llmserver` contract reconciliation (`WO-rawtts-plan-singing-reconcile-llmserver-contract`); zero product code, frontend, deploy, or foreign-repo files touched.

## Completed Artifacts

- `proposal.md`, `spec.md`, `design.md`, `tasks.md`, `errors.md`, `observability.md`, `handoff.md`
- `data-schema.json`, `sequence.json`, `test-vectors.json` (`TV-01`–`TV-08`)
- `idef0.json` + validated/rendered `idef0.A0.svg`, `idef0.A1.svg`, `idef0.A2.svg`, `idef0.A3.svg`, `idef0.A4.svg`
- `grafcet.json` + validated/rendered `grafcet.svg`, `grafcet.S2.svg`, `grafcet.S3.svg`

## Locked Cross-Repo Contract (`llmserver ★main`, 2026-12-13)

Reconciled against `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`):
- **Split `light_coexistent` Sidecars**: `:7736` (`bs_roformer`, ~2–4 GB) -> `/singing/separate/{health,jobs,jobs/{id},jobs/{id}/result}`; `:7737` (`soulx_singer`, ~6–10 GB) -> `/singing/svc/{health,jobs,jobs/{id},jobs/{id}/result}`; `:7738` (`ace_step`, `coexist_group = "music"`, ~6–8 GB w/ offload) -> `/acestep/{health,release_task,query_result,v1/audio}`. Weights at `$HOME/.local/share/llmserver/models/<ModelName>` (`:ro`).
- **Transport & Auth**: Async job submit/poll/download (`30–60s` proxy timeout on `:8110`) + `multipart/form-data` (`100 MiB` cap, zero JSON Base64 bloat); NEVER holds global TTS `gpu_lock`. `/singing/*` and `/acestep/*` use LAN isolation matching `/voxcpm/*`; `/train/jobs*` (for `xl-4b` & Phase 3C RVC) and `/control/*` preserve `control_auth` Bearer passthrough.

## Pending Execution Prerequisites & Operator Decisions

1. **Three Mandatory `llmserver` Phase 3 Governance Upgrades (Task `1.2`, pre-3A gate)**:
   - Persistent `pin_on_start = true` in `config/llmserver.toml` for `llamacpp_qwen3vl_8b` (`:7734`) and `cosyvoice2` (`:7733`) (fixing in-memory-only `pinned_drivers` at `src/llm-sidecar/src/main.rs:146,1423`).
   - Non-active sidecar `inflight` tracking across `:7735`+ sidecars / `:8110` adapter so `gpu_control.rs` returns `409 WORKLOAD_INFLIGHT` instead of evicting active `voxcpm` or singing inference.
   - Per-driver `idle_unload_secs` & `last_activity_by_driver` in `idle_sweeper` for unpinned `light_coexistent` sidecars (`bs_roformer`, `soulx_singer`, `ace_step`, `voxcpm`).
2. **Operator Decision & Authorization**:
   - Approve Phase 3A + 3B specification package and promote via `plan-promote.ts`.
   - Authorize `[BRNS-DISPATCH]` to `llmserver ★main` for Task `1.2` governance upgrades, Task `1.3` (`Gate S1`: `:7736` + `:7737`), and Task `4.1` (`Gate S2`: `:7738` + `train_jobs.rs` extension).

## Immediate Next Steps for Implementation Workers

1. **Promote Package & Execute `llmserver` Prerequisites (Tasks 1.2–1.3)**: Promote `voice_singing-synthesis` via `plan-promote.ts`, land the 3 `llmserver` governance upgrades (`pin_on_start`, `inflight` `409 WORKLOAD_INFLIGHT`, `idle_unload_secs`), and pass RTX 3090 `Gate S1` for `:7736` (`bs_roformer`) + `:7737` (`soulx_singer`).
2. **Execute Phase 3A (Tasks 2.1–3.2)**: Parallelize Backend (`backend/app/singing/` + `backend/app/storage/singing_repo.py` + `backend/app/mcp/singing_tools.py` + `backend/tests/test_singing_workflow.py`) and Frontend (`SingingStudioTab.tsx` `AI 翻唱`) under strict LOC ceilings (`<= 350` facade / `<= 550` leaf) and zero `/tmp` scratch.
3. **Execute Phase 3B (Tasks 4.1–6.2)**: After `Gate S2` passes for `:7738` (`ace_step`), implement `ACE-Step-1.5` composer adapter, `SongVoiceSwapBridge`, `tts_compose_song`, and `歌詞成曲` UI, followed by full `scripts/verify_release.py` and operator-approved `dockerlab` deployment.
