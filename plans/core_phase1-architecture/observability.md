# Observability: RawTTS Phase 1 Architecture

## Events

All backend services emit structured JSON logs to `stdout` (compatible with Dockerlab log collection) carrying `ts`, `level`, `event`, `request_id`, `tenant_id`, and `voice_id` / `job_id`. Credentials, Bearer tokens, raw invite secrets, and raw audio bytes are strictly redacted.

| Event Name | Source Module | Fields | Purpose |
| --- | --- | --- | --- |
| `voice.created` | `backend/app/voices/service.py` | `voice_id`, `tenant_id`, `language_tags` | Track new voice onboarding |
| `invite.minted` | `backend/app/voices/service.py` | `invite_id`, `voice_id`, `expires_at` | Audit no-login recording link creation (token never logged) |
| `audio.ingest.completed` | `backend/app/voices/ingest.py` | `voice_id`, `outcome`, `duration_sec`, `snr_db`, `lufs`, `error_code` | Monitor recording quality pass/fail rates |
| `voice.published` | `backend/app/voices/publisher.py` | `voice_id`, `release_version` | Record immutable release promotion |
| `synthesis.dispatched` | `backend/app/synthesis/providers/router.py` | `job_id`, `voice_id`, `provider`, `char_count`, `segment_count` | Trace GPU satellite routing and load |
| `synthesis.settled` | `backend/app/synthesis/providers/router.py` | `job_id`, `provider`, `outcome`, `latency_ms`, `audio_duration_sec`, `error_code` | Measure RTF, cold-start latency, and satellite failure modes |
| `deck_batch.progress` | `backend/app/synthesis/deck_batch.py` | `job_id`, `progress_seq`, `completed_items`, `total_items`, `status` | Drive SSE UI updates and detect stalled batch jobs |
| `mcp.tool.invoked` | `backend/app/mcp/server.py` | `tool_name`, `tenant_id`, `voice_id`, `outcome`, `latency_ms` | Audit external agent usage across sessions |
| `security.auth.rejected` | `backend/app/api/rest.py` | `surface` (`rest`/`mcp`/`blob`), `reason`, `remote_ip` | Detect unauthorized access or signature tampering |
| `satellite.dginfra.lifecycle` | `backend/app/synthesis/providers/router.py` | `job_id`, `container_id`, `action` (`preflight`/`launch`/`heartbeat`/`teardown`/`reconcile`), `su_balance` | Enforce `dginfra-discipline` SU conservation and zero orphan containers |

## Metrics

Exposed via `GET /metrics` (Prometheus text format or JSON health summary at `GET /health`):

- **`rawtts_http_requests_total{route, method, status}`**: Counter for REST, Playground, blob download, and `/mcp` traffic.
- **`rawtts_synthesis_latency_seconds{provider, kind}`**: Histogram covering end-to-end synthesis latency and satellite cold-start tail (`p50`, `p95`, `p99`).
- **`rawtts_synthesis_rtf{provider}`**: Real-Time Factor (`compute_seconds / audio_duration_sec`) for capacity planning across `http-worker` and `dginfra-batch`.
- **`rawtts_audio_ingest_outcomes_total{outcome, error_code}`**: Counter tracking ambient noise / clipping rejections vs accepted recordings.
- **`rawtts_mcp_deck_slides_total{outcome}`**: Counter of slides synthesized via `tts_synthesize_deck`.
- **`rawtts_active_jobs_gauge{kind, provider}`**: Gauge of currently queued/running synthesis jobs.
- **`rawtts_satellite_health_status{provider}`**: Gauge (`1=ready`, `0=unavailable`, `-1=unsupported_slot`) checked by `/health`.
