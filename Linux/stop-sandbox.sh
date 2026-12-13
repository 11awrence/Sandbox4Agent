#!/bin/bash
LOG_DIR="$HOME/sandbox/logs"
for name in llama-server fastapi streamlit; do
  if [ -f "$LOG_DIR/$name.pid" ]; then
    kill "$(cat "$LOG_DIR/$name.pid")" 2>/dev/null && echo "Stopped $name"
    rm -f "$LOG_DIR/$name.pid"
  fi
done
