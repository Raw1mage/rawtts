# Observability: RawTTS Long-Audio Voice Training Workflow

## Events

All corpus and training modules emit structured JSON logs to `stdout` carrying `ts`, `level`, `event`, `request_id`, `tenant_id`, `voice_id`, `job_id`, and `progress_seq`. Bearer tokens, HMAC signing keys, ModaOne/S3 credentials, raw audio bytes, and full transcripts (beyond length/hash) are never logged.

| Event Name | Source Module | Fields | Purpose |
| --- | --- | --- | --- |
| `corpus.import.accepted` | `backend/app/corpus/router.py` | `import_id`, `job_id`, `voice_id`, `mime_type`, `size_bytes` | Track long-audio upload intake |
| `corpus.import.extracted` | `backend/app/corpus/importer.py` | `import_id`, `duration_sec`, `extract_ms`, `outcome`, `error_code` | Monitor `ffmpeg` decode latency and failure rate |
| `corpus.vad.sliced` | `backend/app/corpus/slicer.py` | `import_id`, `total_clips`, `auto_approved`, `needs_review`, `rejected`, `vad_ms` | Audit Silero VAD slicing yield and SNR/clipping rejection ratio |
| `corpus.asr.completed` | `backend/app/corpus/asr.py` | `import_id`, `asr_provider`, `clip_count`, `low_conf_count`, `asr_ms`, `outcome` | Monitor ASR throughput and low-confidence downgrade rate |
| `corpus.snapshot.frozen` | `backend/app/corpus/exporter.py` | `snapshot_id`, `voice_id`, `clip_count`, `total_duration_sec`, `manifest_sha256` | Audit immutable training dataset creation |
| `training.job.submitted` | `backend/app/training/service.py` | `job_id`, `voice_id`, `snapshot_id`, `provider`, `engine`, `max_steps`, `lora_r`, `allow_evict_pinned`, `max_duration_secs` | Audit consent-verified LoRA training launches and explicit pinned-eviction opt-in |
| `training.job.progress` | `backend/app/training/monitor.py` | `job_id`, `progress_seq`, `stage`, `epoch`, `step`, `total_steps`, `loss`, `val_loss`, `vram_peak_mb` | Drive SSE UI progress and diagnose convergence / VRAM headroom |
| `training.job.settled` | `backend/app/training/service.py` | `job_id`, `provider`, `engine`, `outcome`, `error_code`, `train_duration_sec`, `inference_restored`, `pinned_restored` | Verify terminal outcome and deterministic Snapshot+Restore of `llamacpp_qwen3vl_8b` + `cosyvoice2` |
| `training.dginfra.lifecycle` | `backend/app/training/providers/dginfra.py` | `job_id`, `container_id`, `action` (`preflight`/`launch`/`heartbeat`/`teardown`/`reconcile`), `su_used`, `su_budget` | Enforce `dginfra-discipline` SU budget and zero orphan cloud containers |
| `checkpoint.registered` | `backend/app/training/checkpoints.py` | `checkpoint_id`, `voice_id`, `engine`, `artifact_size_bytes`, `artifact_sha256` | Track immutable LoRA weight registration |
| `checkpoint.activated` | `backend/app/training/checkpoints.py` | `checkpoint_id`, `previous_checkpoint_id`, `voice_id` | Audit checkpoint promotion and rollback |
| `synthesis.lora.bound` | `backend/app/synthesis/lora_binding.py` | `job_id`, `voice_id`, `checkpoint_id`, `engine`, `surface` (`rest`/`mcp`) | Track Zero-Shot vs LoRA A/B synthesis adoption |

## Metrics

Exposed via `GET /metrics` and summarized in `GET /health`:

- **`rawtts_corpus_import_duration_seconds{stage}`**: Histogram for `ffmpeg_extract`, `silero_vad`, `qc_normalize`, and `asr_transcribe`.
- **`rawtts_corpus_clips_total{review_status}`**: Counter tracking `auto_approved`, `needs_review`, `approved`, and `rejected` slices.
- **`rawtts_training_jobs_total{provider, engine, outcome}`**: Counter covering `ok`, `failed`, `not-run`, and `indeterminate` training jobs.
- **`rawtts_training_duration_seconds{provider, engine}`**: Histogram of end-to-end LoRA fine-tuning wall-clock times.
- **`rawtts_training_vram_peak_mb{engine}`**: Gauge of last observed peak GPU VRAM (used to validate RTX 3090 24GB training peak and `<= 8,500–9,000 MiB` 3-way coexistence cap on `127.0.0.1:7735` within `10,340 MiB` live free headroom).
- **`rawtts_training_inference_restore_failures_total`**: Alerting counter (target `0`) whenever `llmserver` reports `inference_restored=false` or `pinned_restored=false` after a local 3090 training slot (`llamacpp_qwen3vl_8b` + `cosyvoice2`).
- **`rawtts_synthesis_mode_total{mode, engine}`**: Counter comparing `zero_shot` vs `lora` synthesis invocations across REST and `/mcp`.
