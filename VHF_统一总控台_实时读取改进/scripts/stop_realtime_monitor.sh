#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
ENV_FILE=${1:-"$SCRIPT_DIR/realtime_monitor.env"}

if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  . "$ENV_FILE"
fi

RUN_PATH="$PROJECT_DIR/${RUN_DIR:-run}"
IQ_PATH="$PROJECT_DIR/${IQ_DIR:-rtl_iq_capture_windows/iq_output}"

stop_pid_file() {
  file=$1
  name=$2
  if [ ! -f "$file" ]; then
    echo "$name: not running, no pid file"
    return
  fi

  pid=$(cat "$file" 2>/dev/null || true)
  if [ -z "$pid" ]; then
    echo "$name: empty pid file"
    rm -f "$file"
    return
  fi

  if kill -0 "$pid" 2>/dev/null; then
    echo "Stopping $name pid=$pid"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 40); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.25
    done
    if kill -0 "$pid" 2>/dev/null; then
      echo "Force stopping $name pid=$pid"
      kill -9 "$pid" 2>/dev/null || true
    fi
  else
    echo "$name: pid=$pid not running"
  fi
  rm -f "$file"
}

stop_pid_file "$RUN_PATH/capture.pid" "capture"
stop_pid_file "$RUN_PATH/pipeline.pid" "pipeline"
stop_pid_file "$RUN_PATH/cloud.pid" "cloud"

if [ "${CLEAN_PART_ON_STOP:-1}" = "1" ]; then
  find "$IQ_PATH" -maxdepth 1 -name '*.iq.part' -delete 2>/dev/null || true
  echo "Cleaned stale .iq.part files from $IQ_PATH"
fi

echo "Realtime monitor stopped."
