#!/bin/bash
# Stop the Mac processes started by start-sandbox.sh.
# This does not stop anything on the Ubuntu VM.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$ROOT/logs"

for name in mlx fastapi streamlit llama-server; do
  pidfile="$LOG_DIR/$name.pid"
  if [ -f "$pidfile" ]; then
    pid="$(cat "$pidfile")"
    if kill "$pid" 2>/dev/null; then
      echo "Stopped $name"
    else
      echo "$name was not running"
    fi
    rm -f "$pidfile"
  fi
done
