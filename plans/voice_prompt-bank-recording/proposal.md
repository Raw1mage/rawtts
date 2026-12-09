# Proposal: voice_prompt-bank-recording

## Why

- RawTTS currently supports only a single `ref_audio_key` and `ref_transcript` per voice, which limits Zero-Shot synthesis to one speaking style and prevents structured multi-style corpus collection.
- Taiwanese Mandarin (zh-TW) and Chinese-English code-switching require balanced phonetic coverage (retroflex vs. sibilant, nasal contrasts, tone sandhi, dates/numbers, English acronyms) and distinct prosody styles (neutral, presentation, warm conversational, expressive question/contrast, energetic summary) without cheesy catchphrases.
- Future Phase 2 LoRA fine-tuning requires a clean, checksummed, multi-sample corpus manifest (`rawtts-corpus-v1`) per voice.

## Original Requirement Wording (Baseline)

- "Implement the `plan-builder` spec package + backend persistence, API, and synthesis style-prompt routing for RawTTS's **8-Prompt Taiwanese Mandarin Voice Recording & Multi-Style Reference Bank** (zero catchphrases — phonetic coverage + prosody/tone styles + future LoRA corpus readiness)."

## Requirement Revision History

- 2026-12-09: initial draft created via `plan-init.ts` for `WO-rawtts-backend-prompt-bank-recording`.

## Effective Requirement Description

1. Define `PROMPT_SET_VERSION = "v1"` and `PROMPT_SET_V1` in `backend/app/voices/prompt_sets.py` as the canonical 8-prompt Taiwanese Mandarin phonetic + prosody SSOT (28–32 chars / 6–10s each, zero catchphrases).
2. Add `VoiceSample` Pydantic model and `voice_samples` SQLite table behind `VoiceRepository` (`list_samples`, `get_sample`, `upsert_prompt_sample`, `set_primary_sample`, `delete_sample`) with zero breaking migration for existing `voices` rows and clean PostgreSQL swapability.
3. Implement voice sample ingest, listing, primary promotion, deletion (with auto-promotion fallback), and LoRA corpus manifest export (`rawtts-corpus-v1`) under `/api/voices/*`.
4. Thread optional `sample_id` through `SynthesizeBody`, `SynthesizeDeckBody`, `SynthesisFacade.synthesize_single`, and `SynthesisFacade.synthesize_deck` for multi-style Zero-Shot reference routing.
5. Add comprehensive unit and API integration tests in `backend/tests/test_prompt_bank.py`.

## Scope

### IN
- `plans/voice_prompt-bank-recording/` specification package (`proposal.md`, `spec.md`, `design.md`, `tasks.md`, `idef0.json`)
- `backend/app/voices/prompt_sets.py` (canonical `PROMPT_SET_V1` SSOT)
- `backend/app/models.py` (`VoiceSample`)
- `backend/app/storage/repository.py` (`voice_samples` table + `VoiceRepository` / `SQLiteVoiceRepository` methods)
- `backend/app/voices/ingest.py`, `backend/app/voices/service.py`, `backend/app/voices/router.py`
- `backend/app/api/rest.py`, `backend/app/synthesis/service.py`, `backend/app/synthesis/deck_batch.py`
- `backend/tests/test_prompt_bank.py`

### OUT
- Modifying `frontend/**`
- `git commit` or live deployment to `dockerlab`

## Non-Goals

- Running Phase 2 LoRA training jobs directly in this work order
- Modifying existing `voices` table schema or breaking single-clip `/upload` / `/invites/{token}/upload` flows

## Constraints

- `GET /api/voices/prompt-sets` MUST be registered before `/voices/{voice_id}` in FastAPI router so `"prompt-sets"` is never matched as `{voice_id}`.
- Re-recording the same non-`"custom"` `prompt_id` for a voice replaces the previous row idempotently per `(voice_id, prompt_id)`.
- Primary sample changes MUST keep `voice.ref_audio_key`, `voice.ref_transcript`, and `voice.audio_metrics` synchronized for backward compatibility.
- When `sample_id` is omitted in synthesis, preserve exact existing behavior.

## What Changes

- New `PROMPT_SET_V1` SSOT module and `VoiceSample` domain model.
- Additive `voice_samples` table and repository methods.
- New `/api/voices/prompt-sets` and `/api/voices/{voice_id}/samples*` + `/corpus-manifest` endpoints.
- Style-prompt `sample_id` routing in single, preview, and deck synthesis.

## Capabilities

### New Capabilities
- `voice-prompt-bank`: 8-prompt Taiwanese Mandarin phonetic/prosody recording bank, primary reference sync, and `rawtts-corpus-v1` LoRA manifest export.
- `style-prompt-synthesis`: Per-request `sample_id` reference audio/transcript routing for Zero-Shot synthesis.

### Modified Capabilities
- `voice-lifecycle`: Recording Prompt 1 (or any initial sample) transitions `DRAFT` voices to `PREVIEW_READY` and syncs primary reference fields.
