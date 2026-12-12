#!/bin/bash
# Start MLX, FastAPI, and Streamlit on the Mac.
# File and command tools SSH to the Ubuntu VM and stay inside ~/sandbox.
#
# Required environment (or put them in ./sandbox.env, which is not committed):
#   MLX_MODEL       local MLX model directory, or a Hugging Face repo id
#                   (default /Users/lenaaoyama/qwen2.5-72b-q5)
#   VM_SSH_TARGET   Ubuntu VM, for example user@ubuntu-vm
# Optional:
#   VM_SSH_KEY      identity file for that VM
#   VM_SANDBOX      remote directory (default ~/sandbox)
#   MLX_BIN         default ~/miniforge3/bin/mlx_lm.server
#   MODEL_URL       default http://127.0.0.1:8080
#   TOOL_TIMEOUT    seconds for a remote command (default 120)

set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$ROOT/logs"
VENV="$ROOT/.venv"
MLX_BIN="${MLX_BIN:-$HOME/miniforge3/bin/mlx_lm.server}"
mkdir -p "$LOG_DIR"

if [ -f "$ROOT/sandbox.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/sandbox.env"
  set +a
fi

: "${MLX_MODEL:=/Users/lenaaoyama/qwen2.5-72b-q5}"
: "${VM_SSH_TARGET:?Set VM_SSH_TARGET to the Ubuntu VM, for example user@ubuntu-vm}"

export MODEL_URL="${MODEL_URL:-http://127.0.0.1:8080}"
export VM_SSH_TARGET
export VM_SANDBOX="${VM_SANDBOX:-~/sandbox}"
export TOOL_TIMEOUT="${TOOL_TIMEOUT:-120}"
if [ -n "${VM_SSH_KEY:-}" ]; then
  export VM_SSH_KEY
fi

if [ ! -x "$MLX_BIN" ]; then
  echo "MLX server not found at $MLX_BIN" >&2
  exit 1
fi

if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -r "$ROOT/requirements.txt"
fi

echo "Starting MLX..."
nohup "$MLX_BIN" \
  --model "$MLX_MODEL" \
  --host 127.0.0.1 \
  --port 8080 \
  --chat-template-args '{"enable_thinking":false}' \
  > "$LOG_DIR/mlx.log" 2>&1 &
echo $! > "$LOG_DIR/mlx.pid"

echo "Starting FastAPI..."
cd "$ROOT"
nohup "$VENV/bin/python" -m uvicorn sandbox_api:app --host 127.0.0.1 --port 8000 \
  > "$LOG_DIR/fastapi.log" 2>&1 &
echo $! > "$LOG_DIR/fastapi.pid"

echo "Starting Streamlit..."
nohup env STREAMLIT_SERVER_HEADLESS=true \
  "$VENV/bin/streamlit" run sandbox_ui.py \
  --server.port 8501 \
  --server.address 127.0.0.1 \
  --server.headless true \
  > "$LOG_DIR/streamlit.log" 2>&1 &
echo $! > "$LOG_DIR/streamlit.pid"

for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -sf "$MODEL_URL/health" >/dev/null; then
    break
  fi
  sleep 2
done

echo ""
echo "Mac processes started. The Ubuntu VM is only the tool backend."
echo "  MLX      : $MODEL_URL"
echo "  FastAPI  : http://127.0.0.1:8000"
echo "  Streamlit: http://127.0.0.1:8501"
echo "  VM tools : $VM_SSH_TARGET:$VM_SANDBOX"
echo ""
echo "Logs: $LOG_DIR"
echo "Stop with: $ROOT/stop-sandbox.sh"
