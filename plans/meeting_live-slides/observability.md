# Observability: RawTTS Live Meeting ASR & Code-Driven Slides (`meeting/live-slides`)

## Events

All live meeting events fan out over `GET /api/meetings/{meeting_id}/events` (SSE) using a monotonic per-meeting `event_seq` (`id: <event_seq>`) and UTC ISO-8601 `emitted_at` timestamp, plus structured JSON backend logs (strictly secret-free: zero Ed25519 keys, zero OAuth/API tokens, zero raw audio base64).

- **`meeting.state`** (`backend/app/meeting/orchestrator.py`): Emitted on every meeting lifecycle transition (`created -> recording -> paused -> finalizing -> completed | failed`), carrying `status`, `duration_ms`, `deck_revision`, `audio_download_url` (when archived), and `event_seq`.
- **`transcript.partial`** (`backend/app/meeting/orchestrator.py`): Emitted on intermediate low-latency ASR hypotheses (`utterance_id`, `speaker_label`, `start_ms`, `end_ms`, `text`, `confidence`, `is_final: false`). Never written to SQLite; rendered in the pinned live caption bar.
- **`transcript.final`** (`backend/app/meeting/orchestrator.py`): Emitted after persisting a finalized diarized utterance to `meeting_utterances` (`utterance_id`, `seq`, `speaker_label`, `start_ms`, `end_ms`, `text`, `confidence`, `is_final: true`).
- **`agent.status`** (`backend/app/meeting/orchestrator.py`): Emitted on every coalescer/agent turn state change (`idle | coalescing | running | ok | empty | failed | aborted | indeterminate`), carrying `turn_id`, `turn_seq`, `pending_utterances`, `cmsgw_session_id` (opaque ID only), `latency_ms`, `patches_applied`, `sanitization_warnings_count`, and `error_code`.
- **`slide.updated`** (`backend/app/meeting/orchestrator.py`): Emitted after `SlideSanitizer` + `SQLiteMeetingRepository` commit a valid patch batch, carrying `deck_revision`, `applied_ops[]`, `changed_slide_ids[]`, `slides[]` (full ordered active sanitized deck snapshot for zero-drift reconciliation), and `sanitization_warnings[]`.
- **`meeting.error`** (`backend/app/meeting/ws_ingest.py`, `asr_router.py`, `orchestrator.py`): Emitted on typed non-fallback ASR, WS framing, or `cmsgw` errors with `outcome`, `error_code`, `error_message`, and `recoverable: bool`.
- **Structured Audit Log (`meeting.sanitizer.strip`)** (`backend/app/meeting/slide_sanitizer.py`): Emitted at `WARNING` whenever forbidden tags, `on*` handlers, or external URIs are stripped from an agent slide patch (`meeting_id`, `turn_id`, `slide_id`, `stripped_rules[]`).

## Metrics

Additive counters and histograms registered on RawTTS's existing `MetricsRegistry` (`GET /metrics` Prometheus exposition format):

- `rawtts_meetings_active_gauge{asr_provider,agent_provider}`: Number of currently open live meeting WS/orchestrator sessions.
- `rawtts_meeting_audio_bytes_total{source_mode}`: Total validated PCM16 bytes ingested over `WS /api/meetings/{id}/stream`.
- `rawtts_meeting_ws_dropped_frames_total{reason}`: Count of client-reported backpressure drops or server-rejected invalid frames.
- `rawtts_meeting_asr_events_total{asr_provider,kind}`: Count of emitted `partial`, `final`, and `error` streaming ASR events.
- `rawtts_meeting_asr_latency_ms_bucket{asr_provider}`: Histogram of time from audio chunk receipt to finalized utterance emission.
- `rawtts_meeting_agent_turns_total{agent_provider,outcome}`: Count of slide synthesis turns partitioned by `ok | empty | failed | aborted | indeterminate`.
- `rawtts_meeting_agent_turn_duration_ms_bucket{agent_provider,e2ee_mode}`: Histogram of `cmsgw ext` round-trip latency per slide patch turn.
- `rawtts_meeting_slide_sanitization_strips_total{rule}`: Counter of stripped XSS/external-URI violations (`forbidden_tag`, `event_handler_attr`, `forbidden_uri`, `forbidden_css`).
- `rawtts_meeting_exports_total{format}`: Count of standalone `.html` deck exports triggered by operators.
