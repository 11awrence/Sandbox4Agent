#!/bin/bash
# start-sandbox.sh — launches llama-server + FastAPI + Streamlit

set -e

# Paths — adjust if yours differ
LLAMA_DIR="$HOME/llama.cpp"
MODEL="$HOME/models/qwen3.5-122b/Qwen_Qwen3.5-122B-A10B-Q4_K_S-00001-of-00002.gguf"
API_DIR="$HOME/sandbox"
UI_DIR="$HOME/sandbox"

LOG_DIR="$HOME/sandbox/logs"
mkdir -p "$LOG_DIR"

echo "Starting llama-server..."
cd "$LLAMA_DIR"
nohup ./build/bin/llama-server \
  -m "$MODEL" \
  --port 8080 \
  --host 0.0.0.0 \
  -c 4096 \
  --jinja \
  > "$LOG_DIR/llama-server.log" 2>&1 &
echo $! > "$LOG_DIR/llama-server.pid"

sleep 3

echo "Starting FastAPI..."
cd "$API_DIR"
source ~/hf-env/bin/activate 2>/dev/null || true
nohup uvicorn sandbox_api:app --host 0.0.0.0 --port 8000 \
  > "$LOG_DIR/fastapi.log" 2>&1 &
echo $! > "$LOG_DIR/fastapi.pid"

sleep 2

echo "Starting Streamlit UI..."
cd "$UI_DIR"
nohup streamlit run sandbox_ui.py --server.port 8501 --server.address 0.0.0.0 \
  > "$LOG_DIR/streamlit.log" 2>&1 &
echo $! > "$LOG_DIR/streamlit.pid"

echo ""
echo "All three started."
echo "  llama-server : http://$(hostname -I | awk '{print $1}'):8080"
echo "  FastAPI      : http://$(hostname -I | awk '{print $1}'):8000"
echo "  Streamlit    : http://$(hostname -I | awk '{print $1}'):8501"
echo ""
echo "Logs: $LOG_DIR"
echo "Stop with: ~/stop-sandbox.sh"
