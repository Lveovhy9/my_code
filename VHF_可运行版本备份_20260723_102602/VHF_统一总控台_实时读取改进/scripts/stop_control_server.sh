#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
PID_FILE="$PROJECT_DIR/run/control_server.pid"

if [ ! -f "$PID_FILE" ]; then
  pkill -f 'orangepi_control_server.py' 2>/dev/null || true
  echo "control server stopped"
  exit 0
fi

pid=$(cat "$PID_FILE" 2>/dev/null || true)
if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
  kill "$pid" 2>/dev/null || true
  for _ in $(seq 1 30); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.2
  done
  kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
fi
rm -f "$PID_FILE"
pkill -f 'orangepi_control_server.py' 2>/dev/null || true
echo "control server stopped"
