# Spec: voice_prompt-bank-recording

## Purpose

This specification defines the backend data model, persistence abstraction, REST endpoints, and synthesis routing for RawTTS's 8-Prompt Taiwanese Mandarin Voice Recording & Multi-Style Reference Bank, enabling multi-style Zero-Shot synthesis and LoRA-ready corpus export without breaking existing single-reference `voices` records.

## Requirements

### Requirement: Canonical 8-Prompt Taiwanese Mandarin Set (SSOT)

`backend/app/voices/prompt_sets.py` SHALL define `PROMPT_SET_VERSION = "v1"` and `PROMPT_SET_V1` containing 8 ordered `PromptDefinition` items (`p01_neutral` through `p08_enthusiastic_summary`), each with `prompt_id`, `order`, `title`, `style_tag`, `style_label`, `phonetic_focus`, `target_duration_sec`, and `script`.

#### Scenario: Prompt set discovery without route collision

- **WHEN** a client requests `GET /api/voices/prompt-sets`
- **THEN** the server returns HTTP 200 `{ "version": "v1", "prompts": [...] }` with all 8 prompts in order, without matching `/voices/{voice_id}`.

### Requirement: VoiceSample Persistence Abstraction

`VoiceSample` SHALL be modeled in `backend/app/models.py` and persisted in `voice_samples` behind `VoiceRepository` (`list_samples`, `get_sample`, `upsert_prompt_sample`, `set_primary_sample`, `delete_sample`), allowing SQLite WAL to swap cleanly to PostgreSQL later without migrating or breaking existing `voices` rows.

#### Scenario: Idempotent prompt re-recording

- **WHEN** a voice already has a sample for non-`"custom"` `prompt_id` (e.g. `p01_neutral`) and a new sample is uploaded for the same `(voice_id, prompt_id)`
- **THEN** `upsert_prompt_sample` replaces the previous row cleanly so no duplicate `(voice_id, prompt_id)` rows exist.

### Requirement: Sample Ingest, Primary Sync, and Lifecycle

`POST /api/voices/{voice_id}/samples` SHALL validate and normalize uploaded audio via `AudioIngestService` (same WAV/SNR/silence/clipping gates), store the blob at `voices/{voice_id}/samples/{prompt_id}_{ts}.wav`, auto-fill `style_tag`/`title` from `PROMPT_SET_V1` when `prompt_id` matches, and set `is_primary=True` if `set_primary` is true, no primary sample exists yet, or replacing the currently primary sample. Whenever `is_primary=True`, `voice.ref_audio_key`, `voice.ref_transcript`, `voice.audio_metrics` SHALL sync and `voice.status` SHALL transition to `PREVIEW_READY` if currently `DRAFT` (or `PENDING_CONSENT` if present).

#### Scenario: Prompt 1 unlocks PREVIEW_READY and Prompt 5 preserves primary

- **WHEN** Prompt 1 (`p01_neutral`) is uploaded to a `DRAFT` voice, followed by Prompt 5 (`p05_presentation`) with `set_primary=false`
- **THEN** Prompt 1 becomes primary and transitions the voice to `PREVIEW_READY`, and Prompt 5 is stored as `presentation` without overwriting the primary sample.

### Requirement: Primary Promotion and Deletion Fallback

`POST /api/voices/{voice_id}/samples/{sample_id}/primary` SHALL promote the target sample to primary and sync `voice`. `DELETE /api/voices/{voice_id}/samples/{sample_id}` SHALL delete the sample and, if it was primary and other samples remain, auto-promote `p01_neutral` (if present) or the earliest remaining sample and sync `voice`.

#### Scenario: Deleting primary sample auto-promotes fallback

- **WHEN** the primary sample is deleted while other samples remain
- **THEN** `p01_neutral` or the earliest remaining sample is promoted to primary and `voice.ref_audio_key`/`ref_transcript`/`audio_metrics` are updated.

### Requirement: LoRA Corpus Manifest Export

`GET /api/voices/{voice_id}/corpus-manifest` SHALL return `{ "schema_version": "rawtts-corpus-v1", "voice_id", "display_name", "prompt_set_version": "v1", "completed_prompts", "total_prompts": 8, "total_duration_sec", "items": [...] }` with each item carrying `sample_id`, `prompt_id`, `style_tag`, `transcript`, `audio_url`, `sha256`, `duration_sec`, `sample_rate`, `snr_db`, `lufs`, `peak_dbfs`, and `is_primary`.

### Requirement: Multi-Style Synthesis Routing (`sample_id`)

`SynthesizeBody` and `SynthesizeDeckBody` SHALL accept optional `sample_id: str | None = Field(default=None, max_length=64)`. When provided, `SynthesisFacade.synthesize_single` and `synthesize_deck` SHALL fetch `sample` via `voice_repo.get_sample(tenant_id, voice_id, sample_id)` (raising 404 `VOICE_NOT_FOUND` if missing), load `ref_bytes` from `blob_store.get_blob(sample.audio_key)`, use `sample.transcript` as `ref_transcript`, and include `sample_id` in the response payload. When omitted, existing `voice.ref_audio_key` and `voice.ref_transcript` behavior is preserved.

## Acceptance Checks

- [x] `plans/voice_prompt-bank-recording/` contains `proposal.md`, `spec.md`, `design.md`, `tasks.md`, `idef0.json`
- [x] `backend/.venv/bin/pytest backend/tests/ -v` passes 100% including `backend/tests/test_prompt_bank.py`
