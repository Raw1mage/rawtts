# Specification: RawTTS Custom-Voice Singing Synthesis Workflow (Phase 3A & 3B)

## Purpose

Define the normative behavioral, security, audio-processing, API, SSE, and MCP contracts for RawTTS Phase 3A (Zero-Shot AI Singing Cover) and Phase 3B (Original Lyrics-to-Song with Two-Stage Custom Voice Swap), preserving zero GPU VRAM in the Control Plane, commercial-safe MIT/Apache-2.0 licensing, non-eviction of pinned `rawbase` RTX 3090 services, and forward extensibility for Phase 3C fine-tuned singing checkpoints.

## Requirements

### Requirement: Voice Reference Resolution & Preflight Validation (`A11`)

Before any custom-voice singing job (`JobKind.SINGING_COVER` or `JobKind.SONG_GENERATE` with `mode="voice_cloned"`) is persisted or dispatched to a GPU satellite, RawTTS MUST verify:
1. The target `voice_id` exists in `tenant_id` (fail fast with HTTP `404 VOICE_NOT_FOUND`, `outcome="not-run"`, zero GPU calls, zero DB job rows). Spoken consent is optional (`consent_verified_at=None` does NOT block singing).
2. The target voice has at least one usable reference audio sample (`10–30s` clean speech or dry singing WAV; fail fast with HTTP `409 VOICE_REFERENCE_MISSING`, `outcome="not-run"`, zero GPU calls, zero DB job rows).
3. If `checkpoint_id` is supplied, it matches `^ckpt_[a-z0-9]{8,32}$` and belongs to `(tenant_id, voice_id)`. In Phase 3A/3B, requesting an unimplemented Phase 3C engine (`rvc-v2`) MUST fail loudly with HTTP `501 SINGING_ENGINE_NOT_IMPLEMENTED`.

#### Scenario: Missing voice reference blocked before GPU dispatch; legacy unconsented voice with reference succeeds
- **Given** a voice lacking any usable reference audio sample (or a legacy voice with `consent_verified_at=None` and a valid reference audio sample)
- **When** a caller submits `POST /api/voices/{voice_id}/singing-covers`
- **Then** the missing-reference voice fails fast HTTP `409` with `error_code="VOICE_REFERENCE_MISSING"` and `outcome="not-run"` (zero `singing_jobs` rows, zero satellite calls), while the voice with valid reference audio proceeds without consent lockout even when `consent_verified_at=None`.

### Requirement: Phase 3A Song Ingestion, Stem Separation & Key Alignment (`A11`, `A12`, `A13`)

RawTTS MUST accept authorized reference song uploads (`audio/wav`, `audio/mpeg`, `audio/mp4`, `audio/x-m4a`, `audio/flac`, `audio/ogg`, `<= 100 MiB`, duration `<= 600s`), persist the immutable source audio to `BlobStore`, and execute stem separation through `VocalSeparatorProvider`:
1. `LlmserverSeparatorProvider` routes to `llmserver` `:8110` async `multipart/form-data` (`100 MiB` cap, zero JSON Base64 bloat, `30–60s` per-call proxy timeout, never holding global TTS `gpu_lock`) endpoints (`GET /singing/separate/health`, `POST /singing/separate/jobs`, `GET /singing/separate/jobs/{id}`, `GET /singing/separate/jobs/{id}/result`) backed by independent `light_coexistent` sidecar `127.0.0.1:7736` (`bs_roformer`, ~2–4 GB VRAM, `:ro` weights in `$HOME/.local/share/llmserver/models/<ModelName>`). `MockSeparatorProvider` provides deterministic synthetic stems for CI without GPU. Zero silent fallback between providers is permitted.
2. `VocalPitchAligner` (`A13`) inspects the separated dry vocal stem. If RMS energy across the vocal stem is below `-55 dBFS` (pure instrumental), the job MUST settle cleanly as `status="empty"`, `outcome="empty"`, `error_code="SINGING_NO_VOCALS_DETECTED"`, skipping SVC and emitting zero mixed output.
3. `pitch_shift_mode` accepts `"auto"` (passed through to `SoulX-Singer-SVC --auto_shift`) or `"manual"` with integer `semi_tone_shift` in `[-12, +12]` (out-of-bounds fails fast HTTP `422 INVALID_PITCH_SHIFT`).
4. All temporary stem files MUST reside under `$XDG_CACHE_HOME/scratch/rawtts-singing/<sjob_id>/` (`0700`), never `/tmp`, and be deleted in a `finally:` block.

#### Scenario: Pure instrumental song settles as `empty`
- **Given** an authorized 25-second instrumental-only WAV upload for a consented voice
- **When** `BS-RoFormer` separates a silent vocal track (`< -55 dBFS`)
- **Then** RawTTS skips `SoulX-Singer-SVC`, settles the job with `status="empty"`, `outcome="empty"`, `error_code="SINGING_NO_VOCALS_DETECTED"`, and `mix_url=null`.

### Requirement: Phase 3A Zero-Shot Singing Voice Conversion & Mastering (`A21`, `A22`, `A23`)

RawTTS MUST route dry vocal stems and the resolved `10–30s` RawTTS voice prompt through `SingingProviderRouter` (`A21`) to `LlmserverSoulXSvcProvider` (`A22`, `SoulX-Singer-SVC`, Apache-2.0) or `MockSingingProvider`:
1. Interactive `SoulX-Singer-SVC` calls route through `llmserver` `:8110` async `multipart/form-data` (`100 MiB` cap, zero global TTS `gpu_lock`) endpoints (`GET /singing/svc/health`, `POST /singing/svc/jobs`, `GET /singing/svc/jobs/{id}`, `GET /singing/svc/jobs/{id}/result`) backed by independent `light_coexistent` sidecar `127.0.0.1:7737` (`soulx_singer`, ~6–10 GB VRAM). Calls MUST operate under persistent `pin_on_start = true` governance so `llamacpp_qwen3vl_8b` (`:7734`) and `cosyvoice2` (`:7733`) are never evicted and only unpinned idle `voxcpm` (`:7735`) / singing sidecars may be unloaded. Upstream `409 WORKLOAD_INFLIGHT` or `503` VRAM contention MUST map to `SINGING_GPU_BUSY` (`outcome="failed"`); upstream post-dispatch timeouts MUST settle as `SINGING_UPSTREAM_TIMEOUT` (`outcome="indeterminate"`).
2. `StemRemixMaster` (`A23`) mixes converted vocals and original accompaniment via a bounded `ffmpeg` filtergraph honoring `vocal_gain_db` (`[-12, +12]`) and `instrumental_gain_db` (`[-18, +6]`), applies gentle vocal glue and EBU R128 `-14 LUFS` loudness normalization, and outputs a verified 48kHz PCM WAV (`mix.wav`) alongside standalone `vocals.wav` and `instrumental.wav`.
3. Every artifact written to `BlobStore` MUST record its verified SHA-256 digest, sample rate, channel count, byte size, and duration in `singing_artifacts`.

#### Scenario: Happy-path Zero-Shot AI cover completes end-to-end
- **Given** a consented voice with a 15s Taiwanese Mandarin speech reference and a 30s vocal song WAV
- **When** `POST /api/voices/{voice_id}/singing-covers` executes with `provider="mock"` (or live `http-worker`)
- **Then** RawTTS emits strictly monotonic SSE `progress_seq` updates across `queued -> separating -> aligning -> converting -> mixing -> settled`, persists verified 48kHz `mix.wav`, `vocals.wav`, and `instrumental.wav`, and returns signed download URLs with matching SHA-256 digests.

### Requirement: Phase 3B Original Lyrics-to-Song & Two-Stage Voice Swap (`A31`, `A32`, `A33`)

RawTTS MUST accept original song synthesis requests (`POST /api/voices/{voice_id}/song-generations`) containing Traditional Chinese / English lyrics (`4..4000` chars with optional `[verse]`/`[chorus]`/`[bridge]` tags), `style_prompt` (`3..500` chars), `duration_sec` (`15..240s`), `mode` (`"voice_cloned"` | `"base_only"`), and `composer_tier` (`"2b-turbo"` | `"xl-4b"`):
1. `SongComposerProvider` (`A32`) routes to `LlmserverAceStepProvider` (`ACE-Step-1.5` MIT; `2b-turbo` w/ offload, ~6–8 GB VRAM, via independent `light_coexistent` sidecar `127.0.0.1:7738` `ace_step`, `coexist_group = "music"`, `:8110` async routes `GET /acestep/health`, `POST /acestep/release_task`, `POST /acestep/query_result`, `GET /acestep/v1/audio` with `100 MiB` `multipart/form-data` cap and LAN isolation matching `/voxcpm/*`; `xl-4b` via exclusive `POST /train/jobs` preserving `control_auth` Bearer passthrough or `dginfra-batch` cloud GPU) or `MockSongComposerProvider`, with zero silent fallback.
2. In `mode="base_only"`, the job persists `base_song.wav` and settles immediately with `base_song_url` (`mix_url=null`, zero separation/SVC calls) for fast melody and lyrics iteration.
3. In `mode="voice_cloned"`, `SongVoiceSwapBridge` (`A33`) persists `base_song.wav` and feeds it directly into `A12` (`BS-RoFormer`) -> `A13` (pitch align) -> `A22` (`SoulX-Singer-SVC`) -> `A23` (`ffmpeg` remix) under a single continuous monotonic `progress_seq` stream, returning signed `mix_url`, `vocals_url`, `instrumental_url`, and `base_song_url`.

#### Scenario: Two-stage original song clones user voice cleanly
- **Given** a consented voice and Traditional Chinese lyrics with `mode="voice_cloned"`
- **When** `POST /api/voices/{voice_id}/song-generations` runs
- **Then** `ACE-Step-1.5` generates `base_song.wav`, `SongVoiceSwapBridge` routes it through `BS-RoFormer`, `SoulX-Singer-SVC`, and `ffmpeg` mastering, and the settled job exposes all 4 signed artifact URLs (`mix_url`, `vocals_url`, `instrumental_url`, `base_song_url`) with zero Base64 audio.

### Requirement: Zero-Base64 MCP Tools & Utilitarian Singing Studio UI (`A42`, `A43`)

1. Streamable-HTTP `/mcp` MUST expose `tts_sing_cover` and `tts_compose_song` honoring Bearer auth and returning `SingingSignedResultEnvelope` (signed `/blobs/{token}` URLs, `sha256`, `sample_rate`, `duration_sec`, `outcome`, zero Base64 blobs).
2. Web Studio MUST add a utilitarian minimalist `SingingStudioTab.tsx` (`歌唱工作台`: `AI 翻唱` + `歌詞成曲`) supporting song upload, key shift slider (`自動對齊` / `-12..+12`), vocal/instrumental mix gain sliders, lyrics/style composer, live SSE stage progress bar, and stem A/B playback (Mix / Vocals / Instrumental / Base Song), while preserving mobile `headerH <= 64px` (`390x844`) and default-on stealth `data-visibility="paired-only"` UXBR (`NEXT_PUBLIC_UXBR_ENABLED=false` kill-switch).
3. UI MUST display an explicit non-blocking guidance note when the selected voice only has speech samples: zero-shot singing works immediately, while adding a 15–30s dry singing reference improves extreme high notes and vibrato.

#### Scenario: MCP tool returns signed stem URLs without Base64 bloat
- **Given** a valid authenticated `/mcp` call to `tts_compose_song` with `mode="voice_cloned"`
- **When** the job settles with `outcome="ok"`
- **Then** the MCP JSON response includes `mix_url`, `vocals_url`, `instrumental_url`, `base_song_url`, `sha256`, `sample_rate`, and `duration_sec`, and contains zero inline Base64 audio payloads.

## Acceptance Checks

1. **Deterministic Backend Suite (`TV-01`–`TV-08`)**: `backend/.venv/bin/pytest backend/tests/test_singing_workflow.py -v` passes 100% covering happy-path Phase 3A cover, no consent lockout + reference-missing hard gate (`409 VOICE_REFERENCE_MISSING`), pure-instrumental `empty` (`SINGING_NO_VOCALS_DETECTED`), negative MIME/size/key gates, Phase 3B `base_only` and `voice_cloned` two-stage execution, non-fallback VRAM busy/timeout `indeterminate`, zero-Base64 MCP tools, and Phase 3C `501` guard.
2. **Release Gate & Regression Check**: `python3 scripts/verify_release.py` returns `ok: true` with zero regressions across Phase 1, Phase 2A, and Phase 2B tests plus Next.js standalone build verification.
3. **RTX 3090 Governance & Hardware Smoke Gates (`Gate S1` & `Gate S2`)**: Live hardware verification on `rawbase` confirms the three mandatory `llmserver` governance upgrades (`pin_on_start = true`, non-active sidecar `inflight` returning `409 WORKLOAD_INFLIGHT`, and per-driver `idle_unload_secs`) and verifies split sidecars `:7736` (`bs_roformer`), `:7737` (`soulx_singer`), and `:7738` (`ace_step`) complete within the `10,340 MiB` unpinned VRAM window while keeping `llamacpp_qwen3vl_8b` (`:7734`) and `cosyvoice2` (`:7733`) continuously pinned and online (`ready: true`).
4. **Mobile & Stealth UXBR Check**: Real-phone CDP / `390x844` layout verification confirms `headerH <= 64px` and stealth `data-visibility="paired-only"` UXBR intact with `NEXT_PUBLIC_UXBR_ENABLED=false` kill-switch.
