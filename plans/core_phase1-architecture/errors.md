# Errors: RawTTS Phase 1 Architecture

## Outcome Codomain

Every functional module declares the complete set of terminal and in-flight outcomes it can emit. In-progress outcomes (`queued`, `running`) carry a monotonic `progress_seq` integer and ISO-8601 `updated_at` timestamp so callers detect stalls without guessing.

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `A1:voice_ingest` | `ok` | ok | Consent and reference WAV validated, normalized to `-23 LUFS`, persisted, voice moved to `PREVIEW_READY` | `backend/app/voices/ingest.py:AudioIngestService.ingest_clip` |
| `A1:voice_ingest` | `failed` | failed | Audio violated format, duration, clipping, SNR, or consent rules (`AUDIO_*` / `INVITE_*`) | `backend/app/voices/ingest.py:AudioIngestService.ingest_clip` |
| `A1:voice_ingest` | `not-run` | not-run | Skipped because invite token was expired, revoked, or already consumed before audio decode | `backend/app/voices/service.py:VoiceService.validate_invite` |
| `A1:voice_ingest` | `empty` | empty | Uploaded WAV contained pure silence after VAD trimming (0 active speech frames) | `backend/app/voices/ingest.py:AudioIngestService.ingest_clip` |
| `A1:voice_ingest` | `n/a (synchronous deterministic PCM analysis)` | indeterminate | Audio checks are purely deterministic over uploaded bytes and always settle | `n/a (synchronous deterministic PCM analysis)` |
| `A2:synthesis_router` | `ok` | ok | Satellite provider produced valid WAV/MP3 with non-zero duration, stored and signed | `backend/app/synthesis/providers/router.py:InferenceRouter.synthesize` |
| `A2:synthesis_router` | `failed` | failed | Provider refused request, returned corrupt audio, or failed health/backend capability check | `backend/app/synthesis/providers/router.py:InferenceRouter.synthesize` |
| `A2:synthesis_router` | `not-run` | not-run | Voice not `PUBLISHED`, quota exhausted, or text normalization produced invalid control input | `backend/app/synthesis/service.py:SynthesisFacade.synthesize_single` |
| `A2:synthesis_router` | `empty` | empty | Input text contained only whitespace or pause tags with zero speakable segments | `backend/app/synthesis/normalizer.py:TaiwanTextNormalizer.normalize` |
| `A2:synthesis_router` | `indeterminate` | indeterminate | Remote GPU satellite (`http-worker` / `dginfra-batch`) timed out after dispatch with unknown remote compute state; caller MUST reconcile before retry (`progress_seq` frozen) | `backend/app/synthesis/providers/router.py:InferenceRouter.synthesize` |
| `A2:deck_batch` | `ok` | ok | All slides synthesized, exact `duration_sec` and `.srt` computed, ZIP archive and manifest stored | `backend/app/synthesis/deck_batch.py:DeckBatchService.execute_batch` |
| `A2:deck_batch` | `failed` | failed | One or more slides failed synthesis or archive packaging failed; failed slide IDs reported explicitly | `backend/app/synthesis/deck_batch.py:DeckBatchService.execute_batch` |
| `A2:deck_batch` | `not-run` | not-run | Rejected at preflight due to unpublished voice, unauthorized caller, or slide count `> 200` | `backend/app/synthesis/deck_batch.py:DeckBatchService.submit_batch` |
| `A2:deck_batch` | `empty` | empty | Submitted slide list contained zero speakable slides after filtering empty speaker notes | `backend/app/synthesis/deck_batch.py:DeckBatchService.submit_batch` |
| `A2:deck_batch` | `indeterminate` | indeterminate | Batch worker lost heartbeat or transport during GPU execution; job holds last `progress_seq` until reconciled | `backend/app/synthesis/deck_batch.py:DeckBatchService.execute_batch` |
| `A3:blob_store` | `ok` | ok | Blob written or streamed with verified SHA-256 and valid HMAC/SigV4 signature | `backend/app/storage/blob_store.py:LocalBlobStore.get_blob` |
| `A3:blob_store` | `failed` | failed | I/O failure, checksum mismatch, expired/invalid signature, or path traversal blocked | `backend/app/storage/blob_store.py:LocalBlobStore.get_blob` |
| `A3:blob_store` | `not-run` | not-run | Request rejected by auth/signature middleware prior to filesystem or S3 access | `backend/app/api/rest.py:download_signed_blob` |
| `A3:blob_store` | `empty` | empty | Listed prefix returned 0 objects (e.g., new voice with no prior clips) | `backend/app/storage/blob_store.py:LocalBlobStore.list_prefix` |
| `A3:blob_store` | `n/a (local POSIX / bounded S3 request)` | indeterminate | Storage operations use bounded timeouts and verify checksums deterministically | `n/a (local POSIX / bounded S3 request)` |
| `A4:mcp_server` | `ok` | ok | Authenticated MCP tool completed and returned structured JSON with signed asset URLs | `backend/app/mcp/server.py:register_mcp_tools` |
| `A4:mcp_server` | `failed` | failed | Tool validation error, domain error, or downstream provider error mapped to typed MCP error envelope | `backend/app/mcp/server.py:register_mcp_tools` |
| `A4:mcp_server` | `not-run` | not-run | HTTP `401` / `403` auth failure rejected before MCP tool invocation | `backend/app/api/rest.py:verify_bearer_token` |
| `A4:mcp_server` | `empty` | empty | `tts_list_voices` succeeded with `0` published voices matching filter | `backend/app/mcp/server.py:tts_list_voices` |
| `A4:mcp_server` | `indeterminate` | indeterminate | Propagated verbatim when underlying `tts_job_status` reports satellite `indeterminate` state (`progress_seq` included) | `backend/app/mcp/server.py:tts_job_status` |

## Error Catalogue

The `failed` and `not-run` regions of the codomain above, mapped to HTTP/MCP surfaces and recovery actions.

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `AUTH_UNAUTHORIZED` | Missing, malformed, or unknown Bearer API key on REST or `/mcp` | HTTP `401` JSON / MCP transport error | Supply valid `Authorization: Bearer <key>` token |
| `INVITE_NOT_FOUND` | Unknown recording invite token | HTTP `404` JSON | Operator mints a new recording invite link |
| `INVITE_EXPIRED` | Recording invite past `expires_at` or explicitly revoked | HTTP `410` JSON | Operator mints a fresh recording invite link |
| `AUDIO_FORMAT_UNSUPPORTED` | Uploaded audio is not valid 16-bit/24-bit PCM WAV (`>= 16kHz`) | HTTP `422` JSON | Re-record via Web Studio WAV recorder or convert to PCM WAV |
| `AUDIO_TOO_SHORT` | Reference clip active duration `< 5.0s` or `> 30.0s` | HTTP `422` JSON | Re-record 10–15 seconds of clear speech |
| `AUDIO_CLIPPED` | Audio hits digital full scale (`>= 0.99`) across `> 5` consecutive samples | HTTP `422` JSON | Lower microphone input gain and re-record |
| `AUDIO_LOW_SNR` | Estimated signal-to-noise ratio `< 18 dB` | HTTP `422` JSON | Move to quieter room, close fan/AC, re-run 3s ambient check |
| `CONSENT_MISSING` | Publish attempted without verified spoken consent recording | HTTP `409` JSON | Complete consent phrase recording before publishing |
| `VOICE_NOT_PUBLISHED` | Synthesis requested for a `DRAFT` or `ARCHIVED` voice | HTTP `409` JSON / MCP typed error | Publish the voice release or select a `PUBLISHED` `voice_id` |
| `BLOB_SIGNATURE_INVALID` | Missing, tampered, expired HMAC signature or path traversal attempt | HTTP `403` JSON | Re-query tool/API to obtain a fresh signed download URL |
| `PROVIDER_UNAVAILABLE` | Configured `http-worker` or `dginfra-batch` endpoint unreachable or unhealthy | HTTP `503` JSON / MCP typed error | Check satellite container health on `dockerlab` or `dginfra-cli` quota |
| `PROVIDER_BACKEND_UNSUPPORTED` | Selected provider (`vgpumcp-slot`) does not yet have a registered TTS backend | HTTP `501` JSON / MCP typed error | Switch `RAWTTS_INFERENCE_PROVIDER` to `http-worker` / `dginfra-batch` / `mock`, or register a TTS backend in `vgpumcp` via BRNS |
| `PROVIDER_TIMEOUT_INDETERMINATE` | Remote GPU request timed out after dispatch with unknown remote execution state | HTTP `504` JSON / `status=indeterminate` | Inspect job/satellite ledger before retrying; never auto-retry blindly |
| `QUOTA_EXCEEDED` | Tenant exceeded configured daily synthesis characters or batch concurrency cap | HTTP `429` JSON / MCP typed error | Wait for quota window reset or increase tenant quota |
