#!/usr/bin/env bash
# Optional: start ComfyUI yourself. The orchestrator starts it when port 8188 is closed.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/runtime/ComfyUI"
export PYTORCH_ENABLE_MPS_FALLBACK=1
export PYTORCH_MPS_HIGH_WATERMARK_RATIO=0.0
exec "$ROOT/runtime/ComfyUI/.venv/bin/python" main.py --listen 127.0.0.1 --port 8188 --force-fp16
