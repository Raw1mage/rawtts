# Spec: RawTTS Long-Audio Voice Training Workflow (Phase 2A & 2B)

## Purpose

This specification defines the normative behavioral, data, interface, safety, and acceptance contracts for RawTTS's two-layer Long-Audio Voice Training Workflow: **Phase 2A (Layer A — Engine-Agnostic Long-Audio Corpus Curation)** and **Phase 2B (Layer B — Pluggable `TrainingProvider`, `OpenBMB/VoxCPM` Native LoRA Fine-Tuning, Versioned Checkpoint Registry, and A/B Synthesis Serving)**. The Control Plane remains strictly GPU-VRAM-free and persistence-portable (`SQLite + LocalFS` swappable to `PostgreSQL + S3/R2/ModaOne S3`), while every asynchronous and satellite operation adheres to RawTTS's 5-class outcome codomain (`ok`, `failed`, `not-run`, `empty`, `indeterminate`) with zero silent fallbacks.

## Requirements

### Requirement: Long-Audio Media Import & Master Extraction (A11)

The system SHALL accept authenticated long-form voice uploads (5–60 minutes; `.wav`, `.mp3`, `.m4a`, `.flac`, `.mp4`, `.mov`) per `voice_id`, enforce configured file-size and duration bounds before decoding, store the raw artifact in `BlobStore` under `voices/{voice_id}/raw_imports/{import_id}.{ext}`, and asynchronously decode a mono `48000 Hz` 16-bit PCM master WAV plus a mono `16000 Hz` 16-bit PCM analysis WAV via bounded `ffmpeg` subprocess execution under an async `JobKind.CORPUS_PREP` job.

#### Scenario: Valid 20-minute lecture MP4 upload

- **WHEN** an authenticated operator uploads a 20-minute `lecture.mp4` (`180 MB`, within default `512 MB` cap) to `POST /api/voices/{voice_id}/long-audio-imports`
- **THEN** the API returns HTTP `202 Accepted` with `{ import_id, job_id, status: "queued", progress_seq: 0 }`, stores the raw blob in `BlobStore`, and the background `CORPUS_PREP` worker emits SSE progress events as `ffmpeg` extracts the 48kHz master and 16kHz analysis tracks.

#### Scenario: Out-of-range duration or unsupported container rejected fail-fast

- **WHEN** an upload has unsupported MIME/codec, exceeds `RAWTTS_MAX_IMPORT_BYTES` (default `512 MB`), or decodes to duration `< 30s` (configurable minimum; default warning `< 300s`, hard floor `30s`) or `> 3600s` (60 min)
- **THEN** the system rejects or fails the import with typed error `IMPORT_FORMAT_UNSUPPORTED`, `IMPORT_TOO_LARGE`, `IMPORT_TOO_SHORT`, or `IMPORT_TOO_LONG` (`HTTP 413` / `422`), leaves existing voice samples untouched, and cleans up scratch files under `$XDG_CACHE_HOME/scratch/rawtts-corpus/`.

### Requirement: CPU Silero-VAD Segmentation & Deterministic Clip Quality Control (A12, A13)

The system SHALL segment the 16kHz analysis track using CPU ONNX `silero-vad` (zero GPU dependency) at natural speech pause boundaries into clips of `3.0s` to `12.0s` (splitting overly long continuous utterances at internal local-minimum energy pauses and discarding `< 2.5s` fragments), extract corresponding sample-accurate slices from the 48kHz master WAV, and run each slice through RawTTS's existing `AudioIngestService` deterministic quality pipeline (`-23.0 LUFS` loudness normalization, `SNR >= 18.0 dB`, clipping guard `<= 5` consecutive samples `>= 0.99`, `SHA-256`).

Each persisted `voice_samples` clip SHALL be classified deterministically:
- `auto_approved`: `3.0s <= duration_sec <= 12.0s`, `snr_db >= 22.0`, zero clipping, non-silent active frame ratio `>= 0.45`.
- `needs_review`: passes hard ingest floor (`18.0 <= snr_db < 22.0`, or duration near bounds `2.5–3.0s` / `12.0–15.0s`, or low ASR confidence `< 0.75`).
- `rejected`: fails hard floor (`snr_db < 18.0`, clipped, or pure silence) — retained with `review_status = "rejected"` and reason metadata so operators can audit rejection ratios without polluting training snapshots.

#### Scenario: Clean 20-minute speech yields normalized clips and zero-speech file yields empty outcome

- **WHEN** `silero-vad` processes a 20-minute lecture track with clean audio
- **THEN** the pipeline stores normalized 48kHz PCM WAV slices under `voices/{voice_id}/samples/imp_{import_id}_{idx:04d}.wav`, records `source_import_id`, `start_ms`, `end_ms`, `snr_db`, `lufs`, `peak_dbfs`, `sha256`, and `review_status` in `voice_samples`, and advances `progress_seq` monotonically.
- **WHEN** an uploaded file contains only silence or non-speech noise (0 valid speech segments detected)
- **THEN** the `CORPUS_PREP` job settles cleanly with outcome `empty` (`error_code: "CORPUS_NO_SPEECH_SEGMENTS"`), never reporting `ok` with zero clips.

### Requirement: Pluggable Traditional Chinese / ZH-EN ASR Transcription (A21)

The system SHALL route all non-rejected clips (`auto_approved`, `needs_review`) through a pluggable `AsrProvider` protocol running independently on the RawTTS side (confirmed via `llmserver ★main` on 2026-12-13: `rawbase` has **zero** Whisper/ASR drivers in `config/llmserver.toml` or `/control/profiles`; `docs/guides/breeze-asr-api/` is only an external host guide):
1. `faster-whisper` (`large-v3-turbo` / `large-v3`, CTranslate2 CPU `int8` or external GPU/cloud worker) configured with Traditional Chinese Taiwanese Mandarin `initial_prompt` (preserving `zh-TW` orthography and English technical acronyms).
2. `whisperx` (optional RawTTS-side adapter enabling wav2vec2 alignment and speaker diarization for multi-speaker interviews/podcasts; selects dominant speaker cluster or tags `speaker_label` for operator filtering).
3. `mock` (deterministic offline test adapter returning predictable transcripts and confidence scores).

Any clip with `asr_confidence < 0.75` or empty transcript SHALL be automatically downgraded from `auto_approved` to `needs_review`.

#### Scenario: Taiwanese Mandarin and English acronym transcription

- **WHEN** `AsrRouter` transcribes a clip speaking "這套 RawTTS 系統支援 API 串接" using `faster-whisper` with `zh-TW` `initial_prompt`
- **THEN** the draft transcript preserves Traditional Chinese characters and English tokens (`RawTTS`, `API`), stores `asr_confidence` in `[0.0, 1.0]`, and downgrades clips below `0.75` to `needs_review`.

#### Scenario: Unconfigured or unreachable ASR provider fails loud

- **WHEN** the selected `AsrProvider` is unavailable or times out
- **THEN** the system fails loud with `ASR_PROVIDER_UNAVAILABLE` or `PROVIDER_TIMEOUT_INDETERMINATE` and NEVER silently substitutes `mock` transcripts.

### Requirement: Utilitarian Minimalist Web Studio Corpus Workbench (A22)

The Web Studio frontend SHALL provide a **Corpus Workbench** (`語料審閱工作台`, `CorpusWorkbenchTab.tsx`) adhering strictly to `frontend-design` and `AGENTS.md §3`:
- Mobile header chrome `<= 64px`, zero horizontal overflow at `390x844`, lazy event-driven SSE updates (zero tight polling loops), stealth `data-visibility="paired-only"` UXBR preserved.
- Operator-facing Traditional Chinese copy:
  - Upload card: `長語音語料匯入` (supports 5–60 分鐘 WAV/MP3/M4A/MP4, displays SSE stage progress: `擷取音軌` → `VAD 切段與音質檢查` → `繁中自動轉寫` → `待審閱`).
  - Compact clip review table: filter tabs (`全部` / `待審閱` / `已核准` / `已剔除`), inline `<audio>` playback (via HTTP `206` Range signed URL), inline editable Traditional Chinese transcript, SNR/duration/confidence badges, one-click `核准` / `剔除`, and `批次核准高信心片段` bulk action.
  - Freeze bar: displays total approved clip count & duration (highlighting recommended `>= 5 分鐘` target and hard `>= 60 秒` floor) with `凍結訓練語料` button.

#### Scenario: Operator edits transcript and bulk-approves clean clips

- **WHEN** an operator edits a clip's transcript via `PATCH /api/voices/{voice_id}/samples/{sample_id}` and clicks `批次核准高信心片段` (`POST /api/voices/{voice_id}/samples/bulk-review`)
- **THEN** the backend persists the edited transcript and updated `review_status = "approved"` atomically without re-uploading audio, and updates the workbench summary duration immediately.

### Requirement: Immutable Corpus Snapshot Freeze & Multi-Engine Export (A23)

The system SHALL provide `POST /api/voices/{voice_id}/corpus-snapshots` to freeze all currently approved clips (`review_status IN ("approved", "auto_approved")` plus optionally included 8-prompt bank recordings) into an immutable, versioned `CorpusSnapshot` persisted in `corpus_snapshots` and `BlobStore` under `voices/{voice_id}/corpus_snapshots/{snapshot_id}/`:
- Canonical `manifest.json` (`schema_version: "rawtts-corpus-v1"`, `snapshot_id`, `voice_id`, `clip_count`, `total_duration_sec`, `manifest_sha256`, per-clip `sample_id`, `audio_key`, `transcript`, `duration_sec`, `sample_rate`, `sha256`).
- Pluggable engine exporter manifests generated deterministically from the same frozen snapshot:
  1. `voxcpm_train.jsonl` (`{ "audio": "<relative_or_signed_path>", "text": "<zh-TW transcript>" }` matching `OpenBMB/VoxCPM` `examples/train_data_example.jsonl` + optional `voxcpm_val.jsonl` 90/10 split when `clip_count >= 20`).
  2. `cosyvoice_kaldi/` (`wav.scp`, `text`, `utt2spk`, `spk2utt`).
  3. `gptsovits.list` (`path|speaker|ZH|text`).
- Enforces hard minimum approved speech duration (`>= 60.0s`, configurable for tests) and non-empty transcripts on every included clip.

#### Scenario: Freezing an approved corpus snapshot produces verifiable multi-engine manifests

- **WHEN** an operator triggers `POST /api/voices/{voice_id}/corpus-snapshots` on a voice with 85 approved clips totaling `612.4s`
- **THEN** the system writes immutable `manifest.json`, `voxcpm_train.jsonl`, `voxcpm_val.jsonl`, `cosyvoice_kaldi/*`, and `gptsovits.list` to `BlobStore`, records `manifest_sha256`, and returns HTTP `201 Created` with the snapshot metadata and signed download URLs.

#### Scenario: Insufficient approved duration rejected fail-fast

- **WHEN** a snapshot freeze is requested with `< 60.0s` of approved audio (or any approved clip has an empty transcript)
- **THEN** the API returns HTTP `422 Unprocessable Entity` with `CORPUS_INSUFFICIENT_DURATION` or `CORPUS_TRANSCRIPT_EMPTY` and creates zero snapshot rows.

### Requirement: Consent-Gated Pluggable `TrainingProvider` Orchestration (A31, A32, A33)

The system SHALL implement a `TrainingProvider` protocol (`submit_training`, `poll_status`, `cancel`, `fetch_artifact`) and non-fallback `TrainingRouter` mirroring `InferenceRouter`, keeping zero GPU VRAM in the Control Plane:
1. **Consent & Concurrency Gate**: `POST /api/voices/{voice_id}/training-jobs` MUST verify:
   - Voice has verified spoken consent (`consent_verified_at IS NOT NULL` and `consent_audio_key IS NOT NULL`) — otherwise reject HTTP `409` `CONSENT_MISSING`.
   - Referenced `snapshot_id` exists, belongs to `voice_id`, and is `READY` — otherwise HTTP `404`/`422`.
   - No other `queued` or `running` `LORA_TRAIN` job exists for the same `voice_id` — otherwise HTTP `409` `TRAINING_JOB_ALREADY_ACTIVE`.
2. **Primary Target Engine (`OpenBMB/VoxCPM` Native LoRA)**:
   - Default config targets `VoxCPM2` (fallback option `VoxCPM1.5` selectable per request or via env if 24GB smoke gate dictates), LoRA `enable_lm=true`, `enable_dit=true`, `r=32`, `alpha=32`, `batch_size=2`, `grad_accum_steps=8`, bounded `max_steps` (default `1000`, hard cap `5000`), exporting `safetensors` adapter weights + `lora_config.json`.
3. **Satellite Adapters (No Silent Fallback)**:
   - `LlmserverTrainingProvider` (`provider="http-worker"`): Dispatches training to `llmserver` governing local `rawbase` RTX 3090 24GB via the agreed Phase 2B time-sharing contract (`POST /train/jobs`, `GET /train/jobs/{id}`, `DELETE /train/jobs/{id}` — NOT legacy `POST /control/lease` and NOT `POST .../cancel`), protected by `Authorization: Bearer <control_token>` (`control_auth`) with mandatory behavioral guarantees: (a) enforce single in-flight mutex (`409 Conflict` on a 2nd concurrent training submission), (b) require explicit `allow_evict_pinned: true` and bounded `max_duration_secs` watchdog (default `3600s`), (c) Snapshot + Guaranteed Restore of running and `pinned` containers (`llamacpp_qwen3vl_8b` [`:7734`, `tubelooker`] + `cosyvoice2` [`:7733`]) before unpin/stop and unconditionally restoring them plus pin state on success, failure, cancel (`DELETE /train/jobs/{id}`), or timeout, (d) fail-loud CUDA OOM classification (`TRAINING_CUDA_OOM`), and (e) stream/expose monotonic progress (`epoch`, `step`, `total_steps`, `loss`, `val_loss`, `vram_peak_mb`) and LoRA artifact metadata + SHA-256.
   - `DginfraBatchTrainingProvider` (`provider="dginfra-batch"`): Mandatory non-disruptive daytime training provider (avoids pausing `tubelooker`/`Qwen3-VL-8B` and `cosyvoice2` on `rawbase`). Stages `rawtts-corpus-v1` + `voxcpm_train.jsonl` to ModaOne S3, runs headless VoxCPM LoRA container under `dginfra-discipline` (explicit SU cap, S3 heartbeat, mandatory deadman teardown, orphan reconciliation), and downloads `safetensors` back to `BlobStore`.
   - `MockTrainingProvider` (`provider="mock"`): Deterministic in-memory/local runner emitting synthetic `safetensors` bytes + SHA-256 for CI and unit/integration tests.

#### Scenario: Training blocked without spoken consent

- **WHEN** a caller submits `POST /api/voices/{voice_id}/training-jobs` for a voice whose `consent_verified_at` is `null`
- **THEN** the API returns HTTP `409 Conflict` with `error_code: "CONSENT_MISSING"` and outcome `not-run`, dispatching nothing to any GPU satellite.

#### Scenario: Successful RTX 3090 time-shared VoxCPM LoRA run and automatic inference restore

- **WHEN** an authorized operator submits a `VoxCPM` LoRA training job on `http-worker` (`llmserver`) with a frozen `snapshot_id`
- **THEN** the Control Plane creates a `JobKind.LORA_TRAIN` job, transitions `voice.status` to `TRAINING`, streams SSE progress updates (`progress_seq` strictly increasing), downloads the verified `safetensors` adapter upon completion, registers a new `VoiceCheckpoint`, verifies `llmserver` restored inference readiness, and returns `voice.status` to `PREVIEW_READY` or `PUBLISHED` (preserving prior publish state).

#### Scenario: Satellite timeout produces indeterminate outcome without blind retry

- **WHEN** `TrainingJobMonitor` loses contact with `llmserver` or `dginfra-batch` past the heartbeat/poll timeout while remote GPU state is unknown
- **THEN** the job transitions to `status = "indeterminate"` (`error_code: "PROVIDER_TIMEOUT_INDETERMINATE"`) with frozen `progress_seq`, NEVER auto-retrying blindly until operator/reconciler confirms remote state.

### Requirement: Versioned Checkpoint Registry & Zero-Shot vs LoRA A/B Serving (A41, A42, A43)

The system SHALL maintain a versioned `voice_checkpoints` table and `CheckpointRegistryService`:
- Persists `checkpoint_id`, `voice_id`, `job_id`, `snapshot_id`, `engine` (`voxcpm2` | `voxcpm1.5`), `base_model_id`, `artifact_key`, `artifact_sha256`, `artifact_size_bytes`, `metrics_json` (`final_loss`, `val_loss`, `steps`, `lora_r`, `lora_alpha`, `train_duration_sec`), `is_active`, `created_at`.
- Supports `GET /api/voices/{voice_id}/checkpoints`, `POST /api/voices/{voice_id}/checkpoints/{checkpoint_id}/activate` (atomically updates `is_active` and `VoiceProfile.phase2_lora_artifact_key`), and `DELETE /api/voices/{voice_id}/checkpoints/{checkpoint_id}` (prevents silent dangling active pointer).
- Extends `SynthesizeBody`, `SynthesizeDeckBody`, `HttpWorkerProvider.synthesize()`, and Streamable-HTTP MCP tools (`tts_synthesize_single`, `tts_synthesize_deck`) with optional `checkpoint_id: str | None`:
  - When `checkpoint_id` is provided (or `"active"` resolves to `voice.phase2_lora_artifact_key`), `resolve_synthesis_checkpoint()` validates tenant/voice ownership, enforces strict `checkpoint_id` identifier hygiene (`^ckpt_[a-z0-9]{8,32}$`, anti-path-traversal), verifies engine compatibility (`voxcpm2` / `voxcpm1.5`), and routes to the dedicated `voxcpm` sidecar (`127.0.0.1:7735`, fronted by dedicated sidecar/Caddy Bearer route — NEVER `:7731` single-active proxy). Primary LoRA binding uses managed `checkpoint_id` (`$HOME/.local/share/llmserver/loras/voxcpm/<checkpoint_id>/` + `sha256` manifest); when cross-host `lora_url` fallback fetch is used, the worker MUST enforce host/scheme allowlist (anti-SSRF), size cap, `lora_sha256` verification, and strict path-traversal rejection.
  - When `checkpoint_id` is omitted or `"none"`, synthesis executes standard Zero-Shot reference-clip mode, enabling side-by-side A/B comparison in Playground (`Zero-Shot 參考音` vs `LoRA 微調權重`) and deterministic MCP automation without ever returning Base64 audio.

#### Scenario: Side-by-side Zero-Shot vs LoRA A/B synthesis over REST and MCP

- **WHEN** an operator or MCP client calls synthesis twice with the same text — once with `checkpoint_id: null` (CosyVoice 2 / VoxCPM Zero-Shot) and once with `checkpoint_id: "ckpt_..."` (`engine: "voxcpm2"`)
- **THEN** the LoRA call forwards the signed `lora_url` and `lora_sha256` to `http-worker`, stores the resulting 48kHz WAV in `BlobStore`, and returns `{ audio_url, srt_url, duration_sec, sample_rate, sha256, checkpoint_id }` with zero Base64 audio bytes.

#### Scenario: Engine mismatch with checkpoint rejected fail-fast

- **WHEN** a synthesis request specifies `engine: "cosyvoice2"` together with a `checkpoint_id` trained for `engine: "voxcpm2"`
- **THEN** the backend rejects the request with HTTP `422 Unprocessable Entity` (`CHECKPOINT_ENGINE_MISMATCH`), without silently dropping the LoRA or switching engines.

## Acceptance Checks

- [ ] **AC-1 (Phase 2A Pipeline Determinism)**: Automated `pytest` suite runs `POST /api/voices/{id}/long-audio-imports` on synthetic multi-segment WAV/MP4 fixtures through `ffmpeg` -> `silero-vad` -> `AudioIngestService` QC -> `MockAsrProvider` -> `POST /api/voices/{id}/corpus-snapshots`, verifying `3–12s` slice bounds, `-23 LUFS` normalization, `rawtts-corpus-v1` + `voxcpm_train.jsonl` + `cosyvoice_kaldi` + `gptsovits.list` export integrity, and `empty` outcome on pure-silence input (`TV-01`, `TV-02`, `TV-03`).
- [ ] **AC-2 (Phase 2A Frontend Workbench)**: Next.js standalone build succeeds; Corpus Workbench passes `390x844` mobile layout check (`overflowX === 0`, `headerH <= 64px`), SSE lazy updates, inline audio/transcript editing, and stealth `paired-only` UXBR visibility check.
- [ ] **AC-3 (Phase 2B Consent & Non-Fallback Gates)**: Automated `pytest` suite proves `CONSENT_MISSING` (`409`) blocks unconsented training, `TRAINING_JOB_ALREADY_ACTIVE` (`409`) enforces single active job per voice, `PROVIDER_TIMEOUT_INDETERMINATE` (`504`) never silently retries, and `CHECKPOINT_ENGINE_MISMATCH` (`422`) never silently drops LoRA (`TV-04`, `TV-05`, `TV-06`, `TV-07`).
- [ ] **AC-4 (Phase 2B Mock E2E & Checkpoint Lifecycle)**: Automated `pytest` suite proves full `snapshot -> MockTrainingProvider -> safetensors SHA-256 verify -> VoiceCheckpoint activate/rollback -> REST & /mcp synthesis with checkpoint_id -> signed lora_url forwarding` with zero inline Base64 audio (`TV-05`, `TV-08`).
- [ ] **AC-5 (Phase 2B `llmserver` Rollout & RTX 3090 VRAM Smoke Gate)**: After operator plan approval, `[BRNS-DISPATCH]` to `llmserver ★main` implements the agreed `/train/jobs` (`POST`/`GET`/`DELETE`, `control_auth`, `allow_evict_pinned`, `max_duration_secs`, Snapshot+Restore, `409` mutex) and dedicated `127.0.0.1:7735` `voxcpm` sidecar, then executes the RTX 3090 24GB smoke gate verifying (a) `voxcpm` inference + LoRA peak `<= 8,500–9,000 MiB` within live `10,340 MiB` headroom (or configuring `cosyvoice2` time-sharing if exceeded) and (b) single-speaker `VoxCPM2` (2B) LoRA training peak + deterministic `llamacpp_qwen3vl_8b`/`cosyvoice2` restore (selecting `VoxCPM1.5` or `dginfra-batch` if 24GB headroom is exceeded).
- [ ] **AC-6 (Modularization & Release Gate)**: Every new facade module is `<= 500` LOC, every leaf module is `<= 1000` LOC (1:1 with `idef0.json`), and `python3 scripts/verify_release.py` passes with `ok: true` and zero regressions across existing Phase 1 + prompt-bank tests.
