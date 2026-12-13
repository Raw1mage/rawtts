# Design: RawTTS Custom-Voice Singing Synthesis Workflow (Phase 3A & 3B)

## Context

RawTTS Phase 2A (`backend/app/corpus/`) and Phase 2B (`backend/app/training/`, `backend/app/synthesis/lora_binding.py`) established the Control-Plane / GPU-Satellite architecture over SQLite + `BlobStore`, monotonic SSE `progress_seq` streaming, `llmserver` `:8110` HTTP bridge, and `dginfra-batch` cloud GPU adapters.

Live `rawbase` RTX 3090 24GB (`24,576 MiB`) VRAM budget (authoritative `llmserver ★main` contract reply, `ses_e1828550cffet3TGECVheT49d6`, 2026-12-13):
- Baseline resident workloads + safety buffer: `llamacpp_qwen3vl_8b` (`7,500 MiB`, `:7734`, `pinned: true`) + `cosyvoice2` (`5,200 MiB`, `:7733`, currently `pinned: false` — MUST be upgraded to persistent `pin_on_start = true` before Phase 3A rollout) + `voxcpm` (`6,200 MiB`, `:7735`, `pinned: false`) + `1,536 MiB` WDDM safety buffer = **`4,140 MiB` free** (`10,340 MiB` free when `voxcpm` is unloaded).
- Because a merged separator+SVC container would exceed the `10,340 MiB` unpinned headroom, Phase 3A MUST split into **two independent `light_coexistent` sidecars** (`127.0.0.1:7736` `bs_roformer` ~2–4 GB VRAM; `127.0.0.1:7737` `soulx_singer` ~6–10 GB VRAM), and Phase 3B adds a third independent `light_coexistent` sidecar (`127.0.0.1:7738` `ace_step`, `coexist_group = "music"`, ~6–8 GB VRAM w/ offload). Heavy `ACE-Step-1.5` XL 4B (`~20 GB`) or future Phase 3C RVC training reuses exclusive `POST /train/jobs` (extending `src/llm-sidecar/src/train_jobs.rs`) or `dginfra-batch` cloud GPU.
- All Phase 3A/3B endpoints use async job submit/poll/download + `multipart/form-data` (`100 MiB` cap) behind `:8110` without holding `deploy/fish-speech/adapter/app.py`'s global TTS `gpu_lock`. Rollout remains gated on three mandatory `llmserver` Phase 3 governance upgrades (`pin_on_start = true`, non-active sidecar `inflight` tracking, and per-driver `idle_unload_secs`) plus RTX 3090 `Gate S1` and `Gate S2` hardware receipts.

## Goals / Non-Goals

### Goals
- Deliver **Phase 3A Zero-Shot AI Singing Cover** (`BS-RoFormer` + `SoulX-Singer-SVC` + `ffmpeg` `-14 LUFS` 48kHz remix) usable immediately with existing 10–30s RawTTS speech samples and 100% commercial-safe MIT / Apache-2.0 components.
- Deliver **Phase 3B Original Lyrics-to-Song + Custom Voice Swap** (`ACE-Step-1.5` MIT feeding Phase 3A's separation/SVC/remix pipeline) supporting both `base_only` and `voice_cloned` modes.
- Reuse RawTTS's existing `BlobStore` HMAC signing, `SSEEventBus`, `JobRepository`, `VoiceRepository`, Bearer auth, and zero-Base64 `/mcp` surface.
- Provide clean Phase 3C extension seams (`corpus_type: "speech" | "singing"`, `VoiceCheckpoint.engine="rvc-v2"`, `SingingProvider` protocol) so `IAHispano/Applio` fine-tuned singing models drop in later with zero refactor.

### Non-Goals
- No GPU VRAM allocation or PyTorch/ONNX singing inference inside the `dockerlab` Control Plane container (`ffmpeg` CPU remixing only).
- No GPL-3.0 / AGPL-3.0 / non-commercial weight dependencies (`seed-vc`, `so-vits-svc`, `SongGeneration/LeVo`, `YingMusic-Singer-Plus`, `ACE-Music-V1-Flash` weights).
- No Phase 3C RVC training UI or MIDI/DiffSinger piano-roll editor in this release.

## Architecture & Module Decomposition (Derived from `idef0.json`)

`idef0.json` is the single code map SSOT (4 top-level activities `A1`–`A4`, 12 leaf modules, strictly acyclic dependency graph):

| Activity | Module Path | Role & LOC Budget | Responsibility |
|---|---|---|---|
| `A1` | `backend/app/singing/cover_service.py` | Facade (`<= 350` LOC) | `SingingCoverFacade`: orchestrates async `SINGING_COVER` validation, separation, alignment, SVC, remix, and SSE updates |
| `A11` | `backend/app/singing/validator.py` | Leaf (`<= 250` LOC) | `SingingRequestValidator`: MIME/size/duration checks, 10–30s voice sample (`VOICE_REFERENCE_MISSING`) / Phase 3C checkpoint resolution |
| `A12` | `backend/app/singing/providers/separator.py` | Leaf (`<= 350` LOC) | `VocalSeparatorProvider`, non-fallback `SeparatorRouter`, `LlmserverSeparatorProvider` (`:8110 /singing/separate/*` -> `:7736` `bs_roformer`, async multipart `<= 100 MiB`), `MockSeparatorProvider` |
| `A13` | `backend/app/singing/pitch_align.py` | Leaf (`<= 250` LOC) | `VocalPitchAligner`: vocal activity gate (`< -55 dBFS` -> `empty`), auto/manual semitone alignment (`-12..+12`), `$XDG_CACHE_HOME/scratch/rawtts-singing/` staging |
| `A2` | `backend/app/singing/svc_router.py` | Facade (`<= 350` LOC) | `SingingConversionFacade` & `SingingProviderRouter`: routes singing voice conversion across providers with zero silent fallback |
| `A21` | `backend/app/singing/providers/svc.py` | Leaf (`<= 400` LOC) | `SingingProvider` protocol, `SingingConversionRequest`, `MockSingingProvider`, Phase 3C `rvc-v2` dispatch hook (`501 SINGING_ENGINE_NOT_IMPLEMENTED` until 3C) |
| `A22` | `backend/app/singing/providers/soulx_client.py` | Leaf (`<= 350` LOC) | `LlmserverSoulXSvcProvider`: async multipart (`<= 100 MiB`) HTTP client for `:8110 /singing/svc/*` -> `:7737` `soulx_singer`, `409 WORKLOAD_INFLIGHT` / VRAM busy / timeout taxonomy, 48kHz PCM verification |
| `A23` | `backend/app/singing/mixer.py` | Leaf (`<= 300` LOC) | `StemRemixMaster`: bounded `ffmpeg` filtergraph (`vocal_gain_db`, `instrumental_gain_db`, light glue, EBU R128 `-14 LUFS`, 48kHz stereo/mono WAV) |
| `A3` | `backend/app/singing/song_service.py` | Facade (`<= 350` LOC) | `SongGenerationFacade`: orchestrates async `SONG_GENERATE` jobs across `ACE-Step-1.5` and optional two-stage voice swap |
| `A31` | `backend/app/singing/lyrics.py` | Leaf (`<= 250` LOC) | `LyricsPromptValidator`: zh-TW/EN lyrics length & tag sanitizer (`[verse]`/`[chorus]`), style prompt & duration (`15..240s`) bounds |
| `A32` | `backend/app/singing/providers/composer.py` | Leaf (`<= 400` LOC) | `SongComposerProvider`, `ComposerRouter`, `LlmserverAceStepProvider` (`:8110 /acestep/*` -> `:7738` `ace_step` `2b-turbo`), `DginfraAceStepProvider` (`xl-4b` cloud / `/train/jobs`), `MockSongComposerProvider` |
| `A33` | `backend/app/singing/pipeline_bridge.py` | Leaf (`<= 250` LOC) | `SongVoiceSwapBridge`: routes `base_only` straight to settlement or feeds `base_song.wav` into `A12->A22->A23` under continuous `progress_seq` |
| `A4` | `backend/app/singing/router.py` | Facade (`<= 350` LOC) | `create_singing_router`: FastAPI REST routes for `singing-covers` and `song-generations` |
| `A41` | `backend/app/storage/singing_repo.py` | Leaf (`<= 350` LOC) | `SingingRepository` protocol & `SQLiteSingingRepository` WAL migrations (`singing_jobs`, `singing_artifacts`) + `BlobStore` SHA-256 persistence |
| `A42` | `backend/app/mcp/singing_tools.py` | Leaf (`<= 300` LOC) | `register_singing_mcp_tools`: zero-Base64 MCP tools (`tts_sing_cover`, `tts_compose_song`) returning signed URL envelopes |
| `A43` | `frontend/src/components/SingingStudioTab.tsx` | Leaf (`<= 550` LOC) | Utilitarian Singing Studio tab (`AI 翻唱` + `歌詞成曲`), stem mixer controls, SSE stage progress, A/B stem playback (`headerH <= 64px`, stealth UXBR) |

## Persistence Schema (SQLite + PostgreSQL-Portable)

Managed exclusively by `SQLiteSingingRepository` (`A41`) behind `SingingRepository` protocol (PostgreSQL swap via config without domain edits):

```sql
CREATE TABLE IF NOT EXISTS singing_jobs (
    singing_job_id      TEXT PRIMARY KEY,
    job_id              TEXT NOT NULL,
    tenant_id           TEXT NOT NULL,
    voice_id            TEXT NOT NULL,
    kind                TEXT NOT NULL, -- SINGING_COVER | SONG_GENERATE
    mode                TEXT NOT NULL, -- cover | voice_cloned | base_only
    provider            TEXT NOT NULL, -- http-worker | dginfra-batch | mock
    engine_chain_json   TEXT NOT NULL DEFAULT '[]',
    stage               TEXT NOT NULL DEFAULT 'queued',
    status              TEXT NOT NULL DEFAULT 'queued',
    progress_seq        INTEGER NOT NULL DEFAULT 0,
    pitch_shift_applied INTEGER,
    lyrics              TEXT,
    style_prompt        TEXT,
    params_json         TEXT NOT NULL DEFAULT '{}',
    error_code          TEXT,
    error_message       TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_singing_jobs_tenant_voice
    ON singing_jobs (tenant_id, voice_id, created_at DESC);

CREATE TABLE IF NOT EXISTS singing_artifacts (
    artifact_id         TEXT PRIMARY KEY,
    singing_job_id      TEXT NOT NULL,
    tenant_id           TEXT NOT NULL,
    role                TEXT NOT NULL, -- source_song | base_song | raw_vocals | instrumental | converted_vocals | mix
    blob_key            TEXT NOT NULL,
    sha256              TEXT NOT NULL,
    size_bytes          INTEGER NOT NULL,
    sample_rate         INTEGER NOT NULL,
    channels            INTEGER NOT NULL,
    duration_sec        REAL NOT NULL,
    lufs_integrated     REAL,
    created_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_singing_artifacts_job
    ON singing_artifacts (singing_job_id, role);
```

**Phase 3C Forward-Compatibility Columns (Additive Migration Hook)**:
- `long_audio_imports.corpus_type TEXT NOT NULL DEFAULT 'speech'` and `corpus_snapshots.corpus_type TEXT NOT NULL DEFAULT 'speech'` (values `"speech" | "singing"`).
- `voice_checkpoints.engine` enum extensible to `"rvc-v2"` without breaking existing `"voxcpm2"` / `"voxcpm1.5"` rows.

## `BlobStore` Key Layout

All singing artifacts are immutable, tenant-scoped keys signed via existing `BlobStore.sign_download_url()`:

```text
singing/{tenant_id}/{voice_id}/{singing_job_id}/source.{ext}
singing/{tenant_id}/{voice_id}/{singing_job_id}/base_song.wav
singing/{tenant_id}/{voice_id}/{singing_job_id}/raw_vocals.wav
singing/{tenant_id}/{voice_id}/{singing_job_id}/instrumental.wav
singing/{tenant_id}/{voice_id}/{singing_job_id}/converted_vocals.wav
singing/{tenant_id}/{voice_id}/{singing_job_id}/mix.wav
```

## Cross-Repo Satellite Contract (`llmserver` `:8110` Bridge — Locked 2026-12-13)

Reconciled against authoritative read-only contract reply from `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`, 2026-12-13):

### 1. Split Sidecar Topology & Reserved Ports
Phase 3A MUST split into **two independent `light_coexistent` sidecars** (never merged) so each stage fits cleanly inside the `10,340 MiB` free window after unloading unpinned `voxcpm` (`:7735`):

| Driver ID | Phase | Local Sidecar Port | Scheduler Class / Group | Est. VRAM | `:8110` Bridge Routes (Async Job API) |
|---|---|---|---|---|---|
| `bs_roformer` | 3A | `127.0.0.1:7736` | `light_coexistent` | ~2–4 GB | `GET /singing/separate/health`, `POST /singing/separate/jobs`, `GET /singing/separate/jobs/{id}`, `GET /singing/separate/jobs/{id}/result` |
| `soulx_singer` | 3A | `127.0.0.1:7737` | `light_coexistent` | ~6–10 GB | `GET /singing/svc/health`, `POST /singing/svc/jobs`, `GET /singing/svc/jobs/{id}`, `GET /singing/svc/jobs/{id}/result` |
| `ace_step` | 3B | `127.0.0.1:7738` | `light_coexistent` (`coexist_group = "music"`) | ~6–8 GB (2B Turbo w/ offload) | `GET /acestep/health`, `POST /acestep/release_task`, `POST /acestep/query_result`, `GET /acestep/v1/audio` |

- **Model Weights Path**: `$HOME/.local/share/llmserver/models/<ModelName>` mounted read-only (`:ro`) into each sidecar container.
- **Payloads**:
  - `bs_roformer` (`:7736`): `multipart/form-data` audio upload (`<= 100 MiB`) -> async job -> dry `vocals.wav` + `instrumental.wav` (48kHz/44.1kHz PCM) + VRAM telemetry.
  - `soulx_singer` (`:7737`): `multipart/form-data` (`<= 100 MiB`) dry source vocal WAV + `10–30s` RawTTS voice reference WAV + `auto_shift` / `pitch_shift` (`-12..+12`) -> async job -> 48kHz converted vocal WAV.
  - `ace_step` (`:7738`): native async API mapping (`release_task` -> `query_result` -> `v1/audio`) for `lyrics`, `style_prompt`, `duration_sec`, `seed`, `composer_tier` -> 48kHz stereo `base_song.wav`.

### 2. Three Mandatory `llmserver` Phase 3 Governance Upgrades (Phase 3A Prerequisites)
Before deploying `:7736`/`:7737`/`:7738` singing sidecars on `rawbase`, `llmserver` MUST land three governance upgrades:
1. **Persistent `pin_on_start = true` in `config/llmserver.toml`**: Live `cosyvoice2` (`:7733`) is currently `pinned: false` and `pinned_drivers` is in-memory only (`src/llm-sidecar/src/main.rs:146,1423`). Adding persistent `pin_on_start = true` for `llamacpp_qwen3vl_8b` (`:7734`) and `cosyvoice2` (`:7733`) guarantees singing sidecars may only evict unpinned `voxcpm` (`:7735`) or idle singing sidecars and NEVER evict `Qwen3-VL-8B` or `cosyvoice2`.
2. **Non-active sidecar `inflight` tracking**: Extend `:7735`+ sidecars and the `:8110` adapter to report in-flight request counts so `gpu_control.rs` returns `409 WORKLOAD_INFLIGHT` instead of evicting an actively synthesizing `voxcpm` or singing container.
3. **Per-driver `idle_unload_secs` & `last_activity_by_driver` in `idle_sweeper`**: Auto-unload idle unpinned `light_coexistent` sidecars (`bs_roformer`, `soulx_singer`, `ace_step`, `voxcpm`) to reclaim RTX 3090 VRAM deterministically.

### 3. Transport, Upload Cap, Lock Avoidance, Heavy Jobs & Auth
- **Async Job + `multipart/form-data` (`100 MiB` cap)**: All Phase 3A/3B audio uploads use `multipart/form-data` with an explicit `100 MiB` cap (zero JSON Base64 `+33%` bloat) and async submit/poll/download (`30–60s` per-call proxy timeout on `:8110`). Singing/music bridge handlers MUST NEVER acquire `deploy/fish-speech/adapter/app.py`'s global TTS `gpu_lock` across 30–180s inference runs.
- **Heavy XL / Phase 3C RVC Training Reuse**: `ACE-Step-1.5` XL 4B and future Phase 3C RVC v2 training reuse `POST /train/jobs` (extending `src/llm-sidecar/src/train_jobs.rs` `model_family` allowlist and `runner_commands: HashMap<String, String>`), or `dginfra-batch` cloud GPU.
- **Auth Boundaries**: `/train/jobs*` and `/control/*` preserve `control_auth` Bearer passthrough; `/singing/*` and `/acestep/*` match `/voxcpm/*` LAN isolation (optional future `RAWTTS_API_TOKEN` remains strictly separate from `control_auth`).
- **Mandatory RTX 3090 24GB Hardware Smoke Gates**:
  - **`Gate S1` (Phase 3A)**: After the 3 governance upgrades land, verify peak VRAM & latency of split `:7736` (`bs_roformer`) and `:7737` (`soulx_singer`, `--fp16`) on RTX 3090 while confirming `llamacpp_qwen3vl_8b` (`:7734`) + `cosyvoice2` (`:7733`) stay pinned (`ready: true`) and active `voxcpm` (`:7735`) returns `409 WORKLOAD_INFLIGHT` instead of being evicted.
  - **`Gate S2` (Phase 3B)**: Verify peak VRAM & latency of `:7738` (`ace_step`, `2b-turbo` w/ offload + `0.6B` LM) on RTX 3090, `idle_unload_secs` reclamation, and clean sequential handoff into `Gate S1` (`:7736` -> `:7737`) voice swap.

## REST, SSE & MCP API Contracts

### REST Endpoints (`backend/app/singing/router.py`, Bearer-Protected)
- `POST /api/voices/{voice_id}/singing-covers` (multipart: `file`, `sample_id?`, `checkpoint_id?`, `pitch_shift_mode=auto|manual`, `semi_tone_shift=0`, `vocal_gain_db=0`, `instrumental_gain_db=0`, `provider?`) -> `202 Accepted { singing_job_id, job_id, voice_id, mode: "cover", stage: "queued", status: "queued", progress_seq: 0 }`
- `GET /api/voices/{voice_id}/singing-covers` -> `200 { voice_id, outcome: "ok" | "empty", jobs: [...] }`
- `POST /api/voices/{voice_id}/song-generations` (JSON `SongGenerationRequest`) -> `202 Accepted { singing_job_id, job_id, voice_id, mode, stage: "queued", status: "queued", progress_seq: 0 }`
- `GET /api/voices/{voice_id}/song-generations` -> `200 { voice_id, outcome: "ok" | "empty", jobs: [...] }`
- `GET /api/singing-jobs/{singing_job_id}` -> `200 SingingSignedResultEnvelope` (includes freshly minted signed `mix_url`, `vocals_url`, `instrumental_url`, `base_song_url`, `sha256`, `sample_rate`, `duration_sec`)
- SSE stream: reuses existing `GET /api/jobs/{job_id}/events` (proxied through `deploy/nginx.conf` with `proxy_buffering off` and `3600s` read timeout).

### MCP Tools (`backend/app/mcp/singing_tools.py`, Zero Base64)
- `tts_sing_cover(voice_id, source_audio_url, pitch_shift_mode="auto", semi_tone_shift=0, vocal_gain_db=0.0, instrumental_gain_db=0.0, sample_id=None, provider=None, tenant_id=None)` -> awaits bounded completion (or returns `singing_job_id` + `job_id` + signed stem URLs upon settlement; anti-SSRF allowlist check on `source_audio_url`; zero Base64).
- `tts_compose_song(voice_id, lyrics, style_prompt, duration_sec=90, mode="voice_cloned", composer_tier="2b-turbo", pitch_shift_mode="auto", semi_tone_shift=0, sample_id=None, provider=None, tenant_id=None)` -> returns `SingingSignedResultEnvelope` with signed `/blobs/{token}` URLs (`mix_url`, `vocals_url`, `instrumental_url`, `base_song_url`, `sha256`, `sample_rate`, `duration_sec`; zero Base64).

## Decisions

- **DD-1 (Commercial-Safe Open Stack Selection)**: Standardize on `nomadkaraoke/python-audio-separator` (`BS-RoFormer`, MIT), `Soul-AILab/SoulX-Singer` (`SoulX-Singer-SVC`, Apache-2.0 code + weights), and `ACE-Music/ACE-Step-1.5` (MIT). Reject `seed-vc` (GPL-3.0, archived), `so-vits-svc` (AGPL-3.0, archived), `SongGeneration` (404/non-commercial), `YingMusic-Singer-Plus` (Stable Audio Open VAE terms), and `ACE-Music-V1-Flash` (custom Community License weights).
- **DD-2 (Two-Stage Architecture Over End-to-End Voice Cloning in Song Generators)**: Current open full-song generators (`ACE-Step-1.5`, `YuE2`, `HeartMuLa`) excel at arrangement and musicality but only loosely follow reference audio timbre. Piping `ACE-Step-1.5` output through `BS-RoFormer` -> `SoulX-Singer-SVC` -> `ffmpeg` remix guarantees strict custom-voice identity fidelity and reuses 100% of Phase 3A's pipeline.
- **DD-3 (Zero-Training MVP Before Phase 3C Fine-Tuning)**: Ship Zero-Shot SVC (`SoulX-Singer-SVC`) first so users with existing RawTTS speech recordings can sing immediately without preparing a singing dataset; defer `IAHispano/Applio` (RVC v2, MIT) fine-tuning to Phase 3C behind the `SingingProvider` / `checkpoint_id` hook.
- **DD-4 (Control-Plane CPU Mixing Only, Zero Control-Plane GPU)**: Keep `ffmpeg` stem remix and EBU R128 `-14 LUFS` mastering in the lean `dockerlab` backend container (already has `ffmpeg 7.1.6` from Phase 2A), while offloading all PyTorch/CUDA models (`BS-RoFormer`, `SoulX-Singer-SVC`, `ACE-Step-1.5`) strictly to GPU satellites.
- **DD-5 (Non-Evicting Interactive VRAM Lease & `llmserver` Governance Prerequisites)**: Interactive singing requests MUST NOT evict `llamacpp_qwen3vl_8b` (`:7734`) or `cosyvoice2` (`:7733`). Per the locked `llmserver` contract (2026-12-13), `llmserver` MUST implement persistent `pin_on_start = true` in `config/llmserver.toml` (replacing in-memory-only `pinned_drivers`), non-active sidecar `inflight` tracking (`409 WORKLOAD_INFLIGHT` from `gpu_control.rs`), and per-driver `idle_unload_secs` / `last_activity_by_driver` in `idle_sweeper` before Phase 3A rollout. Heavy `xl-4b` composition or future Phase 3C RVC training reuses `POST /train/jobs` (extending `src/llm-sidecar/src/train_jobs.rs` `model_family` allowlist & `runner_commands`) or `dginfra-batch` cloud GPU.
- **DD-6 (Async Job + SSE Over Synchronous Outer-Proxy Calls)**: Live Phase 2B deployment showed that cold model leases can exceed the outer `cms.thesmart.cc` reverse-proxy read timeout (`504`). All singing cover and song generation endpoints therefore return `202 Accepted` immediately and stream stage progress over SSE (`/api/jobs/{job_id}/events`), eliminating outer-proxy 504s completely.
- **DD-7 (Split `light_coexistent` Sidecars & Async Multipart Transport Without Global TTS `gpu_lock`)**: Split Phase 3A into `:7736` (`bs_roformer`, ~2–4 GB) and `:7737` (`soulx_singer`, ~6–10 GB) alongside Phase 3B `:7738` (`ace_step`, `coexist_group = "music"`, ~6–8 GB) so every active singing stage stays within the `10,340 MiB` free window after unloading idle `voxcpm` (`:7735`). All `:8110` bridge routes use `multipart/form-data` (`100 MiB` cap, zero JSON Base64 bloat) and async job submit/poll/download (`30–60s` proxy timeout), NEVER holding `deploy/fish-speech/adapter/app.py`'s global TTS `gpu_lock` across 30–180s inference. `/singing/*` and `/acestep/*` use LAN isolation matching `/voxcpm/*`, while `/train/jobs*` and `/control/*` preserve `control_auth` Bearer passthrough.
- **DD-8 (Retire Mandatory Spoken-Consent Hard Gate — Operator Decision 2026-12-13)**: Remove `409 CONSENT_MISSING` hard blocking from `SingingRequestValidator` (`A11`) and `LyricsPromptValidator` (`A31`) to align with site-wide optional spoken consent (`AGENTS.md §3`). Voice existence (`404 VOICE_NOT_FOUND`), usable reference sample (`409 VOICE_REFERENCE_MISSING`), audio/lyrics/duration/pitch bounds, and Phase 3C `501 SINGING_ENGINE_NOT_IMPLEMENTED` guards remain strictly enforced; `ErrorCode.CONSENT_MISSING` stays defined in `backend/app/errors.py` for backward compatibility.

## Risks / Trade-offs

- **Speech-only prompt upper-register limits**: Zero-shot SVC from speech-only samples can sound thinner or slightly flat on extreme falsetto or wide vibrato compared to dry singing prompts. *Mitigation*: surface `--auto_shift` key matching by default, guide users in UI to optionally add a 15–30s dry singing sample, and provide Phase 3C RVC upgrade hook.
- **Two-stage remix cohesion**: Separating and re-mixing a newly composed song can slightly alter room reverb glue around the vocal pocket. *Mitigation*: apply subtle high-pass cleanup, matched RMS/LUFS normalization (`-14 LUFS`), and configurable vocal/instrumental gain sliders in `A23` + export standalone stems so power users can remix in a DAW.
- **RTX 3090 VRAM contention**: On the `24,576 MiB` RTX 3090 (`7,500 MiB` `llamacpp_qwen3vl_8b` + `5,200 MiB` `cosyvoice2` + `1,536 MiB` WDDM safety buffer), only `4,140 MiB` is free while `voxcpm` (`6,200 MiB`) is loaded and `10,340 MiB` is free when `voxcpm` is unloaded; `bs_roformer` (`:7736`), `soulx_singer` (`:7737`), `ace_step` (`:7738`), and `voxcpm` (`:7735`) cannot stay simultaneously resident. *Mitigation*: split `light_coexistent` sidecars, persistent `pin_on_start = true`, `inflight` `409 WORKLOAD_INFLIGHT` protection, `idle_unload_secs` reclamation, RTX 3090 `Gate S1`/`Gate S2` verification, and `dginfra-batch` overflow option.
- **Outer gateway & upload ceiling**: `deploy/nginx.conf` already supports `client_max_body_size 520m`, `proxy_read_timeout 600s`, and unbuffered SSE `/rawtts/api/jobs/*/events`, so `<= 100 MiB` song uploads and multi-minute async singing pipelines work out of the box without gateway changes.

## Critical Files

- `plans/voice_singing-synthesis/idef0.json` — Authoritative IDEF0 code map (`A0`, `A1`–`A4`, 16 activities, 49 arrows).
- `plans/voice_singing-synthesis/grafcet.json` — Authoritative 3-level runtime controller (`G0`, `G2`, `G3`).
- `backend/app/storage/singing_repo.py` — SQLite/PG-portable `SingingRepository` (`A41`).
- `backend/app/singing/{cover_service.py,validator.py,pitch_align.py,svc_router.py,mixer.py,song_service.py,lyrics.py,pipeline_bridge.py,router.py}` — Phase 3A & 3B singing orchestration package (`A1`–`A4`).
- `backend/app/singing/providers/{separator.py,svc.py,soulx_client.py,composer.py}` — Non-fallback GPU satellite and mock providers (`A12`, `A21`, `A22`, `A32`).
- `backend/app/mcp/singing_tools.py` — Zero-Base64 MCP tools (`A42`).
- `frontend/src/components/SingingStudioTab.tsx` — Utilitarian Singing Studio UI (`A43`).

## Code anchors

_(Code anchors will be appended via `producer.ts spec_add_code_anchor` as Phase 3A and Phase 3B implementation modules land.)_
- `backend/app/singing/cover_service.py:38` — `SingingCoverFacade` — A1 Phase 3A async SINGING_COVER orchestration facade with monotonic SSE job_progress
- `backend/app/singing/validator.py:110` — `SingingRequestValidator` — A11 MIME/100MiB/duration/pitch validation, spoken-consent gate, and Phase 3C 501 guard
- `backend/app/singing/providers/separator.py:227` — `SeparatorRouter` — A12 non-fallback VocalSeparatorProvider router, LlmserverSeparatorProvider (:7736), and MockSeparatorProvider
- `backend/app/singing/pitch_align.py:142` — `VocalPitchAligner` — A13 -55 dBFS pure-instrumental empty gate, pitch shift alignment, and 0700 XDG scratch staging
- `backend/app/singing/svc_router.py:70` — `SingingConversionFacade` — A2 SingingConversionFacade and non-fallback SingingProviderRouter
- `backend/app/singing/providers/svc.py:76` — `MockSingingProvider` — A21 SingingProvider protocol, MockSingingProvider, and Phase 3C rvc-v2 501 guard
- `backend/app/singing/providers/soulx_client.py:65` — `LlmserverSoulXSvcProvider` — A22 async multipart HTTP client for :8110 /singing/svc/* (:7737 soulx_singer)
- `backend/app/singing/mixer.py:58` — `StemRemixMaster` — A23 bounded real ffmpeg vocal/instrumental gain mix and -14 LUFS 48kHz WAV mastering
- `backend/app/singing/router.py:50` — `create_singing_router` — A4 Bearer-protected REST routes for singing-covers, song-generations, and singing-jobs signed envelopes
- `backend/app/storage/singing_repo.py:132` — `SQLiteSingingRepository` — A41 SQLite WAL SingingRepository with Phase 3C corpus_type migration hook
- `backend/app/mcp/singing_tools.py:109` — `register_singing_mcp_tools` — A42 zero-Base64 MCP tts_sing_cover and tts_compose_song tools with anti-SSRF source_audio_url validation
- `backend/app/singing/lyrics.py:87` — `LyricsPromptValidator` — A31 zh-TW/EN lyrics, style prompt, duration, mode policy, spoken-consent gate, and Phase 3C 501 validator
- `backend/app/singing/providers/composer.py:361` — `ComposerRouter` — A32 non-fallback SongComposerProvider router, LlmserverAceStepProvider (:8110 /acestep/*), DginfraAceStepProvider (501 unconfigured), and MockSongComposerProvider
- `backend/app/singing/pipeline_bridge.py:33` — `SongVoiceSwapBridge` — A33 SongVoiceSwapBridge handling base_only fast settlement and voice_cloned two-stage bridge into A12->A13->A22->A23
- `backend/app/singing/song_service.py:36` — `SongGenerationFacade` — A3 Phase 3B async SONG_GENERATE orchestration facade with monotonic SSE job_progress and 0700 XDG scratch cleanup
