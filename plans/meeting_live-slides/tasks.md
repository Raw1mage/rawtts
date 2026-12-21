# Tasks: RawTTS Live Meeting ASR & Code-Driven Slides (`meeting/live-slides`)

> **Phased Thin-Slice Execution Roadmap**: Milestone 1 delivers a complete, offline-verifiable end-to-end live meeting demo (`會議實錄` tab + mic/tab WebAudio mixer -> WS streaming -> Mock ASR -> Mock/`cmsgw` `a2c` client -> SSE live transcript + sandboxed live slide canvas with fullscreen/HTML export). Milestone 2 wires live cloud streaming ASR with speaker diarization. Milestone 3 hardens `cmsgw` Track B E2EE provisioning and `dockerlab` nginx/compose deployment. Milestone 4 runs final VANS-GATE-2 and real-phone CDP QA.

## Milestone 1: Thin-Slice End-to-End Pipeline (Mock ASR + Mock/`cmsgw` Client + Live Sandboxed Canvas)

- [x] 1.1 Add additive meeting/ASR/`cmsgw`/sanitizer `ErrorCode` values in `backend/app/errors.py` and `cryptography>=43.0` + `websockets>=13.0` in `backend/pyproject.toml` — artifact: backend/app/errors.py, backend/pyproject.toml
- [x] 1.2 Implement `MeetingRepository` protocol and `SQLiteMeetingRepository` (`meetings`, `meeting_utterances`, `meeting_slides`, `meeting_agent_turns`) and wire into `StorageBundle` (`A41`) — artifact: backend/app/storage/meeting_repo.py, backend/app/storage/factory.py
- [x] 1.3 Implement `StreamingAsrProvider` / `StreamingAsrSession` protocols, `TranscriptEvent`, `MockStreamingAsrProvider`, and non-fallback `StreamingAsrRouter` (`A21`, `A2`) — artifact: backend/app/meeting/asr_protocol.py, backend/app/meeting/asr_router.py
- [x] 1.4 Implement `MeetingWsIngestHandler` (`WS /api/meetings/{id}/stream` binary PCM16 header validation, `$XDG_CACHE_HOME/scratch/rawtts-meeting/` WAV spool, `BlobStore` archival, `finally:` cleanup) (`A13`) — artifact: backend/app/meeting/ws_ingest.py
- [x] 1.5 Implement `TranscriptCoalescer` (idle/max-wait/char debounce + `<untrusted_meeting_transcript>` injection framing) and `SlideSanitizer` (strict `SlidePatchBatch` Pydantic validator + HTML/SVG allowlist sanitizer + deck reducer) (`A31`, `A33`) — artifact: backend/app/meeting/coalescer.py, backend/app/meeting/slide_sanitizer.py
- [x] 1.6 Implement `AgentSlideProvider` protocol, `MockSlideAgentProvider`, and `CmsgwExtAgentClient` (Ed25519 5-line plaintext + Track B X25519/HKDF/AES-256-GCM 6-line E2EE, `Content-Length`, zero cookies, `x-opencode-directory`, abort & recovery probe) (`A32`) — artifact: backend/app/meeting/cmsgw_client.py
- [x] 1.7 Implement `MeetingOrchestratorFacade` (per-meeting `asyncio.Lock` turn serialization + SSE fan-out) and FastAPI `create_meeting_router()` wired into `backend/app/main.py` (`A3`, `A4`) — artifact: backend/app/meeting/orchestrator.py, backend/app/meeting/router.py, backend/app/main.py
- [x] 1.8 Implement browser same-origin `AudioWorklet` downsampler (`pcm16-downsampler.js`), dual-source `MeetingAudioCapturer` (`mic` & `mic_and_tab` with video-track drop & `AUDIO_TAB_TRACK_MISSING` fail-fast), and `MeetingAudioStreamer` + `subscribeMeetingEvents` (`A11`, `A12`) — artifact: frontend/public/worklets/pcm16-downsampler.js, frontend/src/lib/meeting-audio.ts, frontend/src/lib/meeting-stream.ts
- [x] 1.9 Implement `SlideStageCanvas` (zero-origin `iframe sandbox=""`, strict CSP, local curated utility CSS, deck strip, auto-follow sovereignty, fullscreen, code inspector drawer), `slide-exporter.ts` (offline `.html` + Print-to-PDF), and `MeetingStudioTab` wired as the `會議實錄` tab in `page.tsx` (`A1`, `A42`, `A43`) — artifact: frontend/src/components/SlideStageCanvas.tsx, frontend/src/lib/slide-exporter.ts, frontend/src/components/MeetingStudioTab.tsx, frontend/src/app/page.tsx
- [x] 1.10 Verify Milestone 1 Thin Slice with deterministic offline `pytest` (`TV-01`..`TV-12` backend/unit coverage) and Next.js production build (`npm run build`) — artifact: backend/tests/test_meeting_live_slides.py, frontend/tests/meeting-live-slides.test.ts

## Milestone 2: Cloud Real-Time Streaming ASR & Speaker Diarization (`A22`, `A23`)

- [x] 2.1 Implement `VertexSttV2StreamingProvider` and `GeminiLiveAsrProvider` with speaker diarization normalization, container-isolated SA credential reading, and zero silent fallback (`A22`) — artifact: backend/app/meeting/asr_vertex.py
- [x] 2.2 Implement `OpenAIRealtimeAsrProvider` (Realtime Transcription WebSocket with server VAD and explicit API-key env guard) (`A23`) — artifact: backend/app/meeting/asr_openai.py
- [x] 2.3 Register cloud adapters in `StreamingAsrRouter` and add mocked transport + non-fallback error tests (`MEETING_ASR_UNCONFIGURED`, `MEETING_ASR_AUTH_FAILED`, `MEETING_ASR_QUOTA_EXCEEDED`) — artifact: backend/app/meeting/asr_router.py, backend/tests/test_meeting_asr_providers.py
- [ ] 2.4 Execute operator-authorized live streaming ASR smoke with chosen primary cloud provider and record latency/diarization evidence — artifact: none (live smoke receipt recorded in handoff/transcript)

## Milestone 3: `cmsgw ext` Track B E2EE Live Integration & `dockerlab` Gateway Hardening

- [x] 3.1 Update `deploy/nginx.conf` with explicit WebSocket (`Upgrade`/`Connection`, `3600s` timeout) for `/rawtts/api/meetings/*/stream` and unbuffered SSE for `/rawtts/api/meetings/*/events`, and extend `deploy/build_check.py` to assert both rules — artifact: deploy/nginx.conf, deploy/build_check.py
- [x] 3.2 Update `deploy/docker-compose.yml` with read-only secret mount hooks for `/run/secrets/` (`cmsgw` Ed25519 key & optional GCP SA JSON; zero secrets in repo) — artifact: deploy/docker-compose.yml
- [ ] 3.3 Operator provisions `cmsgw ext` `session:user` client (`cmsai ext upsert rawtts-meeting-slides` with Track B E2EE) and `0600` key on `dockerlab`, followed by live E2EE round-trip smoke (`POST /api/v2/session` -> `message` -> sanitized slide patch) — artifact: none (operator-run `cmsgw` provisioning & live smoke receipt)

## Milestone 4: Verification, Real-Phone CDP QA & Release Gate (`VANS-GATE-2`)

- [x] 4.1 Run full `python3 scripts/verify_release.py` (`pytest`, `frontend_contract`, `docker_stack`) and verify 100% pass with zero LOC ceiling violations (`plan-validate.ts --placeholders block`) — artifact: scripts/verify_release.py
- [x] 4.2 Run real-phone CDP layout QA (`390x844` DPR 3, `1280x800`) on `會議實錄` tab verifying `headerH <= 64px`, `topChromeH <= 140px`, `overflowX === 0`, `0px` tab height jump, and zero-origin `iframe` isolation — artifact: none (CDP verification screenshots inspected in XDG scratch)
- [ ] 4.3 Complete independent `VANS-GATE-2` milestone verification via `spec_verify_milestone` and present graduation readiness to user — artifact: none (recorded in validation.json via spec_verify_milestone)
