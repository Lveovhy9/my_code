#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
RUN_DIR="$PROJECT_DIR/run"
LOG_DIR="$PROJECT_DIR/logs"
PID_FILE="$RUN_DIR/control_server.pid"
HOST=${VHF_CONTROL_HOST:-0.0.0.0}
PORT=${VHF_CONTROL_PORT:-8787}
TOKEN=${VHF_CONTROL_TOKEN:-}

mkdir -p "$RUN_DIR" "$LOG_DIR"

if [ -f "$PID_FILE" ]; then
  pid=$(cat "$PID_FILE" 2>/dev/null || true)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "control server already running pid=$pid"
    exit 0
  fi
  rm -f "$PID_FILE"
fi

cd "$PROJECT_DIR"
if [ -n "$TOKEN" ]; then
  nohup .venv/bin/python -u scripts/orangepi_control_server.py \
    --host "$HOST" --port "$PORT" --token "$TOKEN" \
    > "$LOG_DIR/control_server.log" 2>&1 </dev/null &
else
  nohup .venv/bin/python -u scripts/orangepi_control_server.py \
    --host "$HOST" --port "$PORT" \
    > "$LOG_DIR/control_server.log" 2>&1 </dev/null &
fi

echo $! > "$PID_FILE"
echo "started control server pid=$(cat "$PID_FILE") port=$PORT"
