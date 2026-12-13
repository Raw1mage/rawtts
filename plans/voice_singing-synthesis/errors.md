# Errors: RawTTS Custom-Voice Singing Synthesis Workflow (Phase 3A & 3B)

## Outcome Codomain

Every functional module declares the complete 5-class outcome codomain (`ok`, `failed`, `not-run`, `empty`, `indeterminate`). Asynchronous `SINGING_COVER` and `SONG_GENERATE` jobs emit monotonic `progress_seq` integers and ISO-8601 `updated_at` timestamps while `queued` or `running`, so callers never confuse absent, empty, failed, or indeterminate states.

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `A1:singing_cover_ingest` | `ok` | ok | Song audio validated, voice reference resolved, BS-RoFormer split dry vocals + accompaniment, and key alignment staged 48kHz scratch WAVs | `backend/app/singing/cover_service.py:SingingCoverFacade.run_cover` |
| `A1:singing_cover_ingest` | `failed` | failed | BS-RoFormer (`:7736` via `:8110 /singing/separate/jobs`) returned non-200, corrupt stem WAVs, or `409 WORKLOAD_INFLIGHT` / `503` VRAM lease rejection (`SINGING_GPU_BUSY`) | `backend/app/singing/providers/separator.py:SeparatorRouter.separate` |
| `A1:singing_cover_ingest` | `not-run` | not-run | Blocked at preflight by `VOICE_REFERENCE_MISSING` (`409`), bad MIME/size/duration, or invalid pitch shift before touching GPU | `backend/app/singing/validator.py:SingingRequestValidator.validate_cover` |
| `A1:singing_cover_ingest` | `empty` | empty | BS-RoFormer completed cleanly, but dry vocal RMS fell below `-55 dBFS` (pure instrumental; `SINGING_NO_VOCALS_DETECTED`, SVC skipped) | `backend/app/singing/pitch_align.py:VocalPitchAligner.align` |
| `A1:singing_cover_ingest` | `indeterminate` | indeterminate | Upstream BS-RoFormer HTTP request timed out after dispatch with unknown remote lease state; never auto-retried | `backend/app/singing/providers/separator.py:LlmserverSeparatorProvider.separate` |
| `A2:singing_svc_remix` | `ok` | ok | SoulX-Singer-SVC converted vocal stem at 48kHz PCM and `ffmpeg` mastered `-14 LUFS` `mix.wav` + verified stems | `backend/app/singing/mixer.py:StemRemixMaster.master` |
| `A2:singing_svc_remix` | `failed` | failed | SoulX-Singer-SVC (`:7737` via `:8110 /singing/svc/jobs`) returned CUDA OOM, `409 WORKLOAD_INFLIGHT` / `503` VRAM busy (`SINGING_GPU_BUSY`), corrupt PCM header, or bounded `ffmpeg` loudnorm failed (`SINGING_MIX_FAILED`) | `backend/app/singing/providers/soulx_client.py:LlmserverSoulXSvcProvider.convert` |
| `A2:singing_svc_remix` | `not-run` | not-run | Rejected prior to dispatch due to unconfigured provider (`501 SINGING_PROVIDER_UNCONFIGURED`) or unimplemented Phase 3C engine (`501 SINGING_ENGINE_NOT_IMPLEMENTED`) | `backend/app/singing/providers/svc.py:SingingProviderRouter.resolve` |
| `A2:singing_svc_remix` | `n/a (A13 gates empty vocal stems before SVC)` | empty | Empty vocal stems settle at `A13` (`SINGING_NO_VOCALS_DETECTED`) and never enter `A2` | `n/a (A13 gates empty vocal stems before SVC)` |
| `A2:singing_svc_remix` | `indeterminate` | indeterminate | Upstream `SoulX-Singer-SVC` call timed out after dispatch (`SINGING_UPSTREAM_TIMEOUT`); remote GPU state unknown; caller reconciles before retry | `backend/app/singing/providers/soulx_client.py:LlmserverSoulXSvcProvider.convert` |
| `A3:song_composer` | `ok` | ok | `ACE-Step-1.5` generated `base_song.wav` and settled directly (`base_only`) or bridged cleanly into `A1->A2` (`voice_cloned`) | `backend/app/singing/song_service.py:SongGenerationFacade.run_song` |
| `A3:song_composer` | `failed` | failed | `ACE-Step-1.5` (`:7738` via `:8110 /acestep/*`) returned `409 WORKLOAD_INFLIGHT` / `503` VRAM busy (`SINGING_GPU_BUSY`), generation error (`SINGING_COMPOSE_FAILED`), or unreadable audio | `backend/app/singing/providers/composer.py:ComposerRouter.compose` |
| `A3:song_composer` | `not-run` | not-run | Blocked at preflight by invalid lyrics/style/duration (`422 INVALID_LYRICS_PROMPT`), missing voice reference for `voice_cloned` (`409 VOICE_REFERENCE_MISSING`), or unconfigured cloud provider (`501`) | `backend/app/singing/lyrics.py:LyricsPromptValidator.validate` |
| `A3:song_composer` | `empty` | empty | `voice_cloned` generated a pure-instrumental `base_song.wav` with zero vocal stem detected after separation (`SINGING_NO_VOCALS_DETECTED`; `base_song_url` still preserved) | `backend/app/singing/pipeline_bridge.py:SongVoiceSwapBridge.run_swap` |
| `A3:song_composer` | `indeterminate` | indeterminate | `ACE-Step-1.5` or `dginfra-batch` song task timed out after dispatch with unknown remote completion state; never auto-retried | `backend/app/singing/providers/composer.py:LlmserverAceStepProvider.compose` |
| `A4:singing_storage_mcp` | `ok` | ok | `SingingRepository` persisted job/artifacts with SHA-256 and REST/SSE/MCP returned signed `/blobs/{token}` URLs (zero Base64) | `backend/app/storage/singing_repo.py:SQLiteSingingRepository.record_artifacts` |
| `A4:singing_storage_mcp` | `failed` | failed | `BlobStore` write/SHA-256 integrity mismatch or SQLite WAL persistence failure | `backend/app/storage/singing_repo.py:SQLiteSingingRepository.record_artifacts` |
| `A4:singing_storage_mcp` | `not-run` | not-run | Caller failed Bearer authentication (`401`), tenant check, or queried unknown `singing_job_id` (`404 SINGING_JOB_NOT_FOUND`) | `backend/app/singing/router.py:get_singing_job` |
| `A4:singing_storage_mcp` | `empty` | empty | `GET /api/voices/{id}/singing-covers` or `GET /api/voices/{id}/song-generations` succeeded with `0` jobs | `backend/app/singing/router.py:list_singing_jobs` |
| `A4:singing_storage_mcp` | `indeterminate` | indeterminate | Propagated verbatim when underlying `A1`/`A2`/`A3` job settled as `indeterminate` (`SINGING_UPSTREAM_TIMEOUT`) | `backend/app/mcp/singing_tools.py:register_singing_mcp_tools` |

## Error Catalogue

| Code | HTTP Status | Outcome | Condition | Recovery |
| ---- | ----------- | ------- | --------- | -------- |
| `CONSENT_MISSING` | `409` | `not-run` | *(Retired 2026-12-13; enum retained for backward compatibility)* Previously enforced spoken-consent gate | No longer raised on singing endpoints |
| `VOICE_REFERENCE_MISSING` | `409` | `not-run` | Target voice has 0 usable 10–30s reference audio samples | Record or upload at least one clean voice sample |
| `SINGING_UNSUPPORTED_MEDIA` | `400` | `not-run` | Uploaded file MIME type or `ffprobe` container is outside allowlist (`wav`, `mp3`, `m4a`, `flac`, `ogg`) | Re-export audio in a supported format and re-upload |
| `SINGING_FILE_TOO_LARGE` | `413` | `not-run` | Uploaded song exceeds `DEFAULT_MAX_SONG_BYTES` (`100 MiB`) | Trim or transcode source audio under 100 MiB |
| `SINGING_DURATION_OUT_OF_RANGE` | `422` | `not-run` | Uploaded song exceeds `600s` or requested `duration_sec` is outside `15..240s` | Adjust duration within bounds |
| `INVALID_PITCH_SHIFT` | `422` | `not-run` | `semi_tone_shift` outside `[-12, +12]` or mix gain outside allowed dB bounds | Provide valid integer semitone shift and gain values |
| `INVALID_LYRICS_PROMPT` | `422` | `not-run` | Lyrics shorter than 4 or longer than 4000 chars, or missing `style_prompt` | Provide non-empty lyrics and style prompt |
| `SINGING_NO_VOCALS_DETECTED` | `200` (job settled) | `empty` | Separated vocal stem RMS `< -55 dBFS` (pure instrumental); SVC skipped cleanly | Upload a track with lead vocals or use `mode="base_only"` |
| `SINGING_GPU_BUSY` | `503` | `failed` | `llmserver` `:8110` / `gpu_control.rs` returned `409 WORKLOAD_INFLIGHT` (active `voxcpm` `:7735` or singing sidecar in-flight) or `503` VRAM lease contention (pinned models never evicted; zero silent fallback) | Retry once active GPU lease releases or `idle_sweeper` reclaims VRAM, or route `xl-4b` via `POST /train/jobs` / `dginfra-batch` |
| `SINGING_PROVIDER_UNCONFIGURED` | `501` | `not-run` | Requested provider (`dginfra-batch` or `http-worker`) lacks required runtime configuration | Configure satellite URL/credentials or select a configured provider |
| `SINGING_ENGINE_NOT_IMPLEMENTED` | `501` | `not-run` | Request targets a Phase 3C engine (`rvc-v2`) before Phase 3C adapter lands | Omit `checkpoint_id` to use Phase 3A Zero-Shot `SoulX-Singer-SVC` |
| `SINGING_SEPARATION_FAILED` | `502` | `failed` | `BS-RoFormer` satellite failed or returned unreadable stems | Inspect `llmserver` separator logs and verify source audio |
| `SINGING_SVC_FAILED` | `502` | `failed` | `SoulX-Singer-SVC` satellite returned CUDA OOM, non-200, or invalid PCM header | Check satellite health/VRAM and retry |
| `SINGING_COMPOSE_FAILED` | `502` | `failed` | `ACE-Step-1.5` satellite failed composition or returned unreadable audio | Check `acestep-api` health and lyrics/style payload |
| `SINGING_MIX_FAILED` | `500` | `failed` | Bounded `ffmpeg` loudnorm/remix subprocess failed or timed out (`>= 180s`) | Inspect scratch audio integrity and `ffmpeg` stderr |
| `SINGING_UPSTREAM_TIMEOUT` | `504` (job settled) | `indeterminate` | Upstream `:8110` async job submit/poll/download (`30–60s` proxy timeout) timed out after dispatch; remote GPU state unknown | Do not blind-retry; inspect satellite job state (`/singing/*/jobs/{id}` or `/acestep/query_result`) and lease health first |
| `SINGING_JOB_NOT_FOUND` | `404` | `not-run` | Unknown `singing_job_id` or tenant mismatch | Verify `singing_job_id` and tenant scope |

## Zero-Fallback & Pinned-Service Safety Invariants

1. **Zero Silent Fallback**: Failure or contention on `http-worker` or `dginfra-batch` MUST NEVER silently degrade to `mock` providers.
2. **Zero Unapproved Pinned Eviction & Zero Global TTS Lock Contention**: Interactive singing inference runs across split `light_coexistent` sidecars (`:7736` `bs_roformer`, `:7737` `soulx_singer`, `:7738` `ace_step`) under persistent `pin_on_start = true` in `config/llmserver.toml` (`llamacpp_qwen3vl_8b` `:7734` and `cosyvoice2` `:7733` never evicted), `inflight` tracking (`409 WORKLOAD_INFLIGHT` protecting active `:7735`+ containers), and per-driver `idle_unload_secs` reclamation, verified by RTX 3090 `Gate S1`/`Gate S2`. All `:8110` singing/music routes use `multipart/form-data` (`100 MiB` cap) async jobs and NEVER acquire `deploy/fish-speech/adapter/app.py`'s global TTS `gpu_lock`.
3. **Zero `/tmp` Scratch**: All temporary audio stems reside strictly in `$XDG_CACHE_HOME/scratch/rawtts-singing/<sjob_id>/` (`0700`) and are deleted in `finally:` blocks.
