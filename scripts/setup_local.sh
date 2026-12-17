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

COMFY="$ROOT/runtime/ComfyUI"
if [[ ! -d "$COMFY/custom_nodes/ComfyUI_IPAdapter_plus/.git" ]]; then
  git clone --depth 1 https://github.com/cubiq/ComfyUI_IPAdapter_plus.git "$COMFY/custom_nodes/ComfyUI_IPAdapter_plus"
fi
"$COMFY/.venv/bin/pip" install insightface onnxruntime
mkdir -p "$COMFY/models/ipadapter" "$COMFY/models/loras" "$COMFY/models/clip_vision" "$COMFY/models/insightface/models"
FACE_BIN="$COMFY/models/ipadapter/ip-adapter-faceid-plusv2_sdxl.bin"
FACE_LORA="$COMFY/models/loras/ip-adapter-faceid-plusv2_sdxl_lora.safetensors"
CLIP_VISION="$COMFY/models/clip_vision/CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"
if [[ ! -f "$FACE_BIN" ]] || [[ "$(stat -f%z "$FACE_BIN")" -lt 100000000 ]]; then
  curl -L --fail --retry 3 -o "$FACE_BIN" "https://huggingface.co/h94/IP-Adapter-FaceID/resolve/main/ip-adapter-faceid-plusv2_sdxl.bin"
fi
if [[ ! -f "$FACE_LORA" ]] || [[ "$(stat -f%z "$FACE_LORA")" -lt 10000000 ]]; then
  curl -L --fail --retry 3 -o "$FACE_LORA" "https://huggingface.co/h94/IP-Adapter-FaceID/resolve/main/ip-adapter-faceid-plusv2_sdxl_lora.safetensors"
fi
if [[ ! -f "$CLIP_VISION" ]] || [[ "$(stat -f%z "$CLIP_VISION")" -lt 100000000 ]]; then
  curl -L --fail --retry 3 -o "$CLIP_VISION" "https://huggingface.co/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors"
fi
if [[ ! -d "$COMFY/models/insightface/models/buffalo_l" ]]; then
  curl -L --fail --retry 3 -o /tmp/buffalo_l.zip "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
  unzip -o /tmp/buffalo_l.zip -d "$COMFY/models/insightface/models"
fi

echo "Setup finished."
echo "Run a chapter with:"
echo "  $ROOT/.venv/bin/python $ROOT/scripts/orchestrate.py --story \"After Hours\" --chapter \"The Closed Shop\" --scene-file \"$ROOT/prompts/sample_bookstore_scene.txt\""
