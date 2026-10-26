#!/bin/bash
# Run the MLX-VLM server natively on the Mac Studio.
#
# Docker Desktop on macOS runs Linux containers in a VM with no Metal access, so a
# containerised VLM would fall back to CPU (HANDOFF.md §7). This runs on the host,
# bound to localhost; containers reach it as http://host.docker.internal:8080.
#
# Environment (all optional):
#   VINYL_VLM_MODEL  HF repo or local path   default mlx-community/Qwen2.5-VL-7B-Instruct-4bit
#   VINYL_VLM_PORT                           default 8080
#   VINYL_MLX_VENV   where to keep mlx-vlm   default ~/.vinyl/mlx
set -euo pipefail

VENV="${VINYL_MLX_VENV:-$HOME/.vinyl/mlx}"
MODEL="${VINYL_VLM_MODEL:-mlx-community/Qwen2.5-VL-7B-Instruct-4bit}"
PORT="${VINYL_VLM_PORT:-8080}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ ! -x "$VENV/bin/python" ]; then
  echo "creating $VENV and installing mlx-vlm" >&2
  uv venv --python 3.12 "$VENV"
  uv pip install --python "$VENV/bin/python" -U mlx-vlm
fi

echo "serving $MODEL on 127.0.0.1:$PORT" >&2
if [ -x "$VENV/bin/mlx_vlm.server" ]; then
  exec "$VENV/bin/mlx_vlm.server" --host 127.0.0.1 --port "$PORT" --model "$MODEL"
fi
exec "$VENV/bin/python" -m mlx_vlm.server --host 127.0.0.1 --port "$PORT" --model "$MODEL"
