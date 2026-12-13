FROM python:3.12-slim

ARG SILERO_VAD_TAG=v5.1.2
ARG SILERO_VAD_SHA256=2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RAWTTS_DATA_DIR=/data \
    RAWTTS_SILERO_VAD_MODEL_PATH=/app/models/silero_vad.onnx \
    RAWTTS_ASR_DEVICE=cpu \
    RAWTTS_ASR_COMPUTE_TYPE=int8 \
    RAWTTS_ASR_MODEL=large-v3-turbo

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app/models \
    && python -c "import hashlib, pathlib, urllib.request; url = 'https://raw.githubusercontent.com/snakers4/silero-vad/${SILERO_VAD_TAG}/src/silero_vad/data/silero_vad.onnx'; data = urllib.request.urlopen(url, timeout=60).read(); digest = hashlib.sha256(data).hexdigest(); assert digest == '${SILERO_VAD_SHA256}', f'sha256 mismatch: {digest}'; pathlib.Path('/app/models/silero_vad.onnx').write_bytes(data)"

RUN groupadd --system --gid 10001 rawtts \
    && useradd --system --uid 10001 --gid rawtts --create-home rawtts

COPY pyproject.toml ./
COPY app ./app

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && mkdir -p /data /data/cache/huggingface /data/cache/tmp \
    && chown -R rawtts:rawtts /app /data

ENV XDG_CACHE_HOME=/data/cache \
    HF_HOME=/data/cache/huggingface \
    TMPDIR=/data/cache/tmp

USER rawtts

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

CMD ["sh", "-c", "mkdir -p /data/cache/huggingface /data/cache/tmp && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
