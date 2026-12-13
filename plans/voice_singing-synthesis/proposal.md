# Proposal: RawTTS Custom-Voice Singing Synthesis Workflow (Phase 3A & 3B)

## Why

RawTTS Phase 1, Phase 2A, and Phase 2B established multi-tenant Traditional Chinese (Taiwanese Mandarin) and Chinese-English zero-shot TTS (`cosyvoice2`, `fish-speech`), long-audio corpus curation (`ffmpeg` + CPU Silero VAD + `faster-whisper`), and custom-voice LoRA fine-tuning (`VoxCPM2` 48kHz). Operators now want to extend RawTTS from speech synthesis into **Custom-Voice Singing Synthesis** without blocking adoption on recording dedicated singing scripts first.

Live 2026 open-source ecosystem verification (`gh api` audit on 2026-12-13) confirms that commercial-safe (MIT / Apache-2.0) singing stacks now enable immediate zero-shot singing directly from a user's existing 10–30 second RawTTS speech sample:

1. **Zero-Shot AI Singing Cover (Phase 3A)**: Combining `nomadkaraoke/python-audio-separator` (`BS-RoFormer` / `Mel-Band-RoFormer`, MIT) with `Soul-AILab/SoulX-Singer` (`SoulX-Singer-SVC`, Apache-2.0 code + weights, 42,000+ hours Mandarin/English/Cantonese vocal training) and `ffmpeg` `-14 LUFS` 48kHz stem remixing lets any consented RawTTS voice sing over an authorized reference song immediately with zero per-speaker training.
2. **Original Lyrics-to-Song with Custom Voice Swap (Phase 3B)**: Combining `ACE-Music/ACE-Step-1.5` (MIT, 50+ languages including Mandarin/English, built-in async REST API, 2B Turbo fitting consumer VRAM and XL 4B for cloud/exclusive 24GB slots) with Phase 3A's stem separation and SVC swap produces complete original songs sung in the user's custom RawTTS voice from Traditional Chinese / English lyrics and style tags.
3. **Clean License Hygiene**: This proposal explicitly excludes archived or license-incompatible stacks identified in the 2026 survey (`Plachtaa/seed-vc` GPL-3.0 archived, `so-vits-svc` AGPL-3.0 archived, `tencent-ailab/SongGeneration` 404/non-commercial Tencent terms, `YingMusic-Singer-Plus` Stable Audio Open VAE restrictions, and `ACE-Music-V1-Flash` custom Community License weights).

## What Changes

1. **Zero-Training Entry Path (Speech-Only Compatible)**: Users with only existing RawTTS speech samples (10–30s) MUST be able to synthesize singing immediately via Phase 3A Zero-Shot SVC and Phase 3B two-stage song generation, with clear UI disclosure that high-register falsetto/vibrato improves further when a 15–30s dry singing reference or future Phase 3C fine-tuned singing checkpoint is added.
2. **Strict Control-Plane / GPU-Satellite Separation**: Per `AGENTS.md §2`, the RawTTS Control Plane (`dockerlab` FastAPI + Next.js) holds zero GPU VRAM. Vocal separation (`BS-RoFormer`), zero-shot SVC (`SoulX-Singer-SVC`), and song composition (`ACE-Step-1.5`) execute exclusively via pluggable GPU satellite adapters (`llmserver` `:8110` bridge, `dginfra-batch` ModaOne cloud GPU, or deterministic `mock` for CI).
3. **Zero Pinned-Service Disruption & Split Sidecar Topology**: Interactive Phase 3A/3B singing inference MUST NOT evict `llamacpp_qwen3vl_8b` (`:7734`, `7,500 MiB`) or `cosyvoice2` (`:7733`, `5,200 MiB`) on `rawbase` RTX 3090 (`24,576 MiB`; `4,140 MiB` free with `voxcpm` `:7735` loaded, `10,340 MiB` free when `voxcpm` is unloaded after `1,536 MiB` WDDM safety buffer). Per the locked `llmserver ★main` contract (2026-12-13), Phase 3A splits into two independent `light_coexistent` sidecars (`127.0.0.1:7736` `bs_roformer`, `127.0.0.1:7737` `soulx_singer`) and Phase 3B adds `127.0.0.1:7738` (`ace_step`, `coexist_group = "music"`), using `multipart/form-data` (`100 MiB` cap) async job routes on `:8110` without holding the global TTS `gpu_lock`. Rollout is gated on three mandatory `llmserver` governance upgrades (`pin_on_start = true`, non-active sidecar `inflight` `409 WORKLOAD_INFLIGHT`, and per-driver `idle_unload_secs`) plus RTX 3090 smoke gates (`Gate S1` and `Gate S2`).
4. **Voice Reference Validation & Zero-Base64 Delivery**: Any custom-voice singing output (`mode="cover"` or `mode="voice_cloned"`) MUST enforce a usable reference audio sample (`409 VOICE_REFERENCE_MISSING`); spoken consent recording is optional (`DD-8`). All REST and MCP (`tts_sing_cover`, `tts_compose_song`) responses MUST return HMAC-signed `/blobs/{token}` URLs with SHA-256, sample rate, and duration metadata — never Base64 audio.
5. **Phase 3C Forward Extensibility**: Provider interfaces (`VocalSeparatorProvider`, `SingingProvider`, `SongComposerProvider`), repository models (`corpus_type: "speech" | "singing"`), and checkpoint bindings (`engine="rvc-v2"`) MUST accommodate future `IAHispano/Applio` (MIT) fine-tuned singing models without refactoring Phase 3A/3B pipelines.

## Capabilities

### Phase 3A — Zero-Shot AI Singing Cover MVP
- Song upload validation (`<= 100 MiB`, `<= 600s`), voice reference validation (`VOICE_REFERENCE_MISSING`), `BS-RoFormer` vocal/instrumental stem separation, pure-instrumental `empty` detection (`SINGING_NO_VOCALS_DETECTED`), auto or manual (`-12..+12`) semitone key alignment, `SoulX-Singer-SVC` zero-shot vocal conversion, `ffmpeg` `-14 LUFS` 48kHz remix mastering, SQLite/PG-portable `SingingRepository`, immutable `BlobStore` stem persistence, REST/SSE endpoints, MCP `tts_sing_cover`, and utilitarian `SingingStudioTab.tsx` (`AI 翻唱`).

### Phase 3B — Original Lyrics-to-Song + Custom Voice Swap
- Traditional Chinese / English lyrics & style validation, `ACE-Step-1.5` composer adapter (`2b-turbo` on-demand / `xl-4b` exclusive or `dginfra-batch`), dual output modes (`base_only` for rapid composition iteration and `voice_cloned` piping straight into Phase 3A separation + SVC + remix), REST/SSE endpoints, MCP `tts_compose_song`, and `SingingStudioTab.tsx` (`歌詞成曲`).

### Cross-Repo Smoke Gates & Out-of-Scope Boundaries
- Mandatory RTX 3090 24GB hardware smoke gates: `Gate S1` (`BS-RoFormer` + `SoulX-Singer-SVC` VRAM & coexistence) and `Gate S2` (`ACE-Step-1.5` `2b-turbo` VRAM & latency).
- Deferred to Phase 3C+: per-speaker RVC v2 / ACE-Step LoRA training UI (hooks only), MIDI/DiffSinger piano-roll SVS, real-time WebRTC singing voice changer, and multi-speaker duets.

## Impact

- **Backend**: Additive `backend/app/singing/` package, `backend/app/storage/singing_repo.py`, `backend/app/mcp/singing_tools.py`, and non-breaking model/error extensions; zero regressions to Phase 1/2A/2B speech synthesis or training flows.
- **Frontend**: Additive `SingingStudioTab.tsx` (`AI 翻唱` + `歌詞成曲`) preserving mobile `headerH <= 64px` (`390x844`) and default-on stealth `data-visibility="paired-only"` UXBR.
- **Infrastructure**: Reuses existing `deploy/nginx.conf` (`520m` upload ceiling, `600s` proxy timeouts, unbuffered `/rawtts/api/jobs/*/events` SSE) and `backend/Dockerfile` (`ffmpeg 7.1.6`, zero PyTorch bloat in Control Plane). Offloads GPU inference to `llmserver` `:8110` / `dginfra-batch`.
