# RawTTS

Online custom voice studio, instant TTS playground, and Streamable-HTTP MCP server for Taiwanese Mandarin (`繁體中文`) and Chinese-English code-switching.

## Roadmap

- **Phase 1 (Current Plan — `plans/core_phase1-architecture/`)**:
  - Web Studio: create voices, generate no-login recording invite links, guided teleprompter recording with client-side audio quality checks, 10s zero-shot voice preview, one-click publish (`voice_id`), and real-time playground with custom pronunciation dictionary.
  - Unified Backend + MCP Server (`FastAPI` + `FastMCP` Streamable HTTP `/mcp` + OpenAI-compatible `/v1/audio/speech`) supporting single synthesis and slide-deck batch synthesis (`tts_synthesize_deck` with duration & `.srt` alignment) for downstream teaching-slide/video agents.
  - Pluggable Persistence (`SQLite + LocalFS` default; `PostgreSQL + S3/R2` ready) and Pluggable GPU Satellite Adapters (`http-worker` / `dockerlab`, `dginfra-cli` ModaOne batch, and `vgpumcp` Colab integration slot), packaged with Docker for `dockerlab`.
- **Phase 2 (Planned Extension)**: Guided 60-sentence Taiwanese Mandarin + code-switching corpus recording, Whisper verification, speaker-embedding consent check, and asynchronous `Qwen3-TTS` LoRA fine-tuning via `dginfra-cli` / GPU batch workers with multi-checkpoint A/B selection.
- **Phase 3 (Planned Extension)**: Multi-artifact voice profiles adding singing synthesis/conversion adapters (`Seed-VC` / `SoulX-Singer` / `ACE-Step`).

## Architecture & Specifications

- Active specification package: [plans/core_phase1-architecture/](plans/core_phase1-architecture/)
