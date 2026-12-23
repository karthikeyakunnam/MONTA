#!/usr/bin/env bash
# MONTA — Local AI Model Bootstrap Script
# Pulls required Ollama models and prefetches the faster-whisper ASR model.
#
# Usage:
#   ./scripts/install_models.sh [options]
#
# Options:
#   --check                     Check local runtime & model availability without installing
#   --dry-run                   Print planned installation commands without executing them
#   --whisper-model <size>      Whisper model size (default: large-v3)
#   --ollama-models <list>      Space- or comma-separated Ollama models
#                               (default: "moondream:latest qwen2.5:0.5b qwen3:14b")
#   -h, --help                  Show this help message

set -euo pipefail

WHISPER_MODEL="large-v3"
OLLAMA_MODELS="moondream:latest qwen2.5:0.5b qwen3:14b"
MODE="install"
PYTHON_BIN="${PYTHON_BIN:-python3}"

usage() {
  cat <<'EOF'
MONTA — Local AI Model Bootstrap Script

Usage:
  ./scripts/install_models.sh [options]

Options:
  --check                     Check local runtime & model availability without installing
  --dry-run                   Print planned installation commands without executing them
  --whisper-model <size>      Whisper model size (default: large-v3)
  --ollama-models <list>      Space- or comma-separated Ollama models
                              (default: "moondream:latest qwen2.5:0.5b qwen3:14b")
  -h, --help                  Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check)
      MODE="check"
      shift
      ;;
    --dry-run)
      MODE="dry-run"
      shift
      ;;
    --whisper-model)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "ERROR: --whisper-model requires a value" >&2
        exit 2
      fi
      WHISPER_MODEL="$2"
      shift 2
      ;;
    --whisper-model=*)
      WHISPER_MODEL="${1#*=}"
      shift
      ;;
    --ollama-models)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "ERROR: --ollama-models requires a value" >&2
        exit 2
      fi
      OLLAMA_MODELS="${2//,/ }"
      shift 2
      ;;
    --ollama-models=*)
      OLLAMA_MODELS="${1#*=}"
      OLLAMA_MODELS="${OLLAMA_MODELS//,/ }"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

read -r -a OLLAMA_MODEL_LIST <<< "$OLLAMA_MODELS"

run_check() {
  echo "=== MONTA Model & Runtime Check ==="
  echo "Configured Whisper model : ${WHISPER_MODEL}"
  echo "Configured Ollama models : ${OLLAMA_MODELS}"
  echo

  local missing=0

  if command -v ffmpeg >/dev/null 2>&1; then
    echo "[OK]      ffmpeg ($(command -v ffmpeg))"
  else
    echo "[MISSING] ffmpeg"
    missing=$((missing + 1))
  fi

  if command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "[OK]      python ($($PYTHON_BIN --version 2>&1))"
    if "$PYTHON_BIN" -c "import faster_whisper" >/dev/null 2>&1; then
      echo "[OK]      faster-whisper python package installed"
    else
      echo "[MISSING] faster-whisper python package (pip install faster-whisper)"
      missing=$((missing + 1))
    fi
  else
    echo "[MISSING] python3 (${PYTHON_BIN})"
    missing=$((missing + 1))
  fi

  local hf_cache="${HF_HOME:-${HOME}/.cache/huggingface}/hub"
  if [[ -d "$hf_cache" ]] && find "$hf_cache" -maxdepth 2 -iname "*whisper*${WHISPER_MODEL}*" 2>/dev/null | grep -q .; then
    echo "[OK]      Whisper model '${WHISPER_MODEL}' cached in ${hf_cache}"
  else
    echo "[MISSING] Whisper model '${WHISPER_MODEL}' not yet cached"
    missing=$((missing + 1))
  fi

  if command -v ollama >/dev/null 2>&1; then
    echo "[OK]      ollama ($(command -v ollama))"
    local installed_models=""
    if installed_models="$(ollama list 2>/dev/null | awk 'NR>1 {print $1}')"; then
      for model in "${OLLAMA_MODEL_LIST[@]}"; do
        if grep -Fxq "$model" <<< "$installed_models"; then
          echo "[OK]      Ollama model '${model}'"
        else
          echo "[MISSING] Ollama model '${model}'"
          missing=$((missing + 1))
        fi
      done
    else
      echo "[WARN]    ollama daemon not reachable; unable to query installed models"
      missing=$((missing + 1))
    fi
  else
    echo "[MISSING] ollama CLI"
    for model in "${OLLAMA_MODEL_LIST[@]}"; do
      echo "[MISSING] Ollama model '${model}' (ollama CLI not installed)"
    done
    missing=$((missing + 1))
  fi

  echo
  if [[ "$missing" -eq 0 ]]; then
    echo "Status: All configured runtimes and models are ready."
  else
    echo "Status: ${missing} item(s) missing. Run ./scripts/install_models.sh to install."
  fi
}

run_dry_run() {
  echo "=== MONTA Model Bootstrap (Dry Run) ==="
  echo "Whisper model : ${WHISPER_MODEL}"
  echo "Ollama models : ${OLLAMA_MODELS}"
  echo
  for model in "${OLLAMA_MODEL_LIST[@]}"; do
    echo "[dry-run] ollama pull ${model}"
  done
  echo "[dry-run] ${PYTHON_BIN} -c \"from faster_whisper import WhisperModel; WhisperModel('${WHISPER_MODEL}', device='cpu', compute_type='int8')\""
}

run_install() {
  echo "=== MONTA Model Bootstrap ==="
  echo "Whisper model : ${WHISPER_MODEL}"
  echo "Ollama models : ${OLLAMA_MODELS}"
  echo

  if ! command -v ollama >/dev/null 2>&1; then
    echo "ERROR: 'ollama' CLI not found. Install Ollama from https://ollama.com and re-run." >&2
    exit 1
  fi

  for model in "${OLLAMA_MODEL_LIST[@]}"; do
    echo "--> Pulling Ollama model: ${model}"
    ollama pull "$model"
  done

  if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "ERROR: '${PYTHON_BIN}' not found." >&2
    exit 1
  fi

  if ! "$PYTHON_BIN" -c "import faster_whisper" >/dev/null 2>&1; then
    echo "ERROR: 'faster_whisper' is not installed in ${PYTHON_BIN}. Run: pip install faster-whisper" >&2
    exit 1
  fi

  echo "--> Downloading/caching Whisper model: ${WHISPER_MODEL}"
  "$PYTHON_BIN" -c "from faster_whisper import WhisperModel; WhisperModel('${WHISPER_MODEL}', device='cpu', compute_type='int8'); print('Whisper model ready: ${WHISPER_MODEL}')"

  echo
  echo "All models installed successfully."
}

case "$MODE" in
  check)
    run_check
    ;;
  dry-run)
    run_dry_run
    ;;
  install)
    run_install
    ;;
esac
