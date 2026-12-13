# Proposal: RawTTS Long-Audio Voice Training Workflow (Phase 2A & 2B)

## Why

RawTTS Phase 1 (`plans/core_phase1-architecture`) and the 8-prompt guided recording bank (`plans/voice_prompt-bank-recording`) established a production Zero-Shot voice cloning pipeline over `CosyVoice 2` (default) and `Fish Speech 1.5` (backup) on `rawbase` (RTX 3090 24GB). However, single-clip Zero-Shot cloning hits a clear fidelity ceiling for long-form teaching slides, podcasts, and branded narration:

1. **Accent & Prosody Drift on Unseen Utterances**: A single 6–15s reference prompt captures timbre but cannot consistently anchor speaker-specific Taiwanese Mandarin (`zh-TW`) prosody, cadence, and Chinese-English code-switching rhythm across 30+ minute decks.
2. **Untapped Operator Assets**: Operators already possess 5–60 minute clean lecture recordings, interviews, and presentations, but RawTTS currently lacks a workflow to ingest, slice, quality-gate, transcribe, review, and freeze multi-minute corpora or dispatch LoRA fine-tuning jobs.
3. **Verified GitHub Training Ecosystem Reality (2026-12-13 Survey)**: Live GitHub API inspection of open-source TTS trainers proved that **no single repository** simultaneously delivers (a) Apache-2.0/MIT commercial safety for a hosted multi-tenant platform, (b) zero-friction compatibility with `CosyVoice 2`, and (c) turnkey headless long-audio preprocessing plus LoRA fine-tuning:
   - **`OpenBMB/VoxCPM`** (`44,033` stars, pushed `2026-11-09`, **Apache-2.0** code + weights): **Selected Primary Framework.** Ships official native LoRA + Full SFT in `main` (`scripts/train_voxcpm_finetune.py`, `conf/voxcpm_v2/voxcpm_finetune_lora.yaml`, LM+DiT `r=32`, lightweight `safetensors` adapters), native LoRA checkpoint hot-loading (`tests/test_lora_checkpoint_loading.py`), tokenizer-free 30-language ZH-EN/dialect synthesis, and 16kHz-in to **48kHz** studio audio out.
   - **`QwenAudio/CosyVoice`** (redirected from `FunAudioLLM/CosyVoice`, `24,730` stars, pushed `2026-12-11`, **Apache-2.0**): Official upstream (`cosyvoice/bin/train.py`) supports **Full SFT / DPO / GRPO only** (no official LoRA; per-voice GB-scale `llm.pt` weights). Community LoRA repos (`instavar/cosyvoice3-lora-finetuning` 18 stars, `leeoisaboy/cosyvoice-lora-finetune-framework` 14 stars) remain experimental, and `instavar` explicitly documented degraded long-form WER. Kept as a future SFT exporter target via Layer A's engine-agnostic snapshots.
   - **`bilibili/GPT-SoVITS`** (`64,559` stars, pushed `2026-11-11`, **MIT**; `RVC-Boss/GPT-SoVITS` is now a 196-star fork): Most complete built-in preprocessing (`uvr5`, `slicer2.py`, `faster-whisper`/`FunASR`, `subfix_webui.py`) and fast 1–60 min LoRA (`s2_train_v3_lora.py`), but training orchestration is WebUI/env-var driven and introduces a separate HuBERT+GPT+SoVITS inference stack. Supported via Layer A's `gptsovits_list` exporter if ever needed.
   - **`SWivid/F5-TTS`** (`15,747` stars, **MIT**) & **`QwenLM/Qwen3-TTS`** (`15,060` stars, **Apache-2.0**): Official CLI Full SFT only (no official LoRA; `Qwen3-TTS` copies the full base model per speaker).
   - **`fishaudio/fish-speech`** (`34,129` stars, pushed `2026-12-07`, **Disqualified**): `main` (`v3/S2-Pro`) removed training code (legacy `v1.5.1`/`s2-sft` only); Fish Audio Community License v1.0 (`2026-10-13`) requires a separate commercial license for any Hosted Service; `v1.5.1` exhibits Cantonese accent bias on raw Traditional Chinese.
   - **`index-tts/index-tts`** (`25,544` stars, bilibili custom license) & **`resemble-ai/chatterbox`** (`28,710` stars, MIT): Inference-only repositories without voice-cloning fine-tuning entrypoints.

## Original Requirement Wording (Baseline)

- "先查一下github有沒有人已經釋出現成的訓練框架。先讓本系統具備長語音訓練工作流。"
- Operator decisions (2026-12-13): Primary training framework = `OpenBMB/VoxCPM` (`VoxCPM2` / `v1.5`), GPU compute path = local `rawbase` RTX 3090 24GB time-sharing governed by `llmserver` while preserving `dginfra-batch` cloud GPU adapter interface, cadence = complete `plan-builder` specification package before writing any product code.

## Requirement Revision History

- 2026-12-13: Initial specification package created via `plan-init.ts` following verified GitHub survey (`WO-rawtts-github-training-framework-survey`) and operator architecture approval.
- 2026-12-13: Reconciled all cross-repo `llmserver` contracts against authoritative `llmserver ★main` (`ses_e1828550cffet3TGECVheT49d6`) reply: confirmed zero ASR drivers on `rawbase` (Layer A runs `faster-whisper` on RawTTS side), locked Phase 2B `/train/jobs` (`POST`/`GET`/`DELETE`, `control_auth`, `allow_evict_pinned`, `max_duration_secs`, Snapshot+Restore, `409` mutex), reserved dedicated `127.0.0.1:7735` VoxCPM sidecar route, recorded live `10,340 MiB` RTX 3090 headroom (`<= 8,500–9,000 MiB` 3-way coexistence cap), documented `Qwen3-VL-8B` (`tubelooker`) training pause justifying `dginfra-batch` daytime parity, and locked managed `checkpoint_id` + anti-SSRF `lora_url` guardrails.

## Effective Requirement Description

1. **Phase 2A (Layer A — Engine-Agnostic Long-Audio Corpus Curation Workflow)**: Enable operators to upload 5–60 minute voice recordings (audio/video), automatically extract mono PCM masters (`ffmpeg`), segment natural speech into 3–12s clips via CPU `silero-vad` ONNX, score/normalize clips with RawTTS's existing `AudioIngestService` QC gates (`-23 LUFS`, `SNR >= 18 dB`), run pluggable Traditional Chinese / ZH-EN ASR (`faster-whisper` `large-v3-turbo`, optional `WhisperX` diarization), rapidly curate clips in a minimalist Web Corpus Workbench, and freeze immutable `rawtts-corpus-v1` snapshots with multi-engine exporters (`voxcpm_jsonl`, `cosyvoice_kaldi`, `gptsovits_list`).
2. **Phase 2B (Layer B — Pluggable `TrainingProvider`, VoxCPM LoRA & Checkpoint A/B Serving)**: Enforce spoken-consent gating, dispatch `OpenBMB/VoxCPM` (`VoxCPM2` / `v1.5`) LoRA (`r=32`, `safetensors`) training jobs via a pluggable `TrainingProvider` interface (`LlmserverTrainingProvider` for `rawbase` RTX 3090 time-sharing with safe inference unload/restore, `DginfraBatchTrainingProvider` for ModaOne cloud GPU overflow with SU cap & deadman teardown, and `MockTrainingProvider` for deterministic CI), persist versioned `VoiceCheckpoint` records in `BlobStore`/DB, and bind `checkpoint_id` / signed `lora_url` into REST, Web Playground A/B mode, and Streamable-HTTP `/mcp` synthesis without ever holding GPU VRAM in the Control Plane.

## Scope

### IN
- **Phase 2A (Layer A)**:
  - Long audio/video upload API (`5–60 min`, WAV/MP3/M4A/MP4, size-capped, stored in `BlobStore`).
  - Async `JobKind.CORPUS_PREP` worker pipeline with monotonic SSE progress (`ffmpeg` 48kHz master + 16kHz analysis track -> CPU `silero-vad` 3–12s slicing -> `AudioIngestService` SNR/LUFS/clipping QC -> pluggable `faster-whisper` / `WhisperX` zh-TW ASR).
  - SQLite + PostgreSQL-swappable schema extensions (`long_audio_imports`, `voice_samples` curation columns, `corpus_snapshots`).
  - Utilitarian minimalist Web Studio Corpus Workbench (`CorpusWorkbenchTab.tsx`, mobile chrome `<= 64px`, stealth `paired-only` UXBR preserved).
  - Immutable `rawtts-corpus-v1` snapshot freeze + engine-specific manifest exporters (`voxcpm_jsonl`, `cosyvoice_kaldi`, `gptsovits_list`).
- **Phase 2B (Layer B)**:
  - `TrainingProvider` protocol & non-fallback `TrainingRouter` (`llmserver`, `dginfra-batch`, `mock`).
  - Consent-gated LoRA training submission, progress monitoring, cancellation, timeout/OOM fail-loud reconciliation.
  - Versioned `voice_checkpoints` table + `CheckpointRegistryService` (SHA-256 verification, atomic activate/rollback/delete syncing `VoiceProfile.phase2_lora_artifact_key`).
  - Optional `checkpoint_id` / signed `lora_url` binding in `SynthesizeBody`, `HttpWorkerProvider`, Streamable-HTTP MCP tools (`tts_synthesize_single`, `tts_synthesize_deck`), and Playground A/B comparison UI.
  - Cross-repo `llmserver` Phase 2B interface specification (agreed with `llmserver ★main` on 2026-12-13; implementation dispatched to `llmserver` only after operator approves this plan): `/train/jobs` (`POST`/`GET`/`DELETE`, `control_auth` Bearer token, `409` mutex, `allow_evict_pinned: true`, `max_duration_secs` watchdog, Snapshot+Restore of `llamacpp_qwen3vl_8b` + `cosyvoice2`), dedicated `127.0.0.1:7735` VoxCPM sidecar route (bypassing `:7731` single-active proxy), managed `checkpoint_id` + anti-SSRF `lora_url` hot-loading, and RTX 3090 24GB VRAM smoke-test gate (`<= 8,500–9,000 MiB` 3-way inference coexistence cap within `10,340 MiB` live free headroom, plus `VoxCPM2` 2B vs `VoxCPM1.5` training peak check).

### OUT
- Direct edits to foreign repositories (`llmserver`, `dginfra-cli`, `vgpumcp`) from `rawtts` (coordinated strictly via `[BRNS-ASK]` / `[BRNS-DISPATCH]`).
- Singing voice conversion / Phase 3 (`phase3_singing_artifact_key`).
- Multi-speaker joint LoRA training in a single adapter (Phase 2B targets single-speaker per-voice LoRA checkpoints).
- Live `dockerlab` deployment or `rawbase` GPU mutation during this spec-only round.

## Non-Goals

- Running neural TTS training, ASR GPU inference, or holding GPU VRAM inside the RawTTS Control Plane container.
- Bundling heavy multi-venv GPU annotation stacks like `Emilia2-Pipe` (`vLLM` + 4 venvs) inside RawTTS backend.
- Training or serving `fishaudio/fish-speech` LoRA adapters for commercial/hosted voices.
- Silent fallback from a failed `llmserver` or `dginfra-batch` training job to `mock` or unapproved backends.

## Constraints

- **Control Plane GPU Separation (`AGENTS.md §2`)**: Control Plane (Web + FastAPI + FastMCP) never holds GPU VRAM; all GPU compute runs on satellites via typed provider interfaces.
- **Persistence Portability (`AGENTS.md §2`)**: All new tables sit behind `TrainingRepository` / `VoiceRepository` protocols and `BlobStore` so SQLite + LocalFS swaps to PostgreSQL + S3/R2/ModaOne S3 via config.
- **Voice Safety & Consent (`AGENTS.md §3`)**: Training submission requires a voice with verified spoken consent (`consent_verified_at IS NOT NULL` and `consent_audio_key IS NOT NULL`).
- **MCP Discipline (`AGENTS.md §2`)**: Never return raw Base64 audio or checkpoint bytes in `/mcp` tool responses; return signed/scoped URLs + SHA-256 metadata.
- **RTX 3090 24GB Time-Sharing Safety**: Local 3090 training MUST NOT use legacy `POST /control/lease` (no TTL, no auto-restore, rejects `409 WORKLOAD_PINNED` against 24/7 `pinned: true` `llamacpp_qwen3vl_8b` used by `tubelooker`). Instead, Phase 2B uses `llmserver`'s agreed `/train/jobs` (`POST`/`GET`/`DELETE`) with `Authorization: Bearer <control_token>`, single in-flight `409` mutex, explicit `allow_evict_pinned: true`, bounded `max_duration_secs` watchdog, and Snapshot+Guaranteed Restore of `llamacpp_qwen3vl_8b` + `cosyvoice2` and their pin states on success, failure, cancel, or timeout. Because local 3090 training temporarily pauses `Qwen3-VL-8B` (`tubelooker`) and `cosyvoice2`, `dginfra-batch` MUST remain available as the non-disruptive daytime training provider.
- **Zero ASR on `rawbase`**: `llmserver ★main` confirmed zero Whisper/ASR drivers exist on `rawbase` (`config/llmserver.toml` and `/control/profiles`); Layer A MUST run `faster-whisper` independently on the RawTTS side (CPU CTranslate2 `int8` or external cloud worker).
- **Modularization (`AGENTS.md §1`)**: Facade modules `<= 500` LOC (target `300`), leaf modules `<= 1000` LOC (target `300–800`), 1:1 with `idef0.json`.

## What Changes

- Adds `backend/app/corpus/` (long-audio import, `ffmpeg` extraction, CPU `silero-vad` slicing, batch QC, pluggable `faster-whisper` ASR, immutable snapshot freeze & multi-engine exporters, REST/SSE router).
- Adds `backend/app/training/` (`TrainingProvider` protocol, `TrainingRouter` for `llmserver` / `dginfra-batch` / `mock`, consent-gated `TrainingFacade`, `TrainingJobMonitor`, `CheckpointRegistryService`, REST/SSE router).
- Adds `backend/app/storage/training_repo.py` and idempotent SQLite/PostgreSQL-ready tables (`long_audio_imports`, `corpus_snapshots`, `voice_checkpoints`) plus additive curation columns on `voice_samples`.
- Extends `backend/app/synthesis/lora_binding.py`, `backend/app/synthesis/providers/router.py`, `backend/app/api/rest.py`, and `backend/app/mcp/server.py` with optional `checkpoint_id` / signed `lora_url` hot-loading.
- Adds minimalist Web Studio views (`CorpusWorkbenchTab.tsx`, `TrainingPanel.tsx`) and Playground Zero-Shot vs LoRA A/B controls in `PlaygroundDrawer.tsx`.

## Capabilities

### New Capabilities
- **Long-Audio Corpus Curation (Layer A)**: 5–60 min media ingest -> `ffmpeg` -> CPU `silero-vad` 3–12s slicing -> SNR/LUFS QC -> zh-TW `faster-whisper` ASR -> Web Workbench review -> frozen `rawtts-corpus-v1` + multi-engine export (`voxcpm_jsonl`, `cosyvoice_kaldi`, `gptsovits_list`).
- **Pluggable LoRA Training Orchestration (Layer B)**: Consent-gated VoxCPM2/v1.5 LoRA training over `llmserver` RTX 3090 time-sharing or `dginfra-batch` cloud GPU with monotonic SSE progress, timeout/OOM fail-loud reconciliation, and guaranteed inference restore/teardown.
- **Versioned Checkpoint Registry & A/B Serving**: SHA-256 verified `safetensors` checkpoint catalog with atomic activate/rollback and Zero-Shot vs LoRA A/B synthesis across Web Studio and `/mcp`.

### Modified Capabilities
- **Voice Sample Bank (`voice_samples`)**: Extended with additive nullable columns (`source_import_id`, `review_status`, `asr_confidence`, `start_ms`, `end_ms`) while keeping existing 8-prompt guided recordings 100% backward-compatible.
- **Synthesis & MCP Routing**: `SynthesizeBody`, `SynthesizeDeckBody`, `HttpWorkerProvider`, and MCP synthesis tools accept optional `checkpoint_id` and forward signed `lora_url` + `engine` to `http-worker`.
- **Job Ledger (`SynthesisJob`)**: Extends `JobKind` with `CORPUS_PREP` alongside existing `LORA_TRAIN` while preserving `progress_seq` and 5-class outcome semantics.

## Impact

- **Backend**: New `corpus` and `training` packages + `training_repo.py` + `lora_binding.py`; zero breaking changes to existing Phase 1 REST/MCP/BlobStore contracts.
- **Frontend**: Two new utilitarian tabs/panels (`CorpusWorkbenchTab`, `TrainingPanel`) and Playground A/B selector; preserves `headerH <= 64px`, zero horizontal overflow at `390x844`, and stealth `paired-only` UXBR.
- **Cross-Repo (`llmserver`)**: Authoritative wire boundaries are agreed with `llmserver ★main` (0 code changes in `llmserver` yet); after operator approval of this plan, Phase 2B will dispatch `[BRNS-DISPATCH]` to `llmserver ★main` to implement `/train/jobs` (`POST`/`GET`/`DELETE`), the dedicated `127.0.0.1:7735` `voxcpm` sidecar (bypassing `:7731`), and the RTX 3090 VRAM smoke gate.
- **Risk Mitigation (VRAM Gate & Live Headroom)**: Live `rawbase` RTX 3090 (`24,576 MiB`) holds `12,700 MiB` managed (`llamacpp_qwen3vl_8b` `7,500 MiB` [`pinned: true`, `:7734`] + `cosyvoice2` `5,200 MiB` [`:7733`]) + `1,536 MiB` WSL2 WDDM buffer = **`10,340 MiB` free headroom**. Phase 2B enforces a mandatory smoke gate validating (a) `voxcpm` inference + hot-loaded LoRA `<= 8,500–9,000 MiB` for 3-way coexistence (falling back to `cosyvoice2` time-sharing if exceeded) and (b) `VoxCPM2` (2B) LoRA training peak on 24GB (cleanly selecting `VoxCPM1.5` or `dginfra-batch` if exceeded, and using `dginfra-batch` whenever pausing `tubelooker`/`Qwen3-VL-8B` is unacceptable).
