# Design: voice_prompt-bank-recording

## Architecture Overview

The 8-Prompt Voice Recording & Multi-Style Reference Bank extends RawTTS's A1 (Voice Lifecycle & Audio Ingest) and A2 (Synthesis Orchestration) subsystems without breaking existing single-reference `voices` workflows:

1. **Canonical Prompt SSOT (`backend/app/voices/prompt_sets.py`)**:
   - Defines `PromptDefinition` (frozen dataclass / Pydantic model) and `PROMPT_SET_V1` (8 items, `p01_neutral` .. `p08_enthusiastic_summary`) plus lookup helper `get_prompt_by_id(prompt_id)`.
2. **Persistence Layer (`backend/app/models.py`, `backend/app/storage/repository.py`)**:
   - `VoiceSample` Pydantic model represents one recorded reference sample.
   - `voice_samples` SQLite table is created idempotently in `_SCHEMA_SQL` with `FOREIGN KEY (voice_id) REFERENCES voices(voice_id) ON DELETE CASCADE` and an index on `(tenant_id, voice_id)`.
   - `VoiceRepository` protocol defines `list_samples`, `get_sample`, `upsert_prompt_sample`, `set_primary_sample`, and `delete_sample` so PostgreSQL repositories can implement the identical contract later.
3. **Ingest & REST API (`backend/app/voices/ingest.py`, `backend/app/voices/service.py`, `backend/app/voices/router.py`)**:
   - `GET /api/voices/prompt-sets` is registered before `/voices/{voice_id}` to avoid FastAPI path parameter shadowing.
   - `AudioIngestService.ingest_prompt_sample(...)` validates & normalizes WAV audio using `_analyze_and_normalize`, stores the blob at `voices/{voice_id}/samples/{prompt_id}_{ts}.wav`, upserts the `VoiceSample`, and syncs `VoiceProfile` when `is_primary=True`.
   - `VoiceService` manages `list_samples`, `get_sample`, `set_primary_sample`, `delete_sample` (with `p01_neutral` or earliest-remaining auto-promotion), and `build_corpus_manifest`.
4. **Style-Prompt Synthesis Routing (`backend/app/api/rest.py`, `backend/app/synthesis/service.py`, `backend/app/synthesis/deck_batch.py`)**:
   - `_load_voice_for_synth` accepts `sample_id: str | None = None`; when set, it resolves `VoiceSample` for `(tenant_id, voice_id, sample_id)` (404 `VOICE_NOT_FOUND` if absent) and overrides `ref_bytes` and `ref_transcript` for both `synthesize_single` and `synthesize_deck`.

## Decisions

### DD-1: Idempotent Upsert for Non-Custom Prompt IDs
- **Choice**: When `prompt_id != "custom"`, `upsert_prompt_sample` deletes any existing row for `(tenant_id, voice_id, prompt_id)` inside the same transaction before inserting the new row, preserving `was_primary` status if the replaced row was primary.
- **Rationale**: Allows speakers to re-record any of the 8 canonical prompts cleanly without accumulating stale rows or losing primary status.

### DD-2: Dual-Sync to `VoiceProfile` Primary Fields
- **Choice**: Whenever a sample becomes primary (on initial upload, replacement of primary, explicit `/primary` promotion, or deletion fallback), `voice.ref_audio_key`, `voice.ref_transcript`, and `voice.audio_metrics` are synced on `voices`.
- **Rationale**: Preserves 100% backward compatibility with `publish`, OpenAI `/v1/audio/speech`, MCP tools, and default synthesis without `sample_id`.

### DD-3: Synthesis `ref_transcript` Override Threading
- **Choice**: `DeckBatchService.execute_batch` accepts optional `ref_transcript: str | None = None` (defaulting to `voice.ref_transcript`), and `SingleSynthesisResult` / `DeckBatchResult` carry optional `sample_id: str | None = None`.
- **Rationale**: Keeps `VoiceProfile` immutable in memory during synthesis while routing the selected sample's exact transcript and WAV bytes to `InferenceRouter`.
- **DD-4**: DD-4: Expose recorded voice_samples metadata in MCP tts_list_voices and thread optional sample_id through MCP tts_synthesize and tts_synthesize_deck so external MCP clients can discover and select style prompts.

### DD-5: Free-Form Direct Recording Auto-ASR Backfill & Site-Wide Optional Spoken Consent (2026-12-13)
- **Choice**:
  1. Allow empty `ref_transcript` on direct recording/upload (`POST /api/voices/{voice_id}/upload`) and invite uploads (`POST /api/invites/{token}/upload`); when `ref_transcript.strip() == ""`, run best-effort backend `faster-whisper` auto-ASR (`backend/app/voices/auto_asr.py`, bounded timeout via `asyncio.to_thread`, zero `/tmp` scratch under `$XDG_CACHE_HOME/scratch/rawtts-voice-asr/`, non-blocking on error/timeout/mock) to backfill `voice.ref_transcript`, and return `transcript_auto_generated: bool` additively in the upload response.
  2. Retire mandatory spoken-consent hard gates (`consent_wav` / `409 CONSENT_MISSING`) site-wide across Studio direct upload, Invite upload, Prompt Bank samples, Publish, LoRA Training, AI Singing Cover, and `voice_cloned` Song Generation. Keep `consent_audio` optional for backward compatibility, auto-stamp `voice.consent_verified_at` on ingest/publish as an audit timestamp, and retain `ErrorCode.CONSENT_MISSING` in `backend/app/errors.py` for backward compatibility.
- **Rationale**: Eliminates teleprompter/consent friction for free-form mic recording ("無稿直錄") and voice onboarding while keeping transcripts automatically populated when `faster-whisper` is available without ever blocking recording uploads.

### DD-6: Recording Workbench Flat Task Tabs (BR_20261213_tab, 2026-12-13)
- **Choice**: `DirectSampleModal` exposes four peer task tabs ordered by simplicity — 「無稿直錄」(default) → 「照稿朗讀」 → 「題組錄製（8 題）」 → 「上傳音檔」 — and `SingleFileUploadTab` accepts a controlled `mode="free_record" | "script_record" | "upload"` prop. The previous three-level nesting (modal tab 「單檔上傳（進階）」 → source toggle 麥克風/上傳 → style toggle 無稿/照稿) is removed.
- **Rationale**: BR_20261213_tab — 「無稿直錄」hidden under an "upload" tab mislabels the task (it is mic recording, not file upload) and forces two extra clicks before the fastest onboarding path. Peer task tabs make each entry point self-describing; the single-file transcript state is preserved across `free_record` / `script_record` / `upload` mode switches.

### DD-7: Classic Single-Button Waveform Recorder & Hybrid Pre-Submit ASR Calibration (BR_20261213_visual_feedback, 2026-12-13)
- **Choice**:
  1. Standardize recording controls across Studio and Invite surfaces around a classic red single-button record/stop toggle paired with a real-time audio waveform visualizer (`LiveRecordControl`).
  2. Provide hybrid free-form speech recognition & pre-submit calibration: live browser Web Speech API streaming during active recording combined with a stateless server-side preview transcription endpoint (`POST /api/voices/transcribe-preview`, delegating to `auto_transcribe_wav_bytes` / `faster-whisper` with `25 MiB` cap, zero DB/blob writes, and non-blocking `outcome: "ok" | "empty"` response) triggered immediately after recording stops so users can inspect and edit the transcript before submitting.
- **Rationale**: BR_20261213_visual_feedback — live waveform feedback confirms microphone capture immediately, and pre-submit server-side ASR preview lets speakers verify and correct Traditional Chinese transcripts before committing the voice sample.

## Code Anchors

- `backend/app/voices/auto_asr.py` (`auto_transcribe_wav_bytes`, `transcribe_preview_audio`, `resolve_default_voice_asr_provider`)

- `backend/app/voices/prompt_sets.py` (`PROMPT_SET_VERSION`, `PROMPT_SET_V1`, `get_prompt_by_id`)
- `backend/app/models.py` (`VoiceSample`)
- `backend/app/storage/repository.py` (`VoiceRepository`, `SQLiteVoiceRepository`)
- `backend/app/voices/ingest.py` (`AudioIngestService.ingest_prompt_sample`)
- `backend/app/voices/service.py` (`VoiceService` sample & manifest methods)
- `backend/app/voices/router.py` (`/voices/prompt-sets`, `/voices/{voice_id}/samples*`, `/corpus-manifest`)
- `backend/app/synthesis/service.py` (`SynthesisFacade.synthesize_single`, `SynthesisFacade.synthesize_deck`)
- `backend/app/synthesis/deck_batch.py` (`DeckBatchService.execute_batch`)
- `backend/app/api/rest.py` (`SynthesizeBody`, `SynthesizeDeckBody`, `_single_result_payload`, `_deck_result_payload`)
