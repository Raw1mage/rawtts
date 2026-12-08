#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKER_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
MODEL_VARIANT="${1:-s1-mini}"

if command -v hf >/dev/null 2>&1; then
  HF_BIN="hf"
elif command -v huggingface-cli >/dev/null 2>&1; then
  HF_BIN="huggingface-cli"
else
  echo "Error: neither 'hf' nor 'huggingface-cli' is installed." >&2
  echo "Install with: pip install -U 'huggingface_hub[cli]'" >&2
  exit 1
fi

case "${MODEL_VARIANT}" in
  s1-mini)
    REPO_ID="fishaudio/openaudio-s1-mini"
    TARGET_DIR="${WORKER_DIR}/checkpoints/openaudio-s1-mini"
    if [[ -z "${HF_TOKEN:-}" ]]; then
      echo "Error: HF_TOKEN is required to download gated model '${REPO_ID}'." >&2
      echo "Accept the model license on Hugging Face and export HF_TOKEN=hf_..." >&2
      exit 1
    fi
    ;;
  1.5)
    REPO_ID="fishaudio/fish-speech-1.5"
    TARGET_DIR="${WORKER_DIR}/checkpoints/fish-speech-1.5"
    ;;
  *)
    echo "Usage: $0 [s1-mini|1.5]" >&2
    exit 1
    ;;
esac

mkdir -p "${TARGET_DIR}"
echo "Downloading ${REPO_ID} into ${TARGET_DIR} using ${HF_BIN}..."
"${HF_BIN}" download "${REPO_ID}" --local-dir "${TARGET_DIR}"
echo "Done: ${TARGET_DIR}"
