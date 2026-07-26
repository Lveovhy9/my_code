#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
ENV_FILE=${1:-"$SCRIPT_DIR/realtime_monitor.env"}

if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  . "$ENV_FILE"
else
  echo "Config file not found: $ENV_FILE" >&2
  exit 2
fi

PY="$PROJECT_DIR/.venv/bin/python"
CAPTURE_DIR="$PROJECT_DIR/rtl_iq_capture_windows"
RUN_PATH="$PROJECT_DIR/${RUN_DIR:-run}"
LOG_PATH="$PROJECT_DIR/${LOG_DIR:-logs}"
IQ_PATH="$PROJECT_DIR/${IQ_DIR:-rtl_iq_capture_windows/iq_output}"
TARGET_CONFIG_PATH="$PROJECT_DIR/${TARGET_CONFIG:-rtl_iq_capture_windows/target_freqs_auto_group.json}"
CAPTURE_PLAN_PATH="$PROJECT_DIR/${CAPTURE_PLAN_FILE:-rtl_iq_capture_windows/capture_plan_auto_group.json}"

mkdir -p "$RUN_PATH" "$LOG_PATH" "$IQ_PATH"

PIPELINE_PID_FILE="$RUN_PATH/pipeline.pid"
PIPELINE_PID=$(cat "$PIPELINE_PID_FILE" 2>/dev/null || true)
if [ -z "$PIPELINE_PID" ] || ! kill -0 "$PIPELINE_PID" 2>/dev/null; then
  echo "pipeline is not running; use start_realtime_monitor.sh first" >&2
  exit 3
fi

if [ "${USE_CAPTURE_PLAN:-0}" = "1" ]; then
  if [ ! -f "$TARGET_CONFIG_PATH" ]; then
    echo "Target frequency config not found: $TARGET_CONFIG_PATH" >&2
    exit 2
  fi
  mkdir -p "$(dirname "$CAPTURE_PLAN_PATH")"
  (
    cd "$CAPTURE_DIR"
    exec "$PY" build_capture_plan_from_targets.py \
      --config "$TARGET_CONFIG_PATH" \
      --output "$CAPTURE_PLAN_PATH"
  ) >> "$LOG_PATH/plan.log" 2>&1
  echo "Generated capture plan: $CAPTURE_PLAN_PATH"
fi

ENABLE_UNKNOWN_SCAN_FROM_CONFIG=$("$PY" - "$TARGET_CONFIG_PATH" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8-sig")
auto_mode = False
if path.suffix.lower() == ".json":
    payload = json.loads(text)
    bands = payload.get("bands") if isinstance(payload, dict) else None
    if isinstance(bands, list):
        for band in bands:
            if isinstance(band, dict) and str(band.get("mode", "manual")).strip().lower() == "auto":
                auto_mode = True
                break
print("1" if auto_mode else "0")
PY
)
if [ "$ENABLE_UNKNOWN_SCAN_FROM_CONFIG" = "1" ]; then
  ENABLE_UNKNOWN_SCAN=1
fi

CAPTURE_PID_FILE="$RUN_PATH/capture.pid"
if [ -f "$CAPTURE_PID_FILE" ]; then
  CAPTURE_PID=$(cat "$CAPTURE_PID_FILE" 2>/dev/null || true)
  if [ -n "$CAPTURE_PID" ] && kill -0 "$CAPTURE_PID" 2>/dev/null; then
    echo "capture already running pid=$CAPTURE_PID"
    exit 0
  fi
  rm -f "$CAPTURE_PID_FILE"
fi

find "$IQ_PATH" -maxdepth 1 -name '*.iq.part' -delete 2>/dev/null || true

(
  cd "$CAPTURE_DIR"
  CAPTURE_PLAN_ARGS=""
  if [ "${USE_CAPTURE_PLAN:-0}" = "1" ]; then
    CAPTURE_PLAN_ARGS="--plan-file $CAPTURE_PLAN_PATH"
  fi
  # shellcheck disable=SC2086
  exec "$PY" -u rtl_iq_capture.py \
    -d "${DEVICE_INDEX:-0}" \
    -f "${CENTER_FREQ:-120.4M}" \
    -s "${SAMPLE_RATE:-2.048M}" \
    -g "${GAIN:-30}" \
    -p "${PPM:-0}" \
    -t 0 \
    -o "$IQ_PATH" \
    --prefix live \
    --repeat "${CAPTURE_REPEAT:-0}" \
    --interval-sec "${CAPTURE_INTERVAL_SEC:-0}" \
    --segment-seconds "${SEGMENT_SECONDS:-1}" \
    $CAPTURE_PLAN_ARGS
) >> "$LOG_PATH/capture.log" 2>&1 &
echo $! > "$CAPTURE_PID_FILE"

echo "Started capture pid=$(cat "$CAPTURE_PID_FILE")"
echo "Pipeline kept running pid=$PIPELINE_PID"
echo "IQ: $IQ_PATH"
if [ "${USE_CAPTURE_PLAN:-0}" = "1" ]; then
  echo "Capture plan: $CAPTURE_PLAN_PATH"
fi
