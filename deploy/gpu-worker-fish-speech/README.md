# RawTTS Fish Speech GPU Worker（RTX 3090 部署套件）

本目錄提供獨立的雙容器部署套件，讓 RawTTS 控制面透過 `HttpWorkerProvider` 呼叫部署於 **NVIDIA RTX 3090 (24 GB VRAM)** 主機上的 **Fish Speech（OpenAudio S1-mini / Fish Speech 1.5）** 進行台灣國語與中英混讀語音克隆合成。

- `fish-speech`：官方 CUDA 推論伺服器（`tools/api_server.py`，預估佔用 VRAM 約 3–5 GB）。
- `rawtts-adapter`：輕量級 FastAPI 橋接層（預設對外埠 `8116`），將 RawTTS `/health`、`/warmup`、`/synthesize` 轉換為 Fish Speech `/v1/health` 與 `/v1/tts`（預設 `application/msgpack`），並負責多段語音拼接、精準靜音插入與語速調整。

---

## 1. RTX 3090 主機前置需求

1. 確認 NVIDIA 驅動與 GPU 正常：
   ```bash
   nvidia-smi
   ```
2. 確認已安裝 **Docker Engine**、**Docker Compose v2** 與 **NVIDIA Container Toolkit**（`nvidia-ctk`）：
   ```bash
   docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi
   ```
3. 安裝 Hugging Face CLI（下載模型權重用）：
   ```bash
   pip install -U "huggingface_hub[cli]"
   ```

---

## 2. 下載模型權重與設定環境

```bash
cd deploy/gpu-worker-fish-speech
cp .env.example .env
```

### 選項 A：OpenAudio S1-mini（預設推薦，需先於 Hugging Face 同意授權並設定 `HF_TOKEN`）

```bash
export HF_TOKEN=hf_xxxxxxxxxxxxxxxxxxxxxxxxx
./scripts/download-model.sh s1-mini
```

### 選項 B：Fish Speech 1.5（免授權 Token）

```bash
./scripts/download-model.sh 1.5
```

若選用 `1.5`，請同步修改 `.env` 中的模型路徑與解碼器設定：
```dotenv
LLAMA_CHECKPOINT_PATH=checkpoints/fish-speech-1.5
DECODER_CHECKPOINT_PATH=checkpoints/fish-speech-1.5/firefly-gan-vq-fsq-8x1024-21hz-generator.pth
DECODER_CONFIG_NAME=firefly_gan_vq
```

---

## 3. 啟動與驗證 GPU Worker

```bash
docker compose up -d --build
docker compose ps
```

待 `fish-speech` 與 `rawtts-adapter` 皆顯示 `healthy` 後，執行本機端點測試：

```bash
# 1. 健康檢查
curl -sS http://127.0.0.1:8116/health

# 2. 預熱檢查
curl -sS -X POST http://127.0.0.1:8116/warmup

# 3. 語音合成測試（輸出 test.wav）
curl -sS -X POST http://127.0.0.1:8116/synthesize \
  -H "Content-Type: application/json" \
  -d '{"segments":[{"kind":"speech","text":"大家好，這是 RawTTS 與 Fish Speech 的連線測試。","pause_ms":0},{"kind":"pause","text":"","pause_ms":300},{"kind":"speech","text":"支援中英混讀與台灣國語。","pause_ms":0}],"speed":1.0}' \
  --output test.wav && file test.wav
```

---

## 4. 連接至 `dockerlab` RawTTS 控制面

於 `dockerlab:~/rawtts/.env` 新增或更新以下設定（將 `<3090-IP>` 換成 RTX 3090 主機的內網或 VPN IP）：

```dotenv
RAWTTS_DEFAULT_PROVIDER=http-worker
RAWTTS_INFERENCE_PROVIDER=http-worker
RAWTTS_HTTP_WORKER_URL=http://<3090-IP>:8116
RAWTTS_HTTP_WORKER_TIMEOUT_SEC=120
```

接著在 `dockerlab:~/rawtts` 重啟後端套用設定：

```bash
docker compose -f deploy/docker-compose.yml up -d backend
```
