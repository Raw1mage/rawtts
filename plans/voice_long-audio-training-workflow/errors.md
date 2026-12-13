# Errors: RawTTS Long-Audio Voice Training Workflow

## Outcome Codomain

Every functional module declares the complete 5-class outcome codomain (`ok`, `failed`, `not-run`, `empty`, `indeterminate`). Asynchronous `CORPUS_PREP` and `LORA_TRAIN` jobs emit monotonic `progress_seq` integers and ISO-8601 `updated_at` timestamps while `queued` or `running`, so callers never confuse absent, empty, failed, or indeterminate states.

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `A1:corpus_pipeline` | `ok` | ok | Long media decoded via `ffmpeg`, sliced via CPU `silero-vad` into 3–12s clips, QC-scored, and normalized to `-23 LUFS` | `backend/app/corpus/pipeline.py:CorpusPrepFacade.run_import` |
| `A1:corpus_pipeline` | `failed` | failed | Upload exceeded size/duration bounds, codec unsupported, `ffmpeg` exited non-zero, or scratch I/O failed | `backend/app/corpus/importer.py:LongAudioImporter.extract_tracks` |
| `A1:corpus_pipeline` | `not-run` | not-run | Rejected at preflight due to missing auth, unknown `voice_id`, or MIME/size violation before decoding | `backend/app/corpus/router.py:upload_long_audio` |
| `A1:corpus_pipeline` | `empty` | empty | Media decoded cleanly, but `silero-vad` found 0 valid speech segments (`CORPUS_NO_SPEECH_SEGMENTS`) | `backend/app/corpus/slicer.py:VadSpeechSlicer.slice_audio` |
| `A1:corpus_pipeline` | `n/a (local bounded ffmpeg + ONNX CPU)` | indeterminate | Local subprocess and ONNX VAD run with deterministic timeouts and settle cleanly | `n/a (local bounded ffmpeg + ONNX CPU)` |
| `A2:corpus_curation` | `ok` | ok | Clips transcribed with zh-TW `initial_prompt`, reviewed, and frozen into immutable `rawtts-corpus-v1` + multi-engine manifests | `backend/app/corpus/exporter.py:CorpusSnapshotExporter.freeze` |
| `A2:corpus_curation` | `failed` | failed | ASR provider failed, approved duration `< 60s`, empty transcript on approved clip, or snapshot write failed | `backend/app/corpus/exporter.py:CorpusSnapshotExporter.freeze` |
| `A2:corpus_curation` | `not-run` | not-run | Freeze rejected before manifest build because caller lacked auth or `voice_id` did not exist | `backend/app/corpus/router.py:create_corpus_snapshot` |
| `A2:corpus_curation` | `empty` | empty | Snapshot query or filter matched 0 approved clips (reported explicitly; freeze blocked with `CORPUS_INSUFFICIENT_DURATION`) | `backend/app/corpus/router.py:list_corpus_snapshots` |
| `A2:corpus_curation` | `indeterminate` | indeterminate | Optional external/cloud ASR worker timed out after dispatch with unknown remote state; caller reconciles before retry (local CPU `faster-whisper` settles deterministically) | `backend/app/corpus/asr.py:AsrRouter.transcribe_batch` |
| `A3:training_orchestrator` | `ok` | ok | Satellite finished VoxCPM LoRA training, artifact SHA-256 verified, and `llmserver` Snapshot+Restore restored `llamacpp_qwen3vl_8b` + `cosyvoice2` and pin states (or `dginfra` torn down) | `backend/app/training/service.py:TrainingFacade.run_job` |
| `A3:training_orchestrator` | `failed` | failed | Satellite returned CUDA OOM, NaN loss, non-zero exit, corrupt `safetensors`, or cancellation before completion | `backend/app/training/providers/router.py:TrainingRouter.poll_status` |
| `A3:training_orchestrator` | `not-run` | not-run | Rejected at preflight by consent gate (`CONSENT_MISSING`), active-job lock (`TRAINING_JOB_ALREADY_ACTIVE`), or unknown snapshot | `backend/app/training/service.py:TrainingFacade.submit_training` |
| `A3:training_orchestrator` | `n/a (training requires non-empty frozen snapshot)` | empty | Preflight rejects `< 60s` / 0-clip snapshots as `not-run` / `failed` before reaching satellite | `n/a (training requires non-empty frozen snapshot)` |
| `A3:training_orchestrator` | `indeterminate` | indeterminate | Satellite lost heartbeat or timed out past poll budget with unknown remote GPU/SU state; `progress_seq` frozen; never auto-retried | `backend/app/training/monitor.py:TrainingJobMonitor.reconcile` |
| `A4:checkpoint_serving` | `ok` | ok | Checkpoint persisted/activated and synthesis routed signed `lora_url` + `lora_sha256` cleanly over REST or `/mcp` (zero Base64) | `backend/app/synthesis/lora_binding.py:resolve_synthesis_checkpoint` |
| `A4:checkpoint_serving` | `failed` | failed | Checkpoint SHA-256 mismatch, engine incompatibility (`CHECKPOINT_ENGINE_MISMATCH`), or satellite failed to hot-load LoRA | `backend/app/synthesis/lora_binding.py:resolve_synthesis_checkpoint` |
| `A4:checkpoint_serving` | `not-run` | not-run | Request rejected by auth middleware or unknown `checkpoint_id` (`404`) prior to satellite call | `backend/app/training/checkpoints.py:CheckpointRegistryService.get_checkpoint` |
| `A4:checkpoint_serving` | `empty` | empty | `GET /api/voices/{id}/checkpoints` succeeded with `0` trained checkpoints | `backend/app/training/checkpoints.py:CheckpointRegistryService.list_checkpoints` |
| `A4:checkpoint_serving` | `indeterminate` | indeterminate | Propagated verbatim when underlying `http-worker` LoRA synthesis times out after dispatch | `backend/app/synthesis/providers/router.py:HttpWorkerProvider.synthesize` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `IMPORT_FORMAT_UNSUPPORTED` | Uploaded file MIME/extension or `ffprobe` codec is not supported audio/video | HTTP `422` JSON | Re-export as WAV, MP3, M4A, FLAC, or MP4 and re-upload |
| `IMPORT_TOO_LARGE` | Upload exceeds `RAWTTS_MAX_IMPORT_BYTES` (default `512 MB`) | HTTP `413` JSON | Extract audio-only WAV/M4A or split recording under 60 min |
| `IMPORT_TOO_SHORT` | Decoded media duration `< 30.0s` hard floor | HTTP `422` JSON | Upload 5–60 min recording (or use 8-prompt bank for short clips) |
| `IMPORT_TOO_LONG` | Decoded media duration `> 3600.0s` (60 min) hard cap | HTTP `422` JSON | Split source media into <= 60 min files and upload separately |
| `IMPORT_DECODE_FAILED` | `ffmpeg` failed to decode audio stream or timed out | HTTP `422` / Job `failed` | Verify media file is not corrupted and contains an audio track |
| `CORPUS_NO_SPEECH_SEGMENTS` | `silero-vad` detected 0 valid speech slices (`>= 2.5s`) | Job `empty` | Check input track volume/channel mapping and re-upload speech audio |
| `ASR_PROVIDER_UNAVAILABLE` | Configured RawTTS-side `AsrProvider` unreachable, missing model weights, or errored (`rawbase` hosts no ASR) | Job `failed` | Verify `faster-whisper` / `whisperx` weights or external ASR worker health; never silently mock |
| `CORPUS_INSUFFICIENT_DURATION` | Approved clips total `< 60.0s` when freezing a snapshot | HTTP `422` JSON | Approve more clips in Corpus Workbench or upload additional speech |
| `CORPUS_TRANSCRIPT_EMPTY` | One or more approved clips have blank transcripts during freeze | HTTP `422` JSON | Fill or reject clips with empty transcripts before freezing |
| `CONSENT_MISSING` | LoRA training submitted for a voice without verified spoken consent | HTTP `409` JSON | Complete spoken consent recording and verification before training |
| `TRAINING_JOB_ALREADY_ACTIVE` | Another `queued` or `running` `LORA_TRAIN` job exists for the same `voice_id` | HTTP `409` JSON | Wait for the active job to settle or cancel it before launching a new run |
| `TRAINING_GPU_BUSY` | Local `rawbase` RTX 3090 `/train/jobs` single in-flight mutex rejected a 2nd concurrent training job (`409 Conflict` `TRAIN_JOB_BUSY`) | HTTP `503` JSON | Retry after active training completes or select non-disruptive daytime `provider="dginfra-batch"` |
| `TRAINING_PINNED_EVICTION_REQUIRED` | Local `rawbase` 3090 training submitted without explicit `allow_evict_pinned: true` opt-in (`400 ALLOW_EVICT_PINNED_REQUIRED`; pauses `llamacpp_qwen3vl_8b` + `cosyvoice2`) | HTTP `409` JSON | Explicitly set `allow_evict_pinned: true` for off-peak 3090 training or select `provider="dginfra-batch"` |
| `TRAINING_CUDA_OOM` | Satellite `VoxCPM` training aborted due to GPU out-of-memory on 24GB 3090 | Job `failed` | Reduce `batch_size=1`, select `engine="voxcpm1.5"`, or run on `dginfra-batch` |
| `TRAINING_SU_BUDGET_EXCEEDED` | `dginfra-batch` preflight estimated or runtime SU exceeded configured cap | HTTP `402` / Job `failed` | Lower `max_steps` or raise `su_budget` with explicit operator approval |
| `TRAINING_INFERENCE_RESTORE_FAILED` | `llmserver` completed/aborted training (`DELETE /train/jobs/{id}`, error, or timeout) but failed Snapshot+Restore of `llamacpp_qwen3vl_8b` (`pinned: true`) + `cosyvoice2` | Job `failed` + Alert | Inspect `rawbase` GPU / `llmserver` health and restore pinned containers immediately before serving |
| `CHECKPOINT_NOT_FOUND` | Requested `checkpoint_id` does not exist or belongs to another tenant/voice | HTTP `404` JSON / MCP error | List valid checkpoints via `GET /api/voices/{id}/checkpoints` |
| `CHECKPOINT_CORRUPT` | Downloaded `safetensors` failed SHA-256 digest verification | Job `failed` | Re-fetch from satellite or re-run training; corrupt bytes are never activated |
| `CHECKPOINT_ENGINE_MISMATCH` | Synthesis requested an `engine` incompatible with the selected `checkpoint_id` | HTTP `422` JSON / MCP error | Select matching `engine` (`voxcpm2`/`voxcpm1.5`) or omit `checkpoint_id` for Zero-Shot |
| `LORA_URL_SECURITY_VIOLATION` | Cross-host `lora_url` violated host/scheme allowlist (anti-SSRF), size cap, or `checkpoint_id` path-traversal hygiene | HTTP `422` / `400` JSON | Use managed `checkpoint_id` (`^ckpt_[a-z0-9]{8,32}$`) or allowlisted RawTTS `BlobStore` signed URL |
| `PROVIDER_TIMEOUT_INDETERMINATE` | Remote training/ASR/synthesis satellite timed out with unknown remote compute state | HTTP `504` / Job `indeterminate` | Reconcile remote job state on `llmserver` (`GET /train/jobs/{id}`) / `dginfra` before any retry |
| `PROVIDER_BACKEND_UNSUPPORTED` | Selected provider/engine is not configured or `llmserver` Phase 2B `/train/jobs` + `:7735` `voxcpm` sidecar is not yet deployed | HTTP `501` JSON / MCP error | Switch to an enabled provider (`dginfra-batch` / `mock`) or complete `llmserver` Phase 2B rollout (Task `4.1`) |
