# Proposal: RawTTS Live Meeting ASR & Code-Driven Slides (`meeting/live-slides`)

## Why

RawTTS currently focuses on voice cloning, long-audio corpus preparation, LoRA training, and AI singing synthesis across four studio tabs (`聲線列表`, `語料工作台`, `模型訓練`, `AI 翻唱`). Teams conducting live product reviews, technical architecture meetings, or bilingual (Traditional Chinese / English code-switching) briefings still have to record audio externally, wait for post-hoc transcription, and manually assemble presentation decks after the meeting ends.

By extending RawTTS with a real-time **Meeting Recording → Low-Latency Streaming ASR (with Speaker Diarization) → Downstream CMSAI Agent via `cmsgw ext` (`a2c`) → Live Code-Driven Slides** workflow, RawTTS becomes an interactive meeting studio that turns live spoken discussion into structured, visual, code-driven slides in real time—without holding GPU VRAM in the Control Plane or coupling slide intelligence to hardcoded LLM vendor SDKs.

## What Changes

1. **New Top-Level Studio Tab (`會議實錄`) & Dual-Source WebAudio Capture (`A1`)**:
   - Add a fifth workspace tab (`"meeting"` / `會議實錄`) in `frontend/src/app/page.tsx` following the utilitarian minimalist `frontend-design` standard (full-bleed compact layout, event-driven SSE updates, zero `setInterval`, mobile chrome `<= 64px`).
   - Support two browser audio capture modes: **現場麥克風** (`getUserMedia({ audio: true })`) and **線上會議混音（麥克風 + 瀏覽器分頁/系統音訊）** (`getUserMedia` + `getDisplayMedia({ audio: true, video: true })`, immediately stopping and dropping the unused video track, mixed through `AudioContext` + same-origin `AudioWorkletNode` downsampling to `16kHz` mono `PCM16`).
   - Stream framed PCM16 chunks over `WS /api/meetings/{meeting_id}/stream` to FastAPI, tee audio to the active streaming ASR session, and archive the full recording as a WAV object in `BlobStore` upon stop.
2. **Pluggable Cloud Real-Time Streaming ASR with Speaker Diarization (`A2`)**:
   - Introduce `StreamingAsrProvider` / `StreamingAsrSession` protocols behind a non-fallback `StreamingAsrRouter` (`mock`, `vertex-stt-v2`, `gemini-live`, `openai-realtime`).
   - Emit incremental `transcript.partial` and finalized diarized `transcript.final` events (`speaker_label`, `start_ms`, `end_ms`, `is_final`, `text`, `confidence`) with explicit container credential boundaries and zero silent provider switching.
3. **Downstream Agent Integration via `cmsgw ext` (`a2c`) (`A3`)**:
   - Integrate RawTTS backend as a registered `cmsgw ext` external client using the narrow `session:user` capability (Ed25519 5-line plaintext signing and Track B X25519 + HKDF-SHA256 + AES-256-GCM 6-line bidirectional E2EE, mandatory `Content-Length`, zero cookies, `x-opencode-directory` project binding).
   - Add an incremental transcript coalescer (utterance/time/token debounce window + per-meeting turn serialization lock), untrusted-data framing around raw speech to neutralize spoken prompt injection, a strict `SlidePatchBatch` JSON output contract (`upsert | reorder | delete`), and a deterministic `MockSlideAgentProvider` for offline CI/pytest.
4. **Persistence, SSE Fan-Out, Sandboxed Live Slide Canvas & Offline Export (`A4`)**:
   - Add `MeetingRepository` / `SQLiteMeetingRepository` (`meetings`, `meeting_utterances`, `meeting_slides`, `meeting_agent_turns`) behind the Phase 1 storage abstraction (`backend/app/storage/factory.py`).
   - Broadcast `transcript.partial`, `transcript.final`, `agent.status`, and `slide.updated` events over `GET /api/meetings/{meeting_id}/events` (SSE).
   - Render code-driven slides (declarative HTML + local Tailwind-compatible utility classes + inline SVG) inside a strictly isolated sandboxed `iframe` (`srcdoc`, strict CSP, **NO `allow-same-origin`**, zero script execution by default, backend allowlist sanitization prior to persistence/broadcast), with slide strip navigation, auto-follow toggle, code/source inspector drawer, fullscreen presentation mode, and standalone offline `.html` + Print-to-PDF export.
5. **Gateway & Container Deployment Readiness**:
   - Document and plan `deploy/nginx.conf` WebSocket `Upgrade` / `Connection` + SSE `proxy_buffering off` routes for `/rawtts/api/meetings/*/stream` and `/rawtts/api/meetings/*/events`, plus secret-free `0600` Ed25519 key-mount provisioning for `dockerlab`.

## Capabilities

- **Live Dual-Source Capture**: Record in-room microphone or mixed mic + browser tab/system audio for online calls (Meet/Teams/Zoom web) as 16kHz mono PCM16 with live level telemetry and WAV archival.
- **Low-Latency Diarized Transcription**: Stream partial and final zh-TW / en-US code-switched transcripts with speaker labels and timestamps via cloud streaming ASR adapters or deterministic offline mock.
- **Autonomous Live Slide Synthesis (`cmsgw a2c`)**: Delegate meeting synthesis and visual slide authoring to a CMSAI agent over authenticated Ed25519 / Track B E2EE `cmsgw ext` sessions without embedding LLM vendor logic in RawTTS.
- **Defense-in-Depth Slide Sandboxing**: Protect RawTTS sessions, cookies, tokens, and DOM from untrusted spoken input or malformed agent markup through prompt framing, backend HTML/SVG allowlist sanitization, and zero-origin `iframe` sandboxing.
- **Presenter UX & Portable Delivery**: Follow live slides automatically or pause to inspect earlier slides, inspect raw sanitized markup, present fullscreen, and export a single self-contained `.html` file ready for offline viewing or Print-to-PDF.

## Impact

- **Backend**: Adds `backend/app/meeting/` package (`ws_ingest.py`, `asr_protocol.py`, `asr_router.py`, `asr_vertex.py`, `asr_openai.py`, `coalescer.py`, `cmsgw_client.py`, `slide_sanitizer.py`, `orchestrator.py`, `router.py`), `backend/app/storage/meeting_repo.py`, additive `ErrorCode` entries in `backend/app/errors.py`, and wiring in `backend/app/storage/factory.py` and `backend/app/main.py`. Adds Python dependencies `cryptography>=43.0` and `websockets>=13.0` (plus optional cloud SDKs in Milestone 2).
- **Frontend**: Adds `frontend/src/components/MeetingStudioTab.tsx`, `frontend/src/components/SlideStageCanvas.tsx`, `frontend/src/lib/meeting-audio.ts`, `frontend/src/lib/meeting-stream.ts`, `frontend/src/lib/slide-exporter.ts`, `frontend/public/worklets/pcm16-downsampler.js`, and tab integration in `frontend/src/app/page.tsx` and `frontend/src/app/globals.css`.
- **Infrastructure / Ops**: Extends `deploy/nginx.conf` for meeting WS/SSE paths and `deploy/docker-compose.yml` for read-only `0600` credential/key mounts (never committed to git). Zero breaking changes to existing voice cloning, corpus, training, singing, or MCP endpoints.
