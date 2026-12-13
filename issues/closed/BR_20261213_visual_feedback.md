---
id: BR_20261213_visual_feedback
title: "開始錄音的鈕，應該要延續傳統使用者習慣的那個紅色錄音鈕，並在按下後變成停止鈕，也就是單鈕切換模式。錄音中要有隨聲音變化的波形圖來讓人感覺到視覺迴"
date: 2026-12-13
status: closed
severity: medium
priority: P2
component: "m"
family: visual-feedback
source: web-visual-feedback-overlay
---

# BR_20261213: 開始錄音的鈕，應該要延續傳統使用者習慣的那個紅色錄音鈕，並在按下後變成停止鈕，也就是單鈕切換模式。錄音中要有隨聲音變化的波形圖來讓人感覺到視覺迴

- **Status**: CLOSED (Resolved via `LiveRecordControl`, hybrid live ASR calibration, and stateless `/api/voices/transcribe-preview`; archived to `issues/closed/BR_20261213_visual_feedback.md`)
- **Severity**: medium
- **Target Project**: `rawtts` (`/home/pkcs12/projects/rawtts`)
- **Reported URL**: `https://cms.thesmart.cc/rawtts/`
- **Viewport / DPR**: `1321x1270` @ `dpr=0.9992429977289932` (scroll `0, 0`)
- **User Agent**: `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36`
- **Capture Engine**: `native-display-media` (warnings: none)

## Visual Overview

![Annotated Overview](assets/20261213_visual_feedback/overview.png)

## Annotated Regions

### #1 — 開始錄音的鈕，應該要延續傳統使用者習慣的那個紅色錄音鈕，並在按下後變成停止鈕，也就是單鈕切換模式。錄音中要有隨聲音變化的波形圖來讓人感覺到視覺迴饋感。無稿錄製模式要設計語音辨識功能即時顯示說的話，並允許編輯，讓人有校準的機會。
- **Crop**: ![Region #1](assets/20261213_visual_feedback/crop-01.png)
- **Bounding Box (CSS px)**: `x=347, y=704, w=643, h=81`
- **Selector**: `div.modal-backdrop:nth-of-type(2) > div.modal-panel.modal-panel-wide > div.modal-body:nth-of-type(3) > form > div:nth-of-type(3)` (`<div>`)
- **Framework Hint**: react `m`
- **Key Computed Styles**: `display: block; position: static; width: 610px; height: 62px; margin: 0px; padding: 12px; color: rgb(31, 35, 40); backgroundColor: rgb(240, 243, 246); fontSize: 14px; fontFamily: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans TC", "PingFang TC", "Microsoft JhengHei", sans-s; zIndex: auto; overflow: visible; opacity: 1; visibility: visible`
- **Text Snippet**: `開始錄音 建議前後保留約 1 秒安靜停頓、距離麥克風 15–20 cm`
- **Sanitized Snippet**:
  ```html
  <div style="border: 1px solid var(--border); padding: 12px; background: var(--surface-2);">...</div>
  ```

## Captured Runtime Logs (Pre-Capture Ring Buffer, Redacted)

### Console Errors / Warnings (0)
- _None_

### Failed Network Requests (0)
- _None_

## Resolution (2026-12-13)
- Added `LiveRecordControl` (`frontend/src/components/LiveRecordControl.tsx`, `frontend/src/lib/wav-recorder.ts`, `frontend/src/app/globals.css`) across Studio (`SingleFileUploadTab`, `GuidedPromptBankTab`) and Invite (`invite/[token]/page.tsx`) surfaces with a classic red circular record button that toggles into a stop square in place, paired with a live 40-bar real-time audio waveform visualizer.
- Implemented hybrid free-form speech recognition & pre-submit transcript calibration: live browser Web Speech API streaming (`frontend/src/lib/speech-recognition.ts`) during recording combined with stateless server-side `POST /api/voices/transcribe-preview` (`backend/app/voices/router.py`, `backend/app/voices/auto_asr.py`, `backend/app/voices/ingest.py`, `faster-whisper` with `25 MiB` cap and zero DB/blob mutation) right after stop so users can inspect and edit the transcript before submitting.
- Documented `DD-7` in `plans/voice_prompt-bank-recording/design.md`, verified via `python3 scripts/verify_release.py` (`docker_stack` 63/63, `frontend_contract`, `pytest_suite` 67/67), and validated live on `dockerlab` (`POST /rawtts/api/voices/transcribe-preview`).
