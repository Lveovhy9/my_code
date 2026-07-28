#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
ENV_FILE=${1:-"$SCRIPT_DIR/realtime_monitor.env"}

if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  . "$ENV_FILE"
fi

AM_DIR=$(find "$PROJECT_DIR" -maxdepth 2 -type f -name 'local_alarm_cloud.py' -printf '%h\n' | head -n 1)
RUN_PATH="$PROJECT_DIR/${RUN_DIR:-run}"
LOG_PATH="$PROJECT_DIR/${LOG_DIR:-logs}"
IQ_PATH="$PROJECT_DIR/${IQ_DIR:-rtl_iq_capture_windows/iq_output}"
RESULTS="$PROJECT_DIR/${RESULT_TABLE:-}"
ALARMS="$PROJECT_DIR/${ALARM_TABLE:-}"
TARGET_CONFIG_PATH="$PROJECT_DIR/${TARGET_CONFIG:-rtl_iq_capture_windows/target_freqs_auto_group.json}"
CAPTURE_PLAN_PATH="$PROJECT_DIR/${CAPTURE_PLAN_FILE:-rtl_iq_capture_windows/capture_plan_auto_group.json}"

if [ "$RESULTS" = "$PROJECT_DIR/" ] && [ -n "$AM_DIR" ]; then
  RESULTS="$AM_DIR/multi_am_pipeline_results.csv"
fi
if [ "$ALARMS" = "$PROJECT_DIR/" ] && [ -n "$AM_DIR" ]; then
  ALARMS="$AM_DIR/yamnet_alarm_results.csv"
fi
if [ -n "$AM_DIR" ]; then
  EVENTS="$AM_DIR/local_alarm_events.jsonl"
else
  EVENTS="$PROJECT_DIR/local_alarm_events.jsonl"
fi

show_proc() {
  file=$1
  name=$2
  if [ -f "$file" ]; then
    pid=$(cat "$file" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      echo "$name: RUNNING pid=$pid"
    else
      echo "$name: STOPPED stale_pid=${pid:-empty}"
    fi
  else
    echo "$name: STOPPED"
  fi
}

count_rows() {
  file=$1
  [ -f "$file" ] || { echo 0; return; }
  lines=$(wc -l < "$file")
  if [ "$lines" -gt 0 ]; then echo $((lines - 1)); else echo 0; fi
}

echo "Project: $PROJECT_DIR"
if [ "${USE_CAPTURE_PLAN:-0}" = "1" ]; then
  echo "capture plan: ENABLED"
  echo "target config: $TARGET_CONFIG_PATH"
  echo "plan file: $CAPTURE_PLAN_PATH"
else
  echo "capture plan: disabled"
fi
show_proc "$RUN_PATH/cloud.pid" "cloud"
show_proc "$RUN_PATH/pipeline.pid" "pipeline"
show_proc "$RUN_PATH/capture.pid" "capture"

echo
echo "IQ dir: $IQ_PATH"
echo "iq files: $(find "$IQ_PATH" -maxdepth 1 -name '*.iq' 2>/dev/null | wc -l)"
echo "part files: $(find "$IQ_PATH" -maxdepth 1 -name '*.iq.part' 2>/dev/null | wc -l)"
echo "capture rows: $(count_rows "$IQ_PATH/capture_log.csv")"
echo "pipeline rows: $(count_rows "$RESULTS")"
echo "alarm rows: $(count_rows "$ALARMS")"
if [ -f "$EVENTS" ]; then
  echo "event rows: $(wc -l < "$EVENTS")"
else
  echo "event rows: 0"
fi

echo
echo "Recent pipeline log:"
tail -n 20 "$LOG_PATH/pipeline.log" 2>/dev/null || true

echo
echo "Recent capture log:"
tail -n 12 "$LOG_PATH/capture.log" 2>/dev/null || true
