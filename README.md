# RawTTS

Multi-tenant Web Studio, REST/OpenAI-compatible API, and Streamable-HTTP MCP server for custom voice cloning, Taiwanese Mandarin (`繁體中文`) & Chinese-English code-switching TTS, singing synthesis, and live meeting ASR/slides.

## Key Capabilities

- **Voice Studio & Consent-Audited Onboarding**: Create voice profiles, generate no-login recording invite links (`/invite/[token]`), record with guided teleprompter prompts and client-side audio quality checks, preview zero-shot synthesis, and publish reusable voices.
- **TTS Playground & Batch Synthesis**: Real-time synthesis with custom pronunciation dictionary support, OpenAI-compatible `/v1/audio/speech` endpoint, and slide-deck batch synthesis (`tts_synthesize_deck`) returning signed audio URLs and `.srt` alignment metadata.
- **Long-Audio Corpus & LoRA Training**: Guided multi-sentence corpus recording, `faster-whisper` ASR verification, and asynchronous LoRA fine-tuning workflows with multi-checkpoint A/B selection.
- **Singing Synthesis**: Zero-shot singing cover (`tts_sing_cover`) and lyrics-to-song composition (`tts_compose_song`) pipelines.
- **Live Meeting ASR & Sandboxed Slides**: Real-time streaming ASR adapters (`mock`, `vertex-stt-v2`, `gemini-live`, `openai-realtime`) over WebSocket/SSE with sandboxed 16:9 slide rendering.

## High-Level Architecture

RawTTS separates the **Control Plane** from **GPU Satellite Compute**:

- **Control Plane (`backend/` + `frontend/`)**: FastAPI + FastMCP backend (`:8000`) and Next.js 15 frontend (`:3000`) fronted by an Nginx gateway (`:8115` under `/rawtts`). Never holds GPU VRAM directly.
- **Pluggable Persistence**: Phase 1 defaults to SQLite + local filesystem blob storage behind `VoiceRepository`, `JobRepository`, and `BlobStore` interfaces.
- **Pluggable GPU Satellites**: Synthesis and training route through provider adapters (`mock`, `http-worker`, `dginfra-batch`, `vgpumcp-slot`), including a ready-to-deploy Fish Speech / OpenAudio S1-mini CUDA worker in `deploy/gpu-worker-fish-speech/`.

## Repository Structure

```text
.
├── .env.example                 # Root environment template
├── backend/                     # FastAPI + FastMCP Control Plane (Python >=3.11)
│   ├── app/
│   │   ├── api/                 # REST & OpenAI-compatible endpoints
│   │   ├── corpus/              # Long-audio corpus & Whisper verification
│   │   ├── mcp/                 # FastMCP Streamable-HTTP server & tools
│   │   ├── meeting/             # Live meeting streaming ASR & agent adapters
│   │   ├── singing/             # Singing cover & composition workflows
│   │   ├── storage/             # SQLite repositories & local blob store
│   │   ├── synthesis/           # TTS synthesis & pronunciation dictionary
│   │   ├── training/            # Asynchronous LoRA training workflows
│   │   └── voices/              # Voice profile & invite management
│   └── tests/                   # Pytest test suite
├── frontend/                    # Next.js 15 + React 19 Web Studio
├── deploy/                      # Docker Compose, Nginx gateway, & GPU worker
│   ├── docker-compose.yml       # Gateway + Backend + Frontend (+ optional gpu-worker)
│   ├── nginx.conf               # Reverse proxy (/rawtts, /mcp, /v1, /blobs, WS/SSE)
│   ├── .env.example             # Meeting ASR & E2EE agent environment template
│   └── gpu-worker-fish-speech/  # Fish Speech / OpenAudio S1-mini CUDA worker
├── scripts/                     # Utility & verification scripts
└── LICENSE                      # MIT License
```

## Quick Start

### 1. Docker Compose (Recommended)

```bash
cp .env.example .env
# Edit .env and set RAWTTS_SIGNING_SECRET (and optional RAWTTS_API_TOKEN)

docker compose -f deploy/docker-compose.yml up --build -d
```

Once healthy, the gateway listens on `http://localhost:8115`:

- **Web Studio**: `http://localhost:8115/rawtts`
- **Health Check**: `http://localhost:8115/rawtts/health`
- **MCP Endpoint**: `http://localhost:8115/rawtts/mcp`

To include the optional GPU worker profile:

```bash
docker compose -f deploy/docker-compose.yml --profile gpu-worker up --build -d
```

### 2. Local Development

#### Backend

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Run backend tests:

```bash
backend/.venv/bin/pytest
```

#### Frontend

```bash
cd frontend
npm install
npm run dev
```

## Configuration

See [`.env.example`](.env.example) for core Control Plane, storage, CORS, and inference provider settings, and [`deploy/.env.example`](deploy/.env.example) for live meeting ASR and secret-mount settings (`/run/secrets`).

Key variables:

- `RAWTTS_PORT`: Host gateway port (default `8115`).
- `RAWTTS_API_TOKEN`: Optional Bearer token for REST API and `/mcp` access.
- `RAWTTS_SIGNING_SECRET`: HMAC-SHA256 secret for signed `/blobs/{token}` download URLs.
- `RAWTTS_DEFAULT_PROVIDER`: Inference adapter (`mock`, `http-worker`, `dginfra-batch`, `vgpumcp-slot`).
- `RAWTTS_MEETING_ASR_PROVIDER`: Streaming meeting ASR adapter (`mock`, `vertex-stt-v2`, `gemini-live`, `openai-realtime`).

## MCP Integration

RawTTS exposes a Streamable-HTTP MCP server at `/mcp` (or `/rawtts/mcp` behind the Nginx gateway) with optional Bearer token authentication (`RAWTTS_API_TOKEN`). Audio tools return signed download URLs with duration, sample rate, SHA-256, and `.srt` metadata rather than raw Base64 blobs.

Available MCP tools:

- `tts_list_voices` — List available published and custom voices.
- `tts_synthesize` — Synthesize speech from text for a target voice.
- `tts_synthesize_deck` — Batch-synthesize slide-deck narration with `.srt` timing metadata.
- `tts_job_status` — Query asynchronous synthesis/training job status.
- `tts_pronunciation_dict` — Manage custom pronunciation overrides.
- `tts_sing_cover` — Generate a zero-shot singing cover from source audio.
- `tts_compose_song` — Compose singing audio from lyrics and style parameters.

## License

Licensed under the [MIT License](LICENSE).
