# Errors: RawTTS Live Meeting ASR & Code-Driven Slides (`meeting/live-slides`)

## Outcome Codomain

Every functional module declares its complete terminal and in-progress outcome codomain (`ok`, `failed`, `not-run`, `empty`, `indeterminate`) with explicit emission sites and monotonic freshness tracking (`event_seq` + `emitted_at`) for active streaming states.

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| meeting_audio_capture (A11-A13) | archived_ok | ok | PCM16 stream captured, relayed to ASR, and valid RIFF WAV archived in BlobStore | backend/app/meeting/ws_ingest.py:finalize_session (meeting.state) |
| meeting_audio_capture (A11-A13) | capture_failed | failed | Permission denied, AUDIO_TAB_TRACK_MISSING, malformed binary frame, or WS size/auth limit exceeded | frontend/src/lib/meeting-audio.ts:start / backend/app/meeting/ws_ingest.py:handle_stream (meeting.error) |
| meeting_audio_capture (A11-A13) | capture_empty | empty | WebSocket opened and closed cleanly with zero PCM16 audio frames received; no WAV persisted | backend/app/meeting/ws_ingest.py:finalize_session (meeting.state) |
| meeting_audio_capture (A11-A13) | capture_not_run | not-run | Meeting stayed in created state or aborted before WS hello handshake | backend/app/meeting/router.py:ws_meeting_stream (meeting.state) |
| meeting_audio_capture (A11-A13) | recording_in_progress(event_seq, emitted_at) | indeterminate | Live capture open or client disconnected unexpectedly before final stop flush; carries monotonic event_seq and emitted_at | backend/app/meeting/ws_ingest.py:handle_stream (meeting.state) |
| streaming_asr_pipeline (A21-A23) | transcripts_emitted | ok | Streaming ASR session produced >= 1 finalized diarized utterance persisted to SQLite | backend/app/meeting/orchestrator.py:on_transcript_event (transcript.final) |
| streaming_asr_pipeline (A21-A23) | asr_failed | failed | Provider unconfigured, auth/IAM/API-key rejected, quota exceeded, or upstream stream error (zero silent fallback) | backend/app/meeting/asr_router.py:open_session / asr_vertex.py / asr_openai.py (meeting.error) |
| streaming_asr_pipeline (A21-A23) | no_speech_detected | empty | Streaming ASR session ran cleanly over audio stream and returned zero finalized speech utterances | backend/app/meeting/orchestrator.py:close_asr_session (meeting.state) |
| streaming_asr_pipeline (A21-A23) | asr_not_run | not-run | Meeting paused before audio frames arrived or closed prior to ASR session open | backend/app/meeting/asr_router.py:open_session (meeting.state) |
| streaming_asr_pipeline (A21-A23) | asr_stream_interrupted(event_seq, emitted_at) | indeterminate | Upstream cloud ASR connection dropped mid-meeting after partial delivery; tail utterances may be missing | backend/app/meeting/asr_vertex.py / asr_openai.py (meeting.error) |
| agent_slide_synthesizer (A31-A33) | patches_applied | ok | Serialized agent turn returned valid SlidePatchBatch, passed HTML/SVG allowlist sanitizer, and incremented deck_revision | backend/app/meeting/orchestrator.py:run_agent_turn (slide.updated & agent.status) |
| agent_slide_synthesizer (A31-A33) | agent_turn_failed | failed | cmsgw auth/E2EE/quota/route error, malformed non-JSON agent reply, or 100% rejected patch schema | backend/app/meeting/cmsgw_client.py:send_turn / slide_sanitizer.py:parse_patch_batch (agent.status) |
| agent_slide_synthesizer (A31-A33) | no_slide_changes | empty | Agent turn succeeded and explicitly returned patches: [] (small talk or no new slide content warranted) | backend/app/meeting/orchestrator.py:run_agent_turn (agent.status) |
| agent_slide_synthesizer (A31-A33) | agent_not_run | not-run | Coalescer received zero finalized utterances or turn was aborted prior to dispatch | backend/app/meeting/coalescer.py:flush (agent.status) |
| agent_slide_synthesizer (A31-A33) | agent_timeout_indeterminate(event_seq, emitted_at) | indeterminate | POST /api/v2/session/{id}/message exceeded client timeout; backend probes GET .../message before retrying to avoid duplicate turns | backend/app/meeting/cmsgw_client.py:send_turn (agent.status) |
| slide_stage_and_export (A41-A43) | rendered_or_exported | ok | Sandboxed iframe rendered sanitized slide or offline .html deck exported cleanly | frontend/src/components/SlideStageCanvas.tsx / frontend/src/lib/slide-exporter.ts |
| slide_stage_and_export (A41-A43) | render_or_export_failed | failed | Meeting/slide not found (404), tenant unauthorized (401/403), or SQLite persistence I/O failure | backend/app/meeting/router.py / backend/app/storage/meeting_repo.py |
| slide_stage_and_export (A41-A43) | deck_empty | empty | Meeting exists and loaded cleanly with zero slides yet generated | frontend/src/components/SlideStageCanvas.tsx (empty_deck_placeholder) |
| slide_stage_and_export (A41-A43) | export_not_run | not-run | Export button disabled/skipped because deck has zero slides | frontend/src/lib/slide-exporter.ts:downloadStandaloneDeckHtml |
| slide_stage_and_export (A41-A43) | n/a (deterministic DOM/blob render) | indeterminate | Client-side sandbox srcdoc assembly and local Blob HTML download are synchronous and deterministic | n/a (deterministic DOM/blob render) |

## Error Catalogue

The `failed` and `indeterminate` region mapped to `backend/app/errors.py` (`ErrorCode`), HTTP/WebSocket status codes, and operator/UI recovery paths.

| Code | Condition | Surface | Recovery |
| --- | --- | --- | --- |
| `MEETING_NOT_FOUND` | Unknown `meeting_id` or cross-tenant access attempt | HTTP `404` / WS close `4404` | Verify `meeting_id` and `X-Tenant-Id` header; reload meeting list |
| `MEETING_INVALID_STATE` | Attempting to stream audio into a `completed` or `failed` meeting, or duplicate active WS stream | HTTP `409` / WS close `4409` | Create a new meeting session or close the existing active recorder tab |
| `AUDIO_TAB_TRACK_MISSING` | User selected `mic_and_tab` but shared a screen/tab without audio track | Frontend UI toast + inline banner | Re-start capture and check "Share tab audio" in browser picker, or switch to `現場麥克風` |
| `MEETING_AUDIO_FRAME_INVALID` | Malformed binary frame header, odd byte length, non-monotonic huge jump, or max meeting duration exceeded | WS close `4422` + `meeting.error` SSE | Verify client `pcm16-downsampler.js` framing (`16kHz`, `pcm_s16le`, `<= 64 KiB` chunk) |
| `MEETING_ASR_UNCONFIGURED` | Requested `asr_provider` (`vertex-stt-v2`, `gemini-live`, `openai-realtime`) missing required container secrets/env | HTTP `501` / `meeting.error` SSE | Mount container-readable credentials or select a configured provider (never silently falls back) |
| `MEETING_ASR_AUTH_FAILED` | Cloud ASR rejected Service Account / OAuth token / API key (`401`/`403`) | HTTP `502` / `meeting.error` SSE | Verify GCP SA IAM roles (`roles/speech.client` / `roles/aiplatform.user`) or `RAWTTS_OPENAI_API_KEY` |
| `MEETING_ASR_QUOTA_EXCEEDED` | Cloud ASR returned `429` or quota exhaustion | HTTP `429` / `meeting.error` SSE | Pause recording, inspect cloud billing/quota, and retry explicitly (no silent provider swap) |
| `MEETING_ASR_STREAM_ERROR` | Upstream cloud ASR WS/gRPC transport error or abrupt closure | `meeting.error` SSE (`indeterminate` if partial data saved) | Archived WAV remains available; allow manual retry or post-meeting recovery |
| `CMSGW_UNCONFIGURED` | `agent_provider="cmsgw"` requested without `RAWTTS_CMSGW_BASE_URL`, `CLIENT_ID`, `ED25519_KEY_PATH`, or required E2EE server pubkey | HTTP `501` / `agent.status` SSE | Complete `cmsgw ext upsert` and mount `0600` Ed25519 key in `/run/secrets/` |
| `CMSGW_AUTH_OR_E2EE_FAILED` | `cmsgw` returned `400 EXT_COOKIE_FORBIDDEN` / `EXT_E2EE_DECRYPT_FAILED`, `401 EXT_SIG_*`, or `403 EXT_CIDR_DENIED` / `EXT_CAPABILITY_DENIED` / `EXT_E2EE_REQUIRED` | HTTP `502` / `agent.status` SSE | Verify NTP clock (±30 s), pinned `X-Ext-Kid`/`X25519` key, CIDR allowlist, and `session:user` grant |
| `CMSGW_QUOTA_EXCEEDED` | `cmsgw` returned `429 EXT_QUOTA_EXCEEDED` | HTTP `429` / `agent.status` SSE | Honor `Retry-After` backoff and pause automatic coalescing until quota resets |
| `CMSGW_TURN_TIMEOUT_INDETERMINATE` | `POST /api/v2/session/{id}/message` exceeded `turn_timeout_sec` | `agent.status=indeterminate` SSE | Probe `GET /api/v2/session/{id}/message` to reconcile turn result or invoke `POST .../abort` before next batch |
| `SLIDE_PATCH_SCHEMA_INVALID` | Agent returned unparseable JSON, invalid `action`, >12 patches, or >64 KiB slide payload | `agent.status=failed` SSE (deck state preserved unchanged) | Log raw turn diagnostics (secret-redacted); keep previous `deck_revision` intact; allow manual retry |
| `SLIDE_MARKUP_SANITIZED` | Backend sanitizer stripped forbidden tag (`<script>`, `<iframe>`, `on*`, external `http:` URI) from agent HTML/SVG | Non-blocking audit warning stored on `meeting_agent_turns` + `slide.updated` metadata | Safe sanitized slide still renders inside zero-origin `iframe`; audit log surfaces violation count |
