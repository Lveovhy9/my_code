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
IQ_PATH="$PROJECT_DIR/${IQ_DIR:-rtl_iq_capture_windows/iq_output}"
LOG_PATH="$PROJECT_DIR/${LOG_DIR:-logs}"
OUT_PATH="$PROJECT_DIR/${OUTPUT_DIR:-}"
RESULT_TABLE_PATH="$PROJECT_DIR/${RESULT_TABLE:-}"
FREQ_TABLE_PATH="$PROJECT_DIR/${FREQ_TABLE:-}"
UNKNOWN_FREQ_TABLE_PATH="$PROJECT_DIR/${UNKNOWN_FREQ_TABLE:-}"
ALARM_TABLE_PATH="$PROJECT_DIR/${ALARM_TABLE:-}"
CROSS_IQ_TABLE_PATH="$PROJECT_DIR/${CROSS_IQ_TABLE:-}"

if [ "$OUT_PATH" = "$PROJECT_DIR/" ]; then
  OUT_PATH="$AM_DIR/auto_multi_am_output"
fi
if [ "$RESULT_TABLE_PATH" = "$PROJECT_DIR/" ]; then
  RESULT_TABLE_PATH="$AM_DIR/multi_am_pipeline_results.csv"
fi
if [ "$FREQ_TABLE_PATH" = "$PROJECT_DIR/" ]; then
  FREQ_TABLE_PATH="$PROJECT_DIR/iq_detected_freqs.csv"
fi
if [ "$UNKNOWN_FREQ_TABLE_PATH" = "$PROJECT_DIR/" ]; then
  UNKNOWN_FREQ_TABLE_PATH="$AM_DIR/unknown_detected_freqs.csv"
fi
if [ "$ALARM_TABLE_PATH" = "$PROJECT_DIR/" ]; then
  ALARM_TABLE_PATH="$AM_DIR/yamnet_alarm_results.csv"
fi
if [ "$CROSS_IQ_TABLE_PATH" = "$PROJECT_DIR/" ]; then
  CROSS_IQ_TABLE_PATH="$AM_DIR/cross_iq_alarm_results.csv"
fi

echo "Clearing runtime data..."
echo "IQ: $IQ_PATH"
echo "WAV/output: $OUT_PATH"
echo "Logs: $LOG_PATH"

mkdir -p "$IQ_PATH" "$LOG_PATH"

find "$IQ_PATH" -maxdepth 1 \( -name '*.iq' -o -name '*.json' -o -name '*.part' -o -name '*.iq.part' -o -name 'capture_log.csv' \) -delete 2>/dev/null || true

if [ -n "${OUT_PATH:-}" ] && [ "$OUT_PATH" != "$PROJECT_DIR/" ] && [ "$OUT_PATH" != "/" ]; then
  rm -rf "$OUT_PATH"
  mkdir -p "$OUT_PATH"
fi

rm -f "$RESULT_TABLE_PATH" "$FREQ_TABLE_PATH" "$UNKNOWN_FREQ_TABLE_PATH" "$ALARM_TABLE_PATH" "$CROSS_IQ_TABLE_PATH" 2>/dev/null || true
rm -f "$AM_DIR/local_alarm_events.jsonl" 2>/dev/null || true
rm -f "$LOG_PATH"/capture.log "$LOG_PATH"/pipeline.log "$LOG_PATH"/cloud.log 2>/dev/null || true

echo "Runtime data cleared."
