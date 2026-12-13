# Tasks: voice_prompt-bank-recording

## Phase 1: Specification & SSOT
- [x] 1.1 Initialize `plans/voice_prompt-bank-recording/` (`proposal.md`, `spec.md`, `design.md`, `tasks.md`, `idef0.json`)
- [x] 1.2 Create `backend/app/voices/prompt_sets.py` with `PROMPT_SET_VERSION = "v1"` and exact 8 `PROMPT_SET_V1` items

## Phase 2: Storage & Domain Models
- [x] 2.1 Add `VoiceSample` Pydantic model to `backend/app/models.py`
- [x] 2.2 Add `voice_samples` table + `VoiceRepository` / `SQLiteVoiceRepository` methods (`list_samples`, `get_sample`, `upsert_prompt_sample`, `set_primary_sample`, `delete_sample`) in `backend/app/storage/repository.py`

## Phase 3: Voice Sample Ingest & REST API
- [x] 3.1 Add `AudioIngestService.ingest_prompt_sample` in `backend/app/voices/ingest.py`
- [x] 3.2 Add sample management & corpus manifest methods in `backend/app/voices/service.py`
- [x] 3.3 Register `/api/voices/prompt-sets` (before `/voices/{voice_id}`), `/api/voices/{voice_id}/samples`, `/primary`, `DELETE`, and `/corpus-manifest` in `backend/app/voices/router.py`

## Phase 4: Style-Prompt Synthesis Routing & Verification
- [x] 4.1 Thread optional `sample_id` through `SynthesizeBody`, `SynthesizeDeckBody`, `SynthesisFacade`, `DeckBatchService`, and response payloads
- [x] 4.2 Add comprehensive tests in `backend/tests/test_prompt_bank.py` and run full `pytest backend/tests/ -v`

## Phase 5: MCP Style-Sample Exposure
- [x] 5.1 Expose recorded `samples[]` in MCP `tts_list_voices` and thread `sample_id` through `tts_synthesize` and `tts_synthesize_deck` (`DD-4`) — artifact: backend/app/mcp/server.py
- [x] 5.2 Add MCP `sample_id` listing and synthesis tests — artifact: backend/tests/test_prompt_bank.py
