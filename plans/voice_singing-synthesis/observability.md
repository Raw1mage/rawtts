# Observability & Telemetry Plan — RawTTS Custom-Voice Singing Synthesis (Phase 3A & 3B)

## 1. Structured Job Lifecycle Logging

Every singing job (`SINGING_COVER`, `SONG_GENERATE`) emits single-line structured JSON logs keyed by `tenant_id`, `voice_id`, `singing_job_id`, `job_id`, `kind`, `mode`, `provider`, `stage`, `progress_seq`, `outcome`, and `elapsed_ms`. Raw audio bytes, bearer tokens, and signed URL HMAC tokens are NEVER logged.

## 2. Monotonic SSE Progress Contract

Singing jobs reuse RawTTS's existing `SSEEventBus` (`/api/jobs/{job_id}/events` and `/api/events`) with strictly monotonic `progress_seq` (`0, 1, 2, ...`):

| Job Kind | Stage Sequence (`stage`) | Progress Hints (`pct`) |
|---|---|---|
| `SINGING_COVER` (Phase 3A) | `queued` -> `separating` -> `aligning` -> `converting` -> `mixing` -> `settled` | `0 -> 20 -> 35 -> 75 -> 92 -> 100` |
| `SONG_GENERATE` (`mode="base_only"`) | `queued` -> `composing` -> `settled` | `0 -> 60 -> 100` |
| `SONG_GENERATE` (`mode="voice_cloned"`) | `queued` -> `composing` -> `separating` -> `aligning` -> `converting` -> `mixing` -> `settled` | `0 -> 35 -> 50 -> 60 -> 82 -> 94 -> 100` |

Terminal SSE event payload always includes `{ job_id, singing_job_id, kind, mode, stage: "settled", status, outcome, progress_seq, error_code, mix_url, vocals_url, instrumental_url, base_song_url }`.

## 3. Satellite Health & VRAM Coexistence Metrics

- Extend `/health` (non-throwing diagnostic block) with optional `singing_health` snapshot sourced from `llmserver` `:8110` split sidecar health endpoints (`GET /singing/separate/health` -> `:7736`, `GET /singing/svc/health` -> `:7737`, `GET /acestep/health` -> `:7738`):
  - `separator_ready`: `bool` (`bs_roformer`, `127.0.0.1:7736`)
  - `svc_ready`: `bool` (`soulx_singer`, `127.0.0.1:7737`)
  - `composer_ready`: `bool` (`ace_step`, `127.0.0.1:7738`, `coexist_group = "music"`)
  - `vram_allocated_mb` / `vram_free_mb` reported by GPU satellite (`24,576 MiB` total; `10,340 MiB` free window when unpinned `voxcpm` `:7735` is unloaded)
  - `active_lease`: `"idle" | "voxcpm" | "bs_roformer" | "soulx_singer" | "ace_step"`
  - `pinned_drivers`: expected `["llamacpp_qwen3vl_8b", "cosyvoice2"]` via persistent `pin_on_start = true`
  - `inflight_by_driver`: per-sidecar in-flight counts (`:7735`–`:7738`) backing `409 WORKLOAD_INFLIGHT` eviction protection
- Control Plane never crashes `/health` if a singing satellite is unreachable; it reports `ready: false` + exact error detail.

## 4. Audio Quality & Artifact Integrity Telemetry

- Every persisted `SingingArtifact` records:
  - `sha256` (verified against bytes written to `BlobStore`)
  - `sample_rate` (`48000` Hz for mastered `mix` / `converted_vocals`)
  - `channels` (`1` or `2`), `duration_sec`, `size_bytes`
  - `lufs_integrated` (target `-14.0 LUFS ± 1.5 LU` for final `mix.wav`)
- Stage latency counters logged per job: `compose_ms`, `separate_ms`, `align_ms`, `svc_ms`, `mix_ms`, `total_ms`.

## 5. Alerting & Failure Signals

- Trigger operator warning / BR investigation when:
  - Any `SINGING_UPSTREAM_TIMEOUT` (`indeterminate`) occurs (prevents stuck GPU lease leaks).
  - `SINGING_GPU_BUSY` (including `409 WORKLOAD_INFLIGHT`) rate exceeds 3 consecutive requests (indicates VRAM lease deadlock or missing `idle_unload_secs` reclamation in `idle_sweeper`).
  - `mix.wav` SHA-256 verification fails or `ffmpeg` exits non-zero.
  - Any `llamacpp_qwen3vl_8b` or `cosyvoice2` health probe drops to `ready: false` during an interactive singing job (violates non-eviction invariant).
