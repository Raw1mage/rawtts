# Design: RawTTS Long-Audio Voice Training Workflow (Phase 2A & 2B)

## Context

RawTTS currently operates a verified Phase 1 Control Plane (Next.js Web Studio + FastAPI + Streamable-HTTP FastMCP on `dockerlab`) backed by `SQLite + LocalFS` (behind swappable `Repository` and `BlobStore` protocols) and a live `http-worker` GPU satellite (`192.168.100.10:8110`, governed by `llmserver` on `rawbase` RTX 3090 24GB) serving `CosyVoice 2` (default) and `Fish Speech 1.5` (backup).

Existing Phase 2 hooks already present in the codebase:
- `backend/app/models.py`: `VoiceProfile` carries `phase2_training_job_id` and `phase2_lora_artifact_key`; `VoiceSample` stores segmented clip metrics (`duration_sec`, `sample_rate`, `snr_db`, `lufs`, `peak_dbfs`, `sha256`); `SynthesisJob` (`L153-L170`) already models `JobKind.LORA_TRAIN`, `ProviderName`, monotonic `progress_seq`, and `error_code`/`error_message`.
- `backend/app/voices/ingest.py` (`L22-L27`): Deterministic audio QC gates (`MIN_SAMPLE_RATE=16000`, `CLIPPING_THRESHOLD=0.99`, `MIN_SNR_DB=18.0`, `TARGET_LUFS=-23.0`).
- `backend/app/voices/router.py` (`L303-L322`): `GET /api/voices/{voice_id}/corpus-manifest` already exports `schema_version: "rawtts-corpus-v1"`.
- `backend/app/synthesis/providers/router.py` (`L59-L77`, `L360-L476`): `InferenceProvider` + `InferenceRouter` already isolate GPU compute across `mock`, `http-worker`, `dginfra-batch`, and `vgpumcp-slot` and pass `quality_params` including `engine`.

This design derives 1:1 from `idef0.json` (`A1`–`A4`) and `grafcet.json` (`G0`, `G1`, `G3`) to deliver an engine-agnostic long-audio corpus curation pipeline (Phase 2A) and pluggable `OpenBMB/VoxCPM` LoRA training + checkpoint A/B serving (Phase 2B).

## Goals / Non-Goals

**Goals**

- Decouple **Layer A (Corpus Curation)** from **Layer B (Training Engine)** so every curated 5–60 min voice corpus is reusable across `VoxCPM2/v1.5`, `CosyVoice 2/3`, `GPT-SoVITS`, or future engines.
- Keep **zero GPU VRAM** inside the RawTTS Control Plane (`ffmpeg` + CPU ONNX `silero-vad` + `AudioIngestService` run on CPU; ASR and LoRA training run via pluggable providers).
- Maintain strict **1:1 IDEF0 module boundaries** (`<= 500` LOC facades, `<= 1000` LOC leaves) and **SQLite -> PostgreSQL / LocalFS -> S3** storage portability.
- Provide full **fail-loud 5-class outcomes** (`ok`, `failed`, `not-run`, `empty`, `indeterminate`), spoken-consent enforcement, single-GPU time-sharing safety on `rawbase` RTX 3090, and ModaOne `dginfra-batch` cloud overflow parity.

**Non-Goals**

- Mutating `llmserver`, `dginfra-cli`, or `vgpumcp` repositories directly from `rawtts`.
- Running `Emilia2-Pipe` (4+ venvs + vLLM) inside the RawTTS backend container.
- Supporting `fishaudio/fish-speech` training (disqualified by Hosted Service license restriction, removed training code on `main`, and Traditional Chinese Cantonese bias).
- Auto-retrying `indeterminate` remote GPU jobs without explicit reconciliation.

## Architecture & Module Decomposition (Derived from `idef0.json`)

Every functional leaf in `idef0.json` maps 1:1 to a bounded code module:

| IDEF0 Node | Module Path | Role & LOC Budget | Primary Responsibility |
| --- | --- | --- | --- |
| `A1` | `backend/app/corpus/pipeline.py` | Facade (`<= 300` LOC) | Orchestrates async `CORPUS_PREP` job lifecycle, SSE progress emission, and scratch cleanup under `$XDG_CACHE_HOME/scratch/rawtts-corpus/` |
| `A11` | `backend/app/corpus/importer.py` | Leaf (`<= 450` LOC) | Validates upload MIME/size/duration, writes raw media to `BlobStore`, invokes bounded `ffmpeg` to emit mono 48kHz master + 16kHz analysis WAV |
| `A12` | `backend/app/corpus/slicer.py` | Leaf (`<= 450` LOC) | Runs CPU ONNX `silero-vad` on 16kHz track, merges/splits speech intervals into 3–12s natural pause boundaries, extracts sample-accurate 48kHz slices |
| `A13` | `backend/app/corpus/qc.py` | Leaf (`<= 350` LOC) | Reuses `AudioIngestService` metrics/normalization (`-23 LUFS`, `SNR >= 18 dB`, clipping, `SHA-256`) and classifies `auto_approved` / `needs_review` / `rejected` |
| `A2` | `backend/app/corpus/router.py` | Facade (`<= 400` LOC) | FastAPI REST/SSE routes for long-audio imports, clip review/edit, bulk approval, and snapshot freeze |
| `A21` | `backend/app/corpus/asr.py` | Leaf (`<= 500` LOC) | `AsrProvider` protocol + `AsrRouter` (`faster-whisper` zh-TW `initial_prompt`, optional `whisperx`, `mock`; `rawbase` has zero ASR drivers) |
| `A22` | `frontend/src/components/CorpusWorkbenchTab.tsx` | Leaf (`<= 600` LOC) | Utilitarian minimalist Web Studio corpus import progress, clip review table, Range audio preview, transcript edit, bulk approve, freeze bar |
| `A23` | `backend/app/corpus/exporter.py` | Leaf (`<= 450` LOC) | Freezes immutable `rawtts-corpus-v1` manifest in `BlobStore` and emits `voxcpm_train.jsonl`/`voxcpm_val.jsonl`, `cosyvoice_kaldi/*`, and `gptsovits.list` |
| `A3` | `backend/app/training/service.py` | Facade (`<= 350` LOC) | Enforces spoken consent + single active training job per voice, dispatches via `TrainingRouter`, coordinates checkpoint registration |
| `A31` | `backend/app/training/router.py` | Leaf (`<= 350` LOC) | FastAPI REST/SSE routes for training job submission, status, cancel, and checkpoint CRUD/activate |
| `A32` | `backend/app/training/providers/router.py` | Facade (`<= 450` LOC) | `TrainingProvider` protocol + non-fallback `TrainingRouter` + `MockTrainingProvider` (leaves: `llmserver.py`, `dginfra.py` each `<= 450` LOC) |
| `A33` | `backend/app/training/monitor.py` | Leaf (`<= 400` LOC) | Monotonic `progress_seq` updates, heartbeat timeout -> `indeterminate` classification, OOM/error taxonomy, SSE fan-out |
| `A4` | `backend/app/training/checkpoints.py` | Facade (`<= 350` LOC) | `CheckpointRegistryService`: validates `safetensors` SHA-256, stores in `BlobStore`, manages atomic activate/rollback/delete syncing `VoiceProfile.phase2_lora_artifact_key` |
| `A41` | `backend/app/storage/training_repo.py` | Leaf (`<= 600` LOC) | `TrainingRepository` protocol + `SQLiteTrainingRepository` (PG-portable SQL) for `long_audio_imports`, `corpus_snapshots`, `voice_checkpoints`, and `voice_samples` curation columns |
| `A42` | `backend/app/synthesis/lora_binding.py` | Leaf (`<= 300` LOC) | Resolves optional `checkpoint_id` (or `"active"`), checks tenant/voice/engine compatibility, mints signed `lora_url` + `lora_sha256` for REST, `HttpWorkerProvider`, and `/mcp` |
| `A43` | `frontend/src/components/TrainingPanel.tsx` | Leaf (`<= 550` LOC) | Utilitarian training launcher, SSE loss/step monitor, checkpoint version switcher, and `PlaygroundDrawer.tsx` Zero-Shot vs LoRA A/B toggle |

## Persistence Schema (SQLite + PostgreSQL-Portable)

All new tables use standard ANSI SQL types (`TEXT`, `INTEGER`, `REAL`) behind `TrainingRepository` and additive idempotent `ALTER TABLE` / `CREATE TABLE IF NOT EXISTS` migrations so existing Phase 1 and 8-prompt bank rows remain untouched:

1. **`long_audio_imports`**:
   - `import_id TEXT PRIMARY KEY`, `tenant_id TEXT NOT NULL`, `voice_id TEXT NOT NULL`, `job_id TEXT NOT NULL`, `filename TEXT NOT NULL`, `mime_type TEXT NOT NULL`, `raw_blob_key TEXT NOT NULL`, `master_wav_key TEXT`, `duration_sec REAL`, `total_clips INTEGER DEFAULT 0`, `approved_clips INTEGER DEFAULT 0`, `rejected_clips INTEGER DEFAULT 0`, `status TEXT NOT NULL` (`queued|running|ok|failed|empty|indeterminate`), `error_code TEXT`, `error_message TEXT`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`.
2. **`voice_samples` additive columns** (nullable defaults preserving backward compatibility with `PROMPT_SET_V1` rows):
   - `source_import_id TEXT` (null for guided 8-prompt / direct uploads)
   - `review_status TEXT NOT NULL DEFAULT 'approved'` (`auto_approved|needs_review|approved|rejected`)
   - `asr_confidence REAL`
   - `start_ms INTEGER`, `end_ms INTEGER`
   - `speaker_label TEXT` (optional WhisperX diarization cluster)
3. **`corpus_snapshots`**:
   - `snapshot_id TEXT PRIMARY KEY`, `tenant_id TEXT NOT NULL`, `voice_id TEXT NOT NULL`, `schema_version TEXT NOT NULL DEFAULT 'rawtts-corpus-v1'`, `clip_count INTEGER NOT NULL`, `total_duration_sec REAL NOT NULL`, `manifest_blob_key TEXT NOT NULL`, `manifest_sha256 TEXT NOT NULL`, `exporters_json TEXT NOT NULL` (`{ "voxcpm_jsonl": "...", "cosyvoice_kaldi": "...", "gptsovits_list": "..." }`), `status TEXT NOT NULL DEFAULT 'READY'`, `created_at TEXT NOT NULL`.
4. **`voice_checkpoints`**:
   - `checkpoint_id TEXT PRIMARY KEY`, `tenant_id TEXT NOT NULL`, `voice_id TEXT NOT NULL`, `job_id TEXT NOT NULL`, `snapshot_id TEXT NOT NULL`, `engine TEXT NOT NULL` (`voxcpm2|voxcpm1.5`), `base_model_id TEXT NOT NULL`, `artifact_key TEXT NOT NULL`, `artifact_sha256 TEXT NOT NULL`, `artifact_size_bytes INTEGER NOT NULL`, `metrics_json TEXT NOT NULL`, `is_active INTEGER NOT NULL DEFAULT 0`, `created_at TEXT NOT NULL`.

## `BlobStore` Key Layout

```text
voices/{voice_id}/
  raw_imports/{import_id}.{ext}                    # Original uploaded long media
  raw_imports/{import_id}_master_48k.wav           # Normalized mono master (optional retention TTL)
  samples/imp_{import_id}_{idx:04d}.wav            # 3-12s -23 LUFS sliced clips
  corpus_snapshots/{snapshot_id}/
    manifest.json                                  # Canonical rawtts-corpus-v1
    voxcpm_train.jsonl                             # OpenBMB/VoxCPM training manifest
    voxcpm_val.jsonl                               # Optional 10% holdout validation manifest
    cosyvoice_kaldi/{wav.scp,text,utt2spk,spk2utt} # Engine-agnostic CosyVoice export
    gptsovits.list                                 # Engine-agnostic GPT-SoVITS export
  checkpoints/{checkpoint_id}/
    lora_weights.safetensors                       # VoxCPM LM+DiT LoRA adapter
    lora_config.json                               # Base model, r=32, alpha=32 metadata
    train_metrics.json                             # Loss curve, steps, duration, SHA-256
```

## REST, SSE & MCP API Contracts

### Layer A (Corpus Curation)
- `POST /api/voices/{voice_id}/long-audio-imports` (`multipart/form-data`: `media_file`, optional `asr_provider`, `enable_diarization`, `min_clip_sec=3.0`, `max_clip_sec=12.0`) -> `202 { import_id, job_id, status, progress_seq }`
- `GET /api/voices/{voice_id}/long-audio-imports` -> `200 { imports: [...] }`
- `GET /api/voices/{voice_id}/samples` (extended query filters: `?review_status=...&source_import_id=...`) -> `200 { ... }`
- `PATCH /api/voices/{voice_id}/samples/{sample_id}` (`{ transcript?, review_status? }`) -> `200 { sample }`
- `POST /api/voices/{voice_id}/samples/bulk-review` (`{ sample_ids?, source_import_id?, min_snr_db?, min_asr_confidence?, target_status: "approved"|"rejected" }`) -> `200 { updated_count }`
- `POST /api/voices/{voice_id}/corpus-snapshots` (`{ include_prompt_bank?: bool, val_split_ratio?: 0.1 }`) -> `201 { snapshot, signed_urls }`
- `GET /api/voices/{voice_id}/corpus-snapshots` -> `200 { snapshots: [...] }`

### Layer B (Training & Checkpoints)
- `POST /api/voices/{voice_id}/training-jobs` (`{ snapshot_id, engine: "voxcpm2"|"voxcpm1.5", provider?: "http-worker"|"dginfra-batch"|"mock", allow_evict_pinned?: bool, hyperparams?: { lora_r=32, lora_alpha=32, max_steps=1000, learning_rate=1e-4, batch_size=2, grad_accum_steps=8, max_duration_secs=3600 } }`) -> `202 { job_id, voice_id, provider, engine, status, progress_seq }`
- `GET /api/voices/{voice_id}/training-jobs` & `GET /api/jobs/{job_id}/events` (existing SSE stream carrying `epoch`, `step`, `total_steps`, `loss`, `val_loss`, `stage`, `progress_seq`)
- `POST /api/voices/{voice_id}/training-jobs/{job_id}/cancel` (RawTTS Control Plane action; translates to `DELETE /train/jobs/{remote_job_id}` on `llmserver` or teardown on `dginfra-batch`) -> `200 { job_id, status }`
- `GET /api/voices/{voice_id}/checkpoints` -> `200 { checkpoints: [...], active_checkpoint_id }`
- `POST /api/voices/{voice_id}/checkpoints/{checkpoint_id}/activate` -> `200 { checkpoint, voice }`
- `DELETE /api/voices/{voice_id}/checkpoints/{checkpoint_id}` -> `200 { deleted: true, checkpoint_id }`

### Synthesis & MCP Binding
- `POST /api/synthesize`, `POST /api/synthesize/preview`, `POST /api/synthesize/deck`, and MCP tools `tts_synthesize_single` / `tts_synthesize_deck` accept optional `checkpoint_id: str | None` (`null` = Zero-Shot, `"active"` = voice's active LoRA, or explicit `ckpt_*`).
- `HttpWorkerProvider.synthesize()` routes `engine="voxcpm2"|"voxcpm1.5"` to the dedicated `voxcpm` sidecar Bearer route (`127.0.0.1:7735` behind Caddy/sidecar proxy, never `:7731`) and passes `checkpoint_id` (primary managed binding) plus optional HMAC-signed `lora_url` and `lora_sha256` ONLY when a checkpoint is resolved (100% backward compatible with existing `cosyvoice2` on `:7733` and `fish-speech` calls).

### Cross-Repo Satellite Contract (Agreed with `llmserver ★main`, 2026-12-13)
Authoritative boundaries confirmed via `[BRNS-ASK]` from `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, 2026-12-13; 0 code changes in `llmserver` yet — Phase 2B implementation will be dispatched to `llmserver ★main` via `[BRNS-DISPATCH]` only after operator approves this plan):
1. **No ASR on `rawbase`**: `config/llmserver.toml` and live `/control/profiles` contain **zero** Whisper/ASR drivers (`docs/guides/breeze-asr-api/` is only an external host guide). Layer A MUST run `faster-whisper` (CPU CTranslate2 `int8` or external cloud worker) / optional `whisperx` / `mock` independently on the RawTTS side.
2. **RTX 3090 Time-Sharing Training Control (`POST /train/jobs`, `GET /train/jobs/{id}`, `DELETE /train/jobs/{id}`)**:
   - **Legacy Lease Prohibition**: MUST NOT call existing `POST /control/lease` (no TTL, no auto-restore, hard-rejects `409 WORKLOAD_PINNED` against 24/7 `pinned: true` `llamacpp_qwen3vl_8b` used by `tubelooker`).
   - **Auth & Mutex**: All `/train/jobs*` endpoints require `Authorization: Bearer <control_token>` (`control_auth`). Single in-flight training mutex returns HTTP `409 Conflict` if a 2nd training job is submitted (RawTTS maps this to `TRAINING_GPU_BUSY` / HTTP `503`).
   - **Submit (`POST /train/jobs`)**: Accepts `{ job_id, engine: "voxcpm2"|"voxcpm1.5", corpus_manifest_url, train_jsonl_url, val_jsonl_url?, hyperparams, allow_evict_pinned: true, max_duration_secs, callback_url? }` (`allow_evict_pinned: true` and bounded `max_duration_secs` watchdog are REQUIRED; omission rejects fail-fast).
   - **Snapshot + Guaranteed Restore**: Sidecar snapshots running and `pinned` containers (`llamacpp_qwen3vl_8b` [`:7734`] + `cosyvoice2` [`:7733`]) before unpin/stop, launches the VoxCPM LoRA container, and unconditionally restores all snapshotted containers + pin state on success, failure, cancel, or timeout.
   - **Poll & Cancel**: `GET /train/jobs/{id}` returns `{ status, stage, step, total_steps, epoch, loss, val_loss, vram_peak_mb, error_code?, artifact_download_url?, artifact_sha256?, inference_restored: bool, pinned_restored: bool }`. Cancellation uses **`DELETE /train/jobs/{id}`** (NOT `POST .../cancel`), aborting the training container and triggering guaranteed Snapshot+Restore.
   - **Operational Disruption Window**: Because local 3090 training temporarily pauses `Qwen3-VL-8B` (`tubelooker`) and `cosyvoice2`, `dginfra-batch` MUST remain available as the non-disruptive daytime training provider.
3. **VoxCPM Dedicated Inference Sidecar (`127.0.0.1:7735`), Live VRAM Budget & LoRA Security**:
   - **Dedicated Route**: Reserved port **`127.0.0.1:7735`** (Docker `--rm --gpus all -p 127.0.0.1:7735:8080`), fronted by a dedicated sidecar/Caddy Bearer route; MUST NOT route through `:7731` single-active proxy (which would auto-evict `cosyvoice2`).
   - **Live RTX 3090 VRAM Budget (`GET /control/gpu`, `24,576 MiB` total)**: `12,700 MiB` managed (`llamacpp_qwen3vl_8b` `7,500 MiB` [`pinned: true`, `:7734`] + `cosyvoice2` `5,200 MiB` [`:7733`]) + `1,536 MiB` WSL2 WDDM safety buffer = **`10,340 MiB` free headroom**. 3-way coexistence ceiling for `voxcpm` (inference + hot-loaded LoRA peak) is **`<= 8,500–9,000 MiB`**; if exceeded in the smoke gate, configure time-sharing with `cosyvoice2`.
   - **Model Cache & Managed LoRA Storage**: Base model cache root at `$HOME/.local/share/llmserver/models/<ModelName>` (`/home/pkcs12/.local/share/llmserver/models/<ModelName>`, `:ro`). Primary LoRA hot-load binds by managed `checkpoint_id` under `$HOME/.local/share/llmserver/loras/voxcpm/<checkpoint_id>/` (`/home/pkcs12/.local/share/llmserver/loras/voxcpm/<checkpoint_id>/` + `sha256` manifest).
   - **Cross-Host `lora_url` Security Guardrails**: When `POST /synthesize` receives a cross-host `lora_url` for a checkpoint not yet cached locally, the sidecar MUST enforce (a) strict host/scheme allowlist (anti-SSRF), (b) maximum artifact size cap, (c) `lora_sha256` digest verification before load, and (d) strict path-traversal rejection (`checkpoint_id` validated against `^ckpt_[a-z0-9]{8,32}$`).

## Decisions

- **DD-1: Select `OpenBMB/VoxCPM` (`VoxCPM2` / `v1.5`) as Primary Phase 2B Training Framework** — Verified `44,033` stars, Apache-2.0 for both code and weights, official native LM+DiT LoRA (`r=32`, `safetensors`), native LoRA hot-load tests, and 48kHz output. Rejected `fishaudio/fish-speech` (Hosted Service license restriction, training code removed from `main`, zh-TW Cantonese bias), `QwenAudio/CosyVoice` as primary LoRA target (Full SFT only upstream; community LoRA showed WER regression), `GPT-SoVITS` (WebUI-driven training + separate stack), and `F5-TTS`/`Qwen3-TTS` (Full SFT only, heavy per-speaker storage).
- **DD-2: Strictly Decouple Layer A (Engine-Agnostic Corpus Curation) from Layer B (Training Engine)** — Investing in `ffmpeg` + CPU `silero-vad` + `AudioIngestService` QC + `faster-whisper` zh-TW ASR + immutable `rawtts-corpus-v1` snapshots with multi-engine exporters (`voxcpm_jsonl`, `cosyvoice_kaldi`, `gptsovits_list`) guarantees zero vendor lock-in and unlocks Phase 2A value immediately before `llmserver` finishes VoxCPM sidecar deployment.
- **DD-3: CPU-First Slicing (`silero-vad` ONNX) & Pluggable ASR (`faster-whisper` + optional `WhisperX`)** — Keeps Control Plane GPU-free and avoids multi-venv GPU bloat (`Emilia2-Pipe`). Uses Traditional Chinese `initial_prompt` in `faster-whisper` to prevent Simplified Chinese drift in `zh-TW` transcripts.
- **DD-4: Local `rawbase` RTX 3090 Time-Sharing via `llmserver` `/train/jobs` + `dginfra-batch` Daytime Overflow Parity** — Both live behind `TrainingProvider` with zero silent fallback. `llmserver` uses the agreed `/train/jobs` (`POST`/`GET`/`DELETE`, `control_auth` Bearer token, `409` mutex, `allow_evict_pinned: true`, `max_duration_secs` watchdog, Snapshot+Guaranteed Restore of `llamacpp_qwen3vl_8b` + `cosyvoice2` and pin states — never legacy `POST /control/lease`). Because local 3090 training temporarily pauses `Qwen3-VL-8B` (`tubelooker`) and `cosyvoice2`, `dginfra-batch` (with `dginfra-discipline` SU budget caps and deadman teardown) remains mandatory for non-disruptive daytime training or 2B-VRAM-heavy workloads.
- **DD-5: Mandatory RTX 3090 24GB VRAM Smoke Gate (3-Way Coexistence `<= 8,500–9,000 MiB` + Training Peak)** — Live `rawbase` RTX 3090 (`24,576 MiB`) has `10,340 MiB` free headroom after `llamacpp_qwen3vl_8b` (`7,500 MiB`, `pinned: true`, `:7734`), `cosyvoice2` (`5,200 MiB`, `:7733`), and `1,536 MiB` WSL2 WDDM buffer. Phase 2B gates production rollout on measured smoke runs on `127.0.0.1:7735` validating: (a) `voxcpm` inference + hot-loaded LoRA stays `<= 8,500–9,000 MiB` for 3-way coexistence (falling back to `cosyvoice2` time-sharing if exceeded), and (b) `VoxCPM2` 2B LoRA (`bs=2, accum=8, r=32`) fits 24GB cleanly (switching default to `VoxCPM1.5` or routing 2B training to `dginfra-batch` if tight) with verified Snapshot+Restore of pinned containers.
- **DD-6: Spoken-Consent Hard Gate & Non-Destructive Voice Lifecycle** — Training requires `consent_verified_at IS NOT NULL`. Starting a training job transitions `voice.status` to `TRAINING` while recording prior status so failed/cancelled runs restore `PREVIEW_READY` / `PUBLISHED` cleanly without breaking existing Zero-Shot synthesis.
- **DD-7: Versioned `voice_checkpoints` Table + Dedicated `:7735` Managed `checkpoint_id` & Anti-SSRF `lora_url` Hot-Loading** — Instead of overwriting a single blob key, every training run appends an immutable `VoiceCheckpoint` (verified by `SHA-256`). Activating a checkpoint atomically updates `VoiceProfile.phase2_lora_artifact_key`. VoxCPM synthesis routes to dedicated `127.0.0.1:7735` (never `:7731`), binding primarily by managed `checkpoint_id` (`loras/voxcpm/<checkpoint_id>/` + `sha256` manifest) and enforcing anti-SSRF host/scheme allowlist, size cap, SHA-256 verification, and path-traversal rejection on cross-host `lora_url` fetches, while enabling instant Zero-Shot vs LoRA A/B comparison across Web Playground and `/mcp`.
- **DD-8: Zero `/tmp` Usage for Corpus Scratch Files** — Intermediate `ffmpeg` tracks and temporary slice buffers live exclusively in `$XDG_CACHE_HOME/scratch/rawtts-corpus/{import_id}/` (`0700`) and are deterministically purged in a `finally` block.

## Risks / Trade-offs

- **RTX 3090 24GB VRAM Pressure on `VoxCPM2` (2B) Training & 3-Way Inference Coexistence** — *Mitigation*: Enforce mandatory smoke-test gate (`Task 4.1` / `Task 4.2`) checking both `<= 8,500–9,000 MiB` 3-way coexistence cap on `127.0.0.1:7735` (within `10,340 MiB` free headroom; falling back to `cosyvoice2` time-sharing if exceeded) and training peak (`batch_size=1` + gradient checkpointing + `VoxCPM1.5` fallback option), while keeping `DginfraBatchTrainingProvider` ready for cloud GPU training.
- **`Qwen3-VL-8B` (`tubelooker`) & `cosyvoice2` Disruption Window During Local 3090 Training** — *Mitigation*: Require explicit `allow_evict_pinned: true` + `max_duration_secs` watchdog on `POST /train/jobs`, enforce single in-flight `409` mutex (mapped to `503 TRAINING_GPU_BUSY`), guarantee Snapshot+Restore of `llamacpp_qwen3vl_8b` (`pinned: true`, `:7734`) + `cosyvoice2` (`:7733`) on success/failure/`DELETE /train/jobs/{id}`/timeout, and mandate `provider="dginfra-batch"` for non-disruptive daytime training.
- **Cross-Repo Rollout Sequencing with `llmserver`** — *Mitigation*: Wire contract is already agreed with `llmserver ★main` (2026-12-13, recorded above); `llmserver` holds 0 code changes yet, so Phase 2B Task `4.1` dispatches `[BRNS-DISPATCH]` to `llmserver ★main` after operator approval and Task `5.2` gates live integration on that rollout + smoke receipt.
- **CPU `faster-whisper` Latency on 60-Minute Imports** — *Mitigation*: Because `rawbase` has zero Whisper/ASR drivers, run `CORPUS_PREP` asynchronously on the RawTTS side with per-clip SSE progress, `int8` CTranslate2 quantization (`large-v3-turbo`), and an optional external/cloud GPU `AsrProvider` hook without assuming any `llmserver` ASR route.
- **Noisy Multi-Speaker Interviews Polluting Single-Speaker LoRA** — *Mitigation*: Hard SNR/clipping QC (`>= 18 dB`), optional `WhisperX` speaker diarization tagging, and mandatory human-visible Corpus Workbench review prior to `POST /corpus-snapshots` freeze.

## Critical Files

- `plans/voice_long-audio-training-workflow/idef0.json` — Authoritative 1:1 module map SSOT (`A0`, `A1`–`A4`, 16 activities, 53 arrows).
- `plans/voice_long-audio-training-workflow/grafcet.json` — Authoritative 3-level runtime controller (`G0`, `G1`, `G3`).
- `backend/app/models.py` — Existing `VoiceProfile`, `VoiceSample`, `JobKind`, `SynthesisJob` models extended with `JobKind.CORPUS_PREP` and curation/checkpoint models.
- `backend/app/voices/ingest.py` — Existing deterministic audio QC & `-23 LUFS` normalization reused by `A13`.
- `backend/app/storage/training_repo.py` — New SQLite/PG-portable repository for imports, snapshots, and checkpoints (`A41`).
- `backend/app/corpus/{pipeline.py,importer.py,slicer.py,qc.py,asr.py,exporter.py,router.py}` — Phase 2A corpus curation package (`A1`, `A2`).
- `backend/app/training/{service.py,router.py,monitor.py,checkpoints.py}` & `backend/app/training/providers/{router.py,llmserver.py,dginfra.py}` — Phase 2B training orchestration package (`A3`, `A4`).
- `backend/app/synthesis/{lora_binding.py,service.py,providers/router.py}` & `backend/app/mcp/server.py` — Synthesis & MCP LoRA binding (`A42`).
- `frontend/src/components/{CorpusWorkbenchTab.tsx,TrainingPanel.tsx,PlaygroundDrawer.tsx}` — Phase 2A & 2B Web Studio UI (`A22`, `A43`).

## Code anchors

- `backend/app/storage/training_repo.py` — `SQLiteTrainingRepository` — A41 TrainingRepository protocol & SQLite WAL migrations
- `backend/app/corpus/importer.py` — `LongAudioImporter` — A11 MIME/size/duration validation and bounded ffmpeg 48k/16k extraction
- `backend/app/corpus/slicer.py` — `VadSpeechSlicer` — A12 Pluggable CPU ONNX silero-vad pause-boundary 3-12s slicer
- `backend/app/corpus/qc.py` — `CorpusClipScorer` — A13 AudioIngestService -23 LUFS & SNR/clipping QC classifier
- `backend/app/corpus/asr.py` — `AsrRouter` — A21 RawTTS-side faster-whisper/whisperx/mock non-fallback ASR router
- `backend/app/corpus/exporter.py` — `CorpusSnapshotExporter` — A23 Immutable rawtts-corpus-v1 snapshot & multi-engine exporters
- `backend/app/corpus/pipeline.py` — `CorpusPrepFacade` — A1 Async CORPUS_PREP orchestrator with monotonic SSE progress
- `backend/app/corpus/router.py` — `create_corpus_router` — A2 Corpus REST/SSE curation and snapshot endpoints
- `frontend/src/components/CorpusWorkbenchTab.tsx:55` — `CorpusWorkbenchTab` — A22 Utilitarian minimalist corpus workbench tab with clip review table, Range preview, transcript edit, and bulk approval
- `frontend/src/components/CorpusImportPanel.tsx:52` — `CorpusImportPanel` — A22 Long-audio media import upload form and SSE stage progress monitor
- `frontend/src/components/CorpusSnapshotBar.tsx:34` — `CorpusSnapshotBar` — A22 Immutable rawtts-corpus-v1 snapshot freeze bar and version list
