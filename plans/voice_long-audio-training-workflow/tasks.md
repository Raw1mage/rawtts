# Tasks: RawTTS Long-Audio Voice Training Workflow (Phase 2A & 2B)

## 0. Specification Package & Diagrams (Spec-Only Round)

- [x] 0.1 Author IDEF0 functional decomposition (`A0`, `A1`–`A4`, 16 activities, 53 arrows) and validate via `specbase_diagram_validate` — artifact: idef0.json
- [x] 0.2 Author 3-level GRAFCET runtime controller (`G0`, `G1`, `G3`) and validate via `specbase_diagram_validate` — artifact: grafcet.json
- [x] 0.3 Author `proposal.md`, `spec.md`, `design.md`, `sequence.json`, `data-schema.json`, `errors.md`, `observability.md`, `test-vectors.json`, `tasks.md`, and `handoff.md` — artifact: proposal.md, spec.md, design.md, sequence.json, data-schema.json, errors.md, observability.md, test-vectors.json, handoff.md

## 1. Phase 2A — Backend Long-Audio Corpus Pipeline (Layer A: `A1`, `A2`, `A41`)

- [x] 1.1 Extend `backend/app/models.py` (`JobKind.CORPUS_PREP`, `LongAudioImport`, `VoiceSample` curation fields, `CorpusSnapshot`) and implement `TrainingRepository` / `SQLiteTrainingRepository` with idempotent schema migrations — artifact: backend/app/models.py, backend/app/storage/training_repo.py
- [x] 1.2 Implement `LongAudioImporter` (`A11`: MIME/size/duration validation, `BlobStore` raw persistence, bounded `ffmpeg` 48kHz master + 16kHz analysis extraction under `$XDG_CACHE_HOME/scratch/rawtts-corpus/`) — artifact: backend/app/corpus/importer.py
- [x] 1.3 Implement `VadSpeechSlicer` (`A12`: CPU ONNX `silero-vad` pause-boundary segmentation into 3–12s slices, zero-speech `empty` detection) and `CorpusClipScorer` (`A13`: reuse `AudioIngestService` `-23 LUFS` / `SNR >= 18 dB` / clipping QC & `auto_approved`/`needs_review`/`rejected` classification) — artifact: backend/app/corpus/slicer.py, backend/app/corpus/qc.py
- [x] 1.4 Implement pluggable RawTTS-side `AsrProvider` / `AsrRouter` (`A21`: `faster-whisper` with `zh-TW` `initial_prompt`, optional `whisperx` diarization hook, `mock` adapter; no `rawbase` ASR dependency; low-confidence `< 0.75` downgrade to `needs_review`) — artifact: backend/app/corpus/asr.py
- [x] 1.5 Implement `CorpusPrepFacade` (`A1`: async job runner + monotonic `progress_seq` SSE updates) and `CorpusSnapshotExporter` (`A23`: immutable `rawtts-corpus-v1` freeze + `voxcpm_train.jsonl`/`voxcpm_val.jsonl`, `cosyvoice_kaldi/*`, `gptsovits.list` exporters) — artifact: backend/app/corpus/pipeline.py, backend/app/corpus/exporter.py
- [x] 1.6 Implement Corpus REST/SSE router (`A2`: `POST/GET /long-audio-imports`, `PATCH /samples/{sample_id}`, `POST /samples/bulk-review`, `POST/GET /corpus-snapshots`) and wire into `backend/app/main.py` — artifact: backend/app/corpus/router.py, backend/app/main.py

## 2. Phase 2A — Frontend Corpus Workbench (`A22`)

- [x] 2.1 Add typed API client functions & TypeScript interfaces for long-audio imports, clip review/bulk-review, and corpus snapshots — artifact: frontend/src/lib/types.ts, frontend/src/lib/api.ts
- [x] 2.2 Implement utilitarian minimalist `CorpusWorkbenchTab.tsx` (`長語音語料匯入`, SSE stage progress, filterable clip table with Range audio player, inline zh-TW transcript edit, `批次核准高信心片段`, `凍結訓練語料` bar) and wire into main studio page preserving `headerH <= 64px` and stealth `paired-only` UXBR — artifact: frontend/src/components/CorpusWorkbenchTab.tsx, frontend/src/app/page.tsx

## 3. Phase 2A — Deterministic Verification & Release Gate

- [x] 3.1 Author `backend/tests/test_corpus_workflow.py` covering `TV-01`, `TV-02`, `TV-03` (multi-segment import -> VAD -> QC -> MockASR -> review -> immutable multi-engine snapshot, pure-silence `empty`, invalid/oversize fail-fast, backward compatibility with existing 8-prompt samples) — artifact: backend/tests/test_corpus_workflow.py
- [x] 3.2 Run `backend/.venv/bin/pytest backend/tests/ -v`, Next.js standalone build + `390x844` mobile/UXBR QA, and `python3 scripts/verify_release.py` (confirm `ok: true`) — artifact: scripts/verify_release.py

## 4. Phase 2B — Cross-Repo `llmserver` Implementation Dispatch & RTX 3090 VRAM Smoke Gate

- [x] 4.1 Following the completed 2026-12-13 `[BRNS-ASK]` contract reconciliation with `llmserver ★main` (recorded in `design.md`), dispatch `[BRNS-DISPATCH]` to `llmserver ★main` (after operator approves this plan) to implement `/train/jobs` (`POST`, `GET`, `DELETE /train/jobs/{id}`, `Authorization: Bearer <control_token>`, `409` mutex, `allow_evict_pinned: true`, `max_duration_secs` watchdog, Snapshot+Guaranteed Restore of `llamacpp_qwen3vl_8b` + `cosyvoice2`), the dedicated `127.0.0.1:7735` `voxcpm` sidecar (bypassing `:7731`, managed `checkpoint_id` + anti-SSRF `lora_url` validation), and the 3090 VRAM smoke harness — artifact: design.md
- [x] 4.2 Execute RTX 3090 24GB smoke gate via `llmserver` validating (a) `voxcpm` inference + hot-loaded LoRA stays `<= 8,500–9,000 MiB` within live `10,340 MiB` free headroom (or configuring `cosyvoice2` time-sharing if exceeded) and (b) single-speaker `VoxCPM2` 2B vs `VoxCPM1.5` LoRA `r=32` training peak VRAM, step throughput, and verified Snapshot+Restore of `llamacpp_qwen3vl_8b` (`pinned: true`) + `cosyvoice2` — artifact: none (cross-repo smoke receipt recorded in design.md DD-5)

## 5. Phase 2B — Backend `TrainingProvider`, Checkpoint Registry & LoRA Binding (`A3`, `A41`, `A42`)

- [x] 5.1 Implement `TrainingProvider` protocol, non-fallback `TrainingRouter`, and `MockTrainingProvider` — artifact: backend/app/training/providers/router.py
- [x] 5.2 Implement `LlmserverTrainingProvider` (`POST /train/jobs`, `GET /train/jobs/{id}`, `DELETE /train/jobs/{id}`, `Authorization: Bearer <control_token>`, `allow_evict_pinned: true`, `max_duration_secs`, `409` mutex -> `TRAINING_GPU_BUSY`, OOM/timeout fail-loud, Snapshot+Restore verification) and `DginfraBatchTrainingProvider` (non-disruptive daytime cloud GPU: ModaOne S3 staging, SU cap, heartbeat, deadman teardown) — artifact: backend/app/training/providers/llmserver.py, backend/app/training/providers/dginfra.py
- [x] 5.3 Implement `TrainingFacade` (`A3`: spoken-consent gate, single-active-job lock, voice status transition/restore), `TrainingJobMonitor` (`A33`: `progress_seq` monotonicity, `indeterminate` timeout handling, SSE fan-out), `CheckpointRegistryService` (`A4`: SHA-256 verification, atomic activate/rollback/delete), and Training REST/SSE router (`A31`) — artifact: backend/app/training/service.py, backend/app/training/monitor.py, backend/app/training/checkpoints.py, backend/app/training/router.py
- [x] 5.4 Implement `resolve_synthesis_checkpoint` (`A42`: tenant/voice/engine compatibility check, strict `checkpoint_id` anti-path-traversal validation, managed `checkpoint_id` + anti-SSRF signed `lora_url` minting) and wire optional `checkpoint_id` through `backend/app/api/rest.py`, `backend/app/synthesis/service.py`, `backend/app/synthesis/deck_batch.py`, `backend/app/synthesis/providers/router.py` (dedicated `127.0.0.1:7735` VoxCPM Bearer route), and `backend/app/mcp/server.py` (zero Base64 audio) — artifact: backend/app/synthesis/lora_binding.py, backend/app/api/rest.py, backend/app/synthesis/providers/router.py, backend/app/mcp/server.py

## 6. Phase 2B — Frontend Training Control Panel & Playground A/B UI (`A43`)

- [x] 6.1 Add typed API client functions for training submission, SSE progress, cancellation, checkpoint listing/activation, and `checkpoint_id` synthesis parameter — artifact: frontend/src/lib/types.ts, frontend/src/lib/api.ts
- [x] 6.2 Implement `TrainingPanel.tsx` (`開始 LoRA 訓練`, provider/engine selector, live SSE loss/step bar, checkpoint version table with `啟用`/`刪除`) and add Zero-Shot vs LoRA A/B selector to `PlaygroundDrawer.tsx` — artifact: frontend/src/components/TrainingPanel.tsx, frontend/src/components/PlaygroundDrawer.tsx

## 7. Phase 2B — Verification, E2E & Release Readiness

- [x] 7.1 Author `backend/tests/test_training_workflow.py` covering `TV-04`, `TV-05`, `TV-06`, `TV-07`, `TV-08`, `TV-09` (consent gate, active-job lock, MockTrainingProvider full lifecycle, checkpoint activate/rollback, `indeterminate` timeout, engine mismatch fail-fast, REST & `/mcp` LoRA synthesis with zero Base64, and `llmserver` `DELETE /train/jobs/{id}` / `allow_evict_pinned` / `409` mutex / anti-SSRF `lora_url` contract assertions) — artifact: backend/tests/test_training_workflow.py
- [x] 7.2 Run full `python3 scripts/verify_release.py` (`ok: true`, zero regressions), validate real-phone CDP layout (`390x844`, `headerH <= 64px`), and execute live A/B synthesis verification after operator approves `dockerlab` deploy — artifact: scripts/verify_release.py
