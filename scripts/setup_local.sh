#!/usr/bin/env bash
# One-time local install: Ollama, Qwen2.5 7B, ComfyUI, and RealVisXL fp16.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="/opt/homebrew/opt/python@3.12/bin/python3.12"
CKPT="$ROOT/runtime/ComfyUI/models/checkpoints/RealVisXL_V5.0_fp16.safetensors"
CKPT_URL="https://huggingface.co/SG161222/RealVisXL_V5.0/resolve/main/RealVisXL_V5.0_fp16.safetensors"

if [[ ! -x "$PY" ]]; then
  echo "Python 3.12 is required at $PY"
  echo "Install it with: brew install python@3.12"
  exit 1
fi

if ! command -v ollama >/dev/null 2>&1; then
  brew install ollama
fi
brew services start ollama
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
ollama pull qwen2.5:7b

if [[ ! -d "$ROOT/runtime/ComfyUI/.git" ]]; then
  git clone --depth 1 https://github.com/comfyanonymous/ComfyUI.git "$ROOT/runtime/ComfyUI"
fi
if [[ ! -x "$ROOT/runtime/ComfyUI/.venv/bin/python" ]]; then
  "$PY" -m venv "$ROOT/runtime/ComfyUI/.venv"
fi
"$ROOT/runtime/ComfyUI/.venv/bin/pip" install -U pip
"$ROOT/runtime/ComfyUI/.venv/bin/pip" install torch torchvision torchaudio
"$ROOT/runtime/ComfyUI/.venv/bin/pip" install -r "$ROOT/runtime/ComfyUI/requirements.txt"

mkdir -p "$(dirname "$CKPT")" "$ROOT/outputs"
if [[ ! -f "$CKPT" ]] || [[ "$(stat -f%z "$CKPT")" -lt 1000000000 ]]; then
  curl -L --continue-at - -o "$CKPT" "$CKPT_URL"
fi

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  "$PY" -m venv "$ROOT/.venv"
fi
"$ROOT/.venv/bin/pip" install -U pip
"$ROOT/.venv/bin/pip" install -r "$ROOT/requirements.txt"

echo "Setup finished."
echo "Run a chapter with:"
echo "  $ROOT/.venv/bin/python $ROOT/scripts/orchestrate.py --story \"After Hours\" --chapter \"The Closed Shop\" --scene-file \"$ROOT/prompts/sample_bookstore_scene.txt\""
