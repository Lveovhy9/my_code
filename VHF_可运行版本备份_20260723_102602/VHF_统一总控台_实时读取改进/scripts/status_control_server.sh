#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
PID_FILE="$PROJECT_DIR/run/control_server.pid"
LOG_FILE="$PROJECT_DIR/logs/control_server.log"

if [ -f "$PID_FILE" ]; then
  pid=$(cat "$PID_FILE" 2>/dev/null || true)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "control server: RUNNING pid=$pid"
  else
    echo "control server: STOPPED stale_pid=${pid:-empty}"
  fi
else
  if pgrep -f 'orangepi_control_server.py' >/dev/null 2>&1; then
    echo "control server: RUNNING no pid file"
  else
    echo "control server: STOPPED"
  fi
fi

tail -n 10 "$LOG_FILE" 2>/dev/null || true
