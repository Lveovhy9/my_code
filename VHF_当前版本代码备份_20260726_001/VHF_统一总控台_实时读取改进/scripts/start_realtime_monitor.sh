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

AM_DIR=$(find "$PROJECT_DIR" -maxdepth 2 -type f -name 'local_alarm_cloud.py' -printf '%h\n' | head -n 1)
if [ -z "$AM_DIR" ]; then
  echo "AM directory not found under $PROJECT_DIR" >&2
  exit 2
fi

PY="$PROJECT_DIR/.venv/bin/python"
CAPTURE_DIR="$PROJECT_DIR/rtl_iq_capture_windows"
RUN_PATH="$PROJECT_DIR/${RUN_DIR:-run}"
LOG_PATH="$PROJECT_DIR/${LOG_DIR:-logs}"
IQ_PATH="$PROJECT_DIR/${IQ_DIR:-rtl_iq_capture_windows/iq_output}"
OUT_PATH="$PROJECT_DIR/${OUTPUT_DIR:-}"
RESULT_TABLE_PATH="$PROJECT_DIR/${RESULT_TABLE:-}"
FREQ_TABLE_PATH="$PROJECT_DIR/${FREQ_TABLE:-}"
UNKNOWN_FREQ_TABLE_PATH="$PROJECT_DIR/${UNKNOWN_FREQ_TABLE:-}"
ALARM_TABLE_PATH="$PROJECT_DIR/${ALARM_TABLE:-}"
ALARM_WINDOW_TABLE_PATH="$PROJECT_DIR/${ALARM_WINDOW_TABLE:-}"
ALARM_ARTIFACT_DIR_PATH="$PROJECT_DIR/${ALARM_ARTIFACT_DIR:-}"
CROSS_IQ_TABLE_PATH="$PROJECT_DIR/${CROSS_IQ_TABLE:-}"
TARGET_CONFIG_PATH="$PROJECT_DIR/${TARGET_CONFIG:-rtl_iq_capture_windows/target_freqs_auto_group.json}"
CAPTURE_PLAN_PATH="$PROJECT_DIR/${CAPTURE_PLAN_FILE:-rtl_iq_capture_windows/capture_plan_auto_group.json}"
FIXED_CHANNELS_VALUE="${FIXED_CHANNELS:-119.6M}"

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
if [ "$ALARM_WINDOW_TABLE_PATH" = "$PROJECT_DIR/" ]; then
  ALARM_WINDOW_TABLE_PATH="$AM_DIR/yamnet_window_results.csv"
fi
if [ "$ALARM_ARTIFACT_DIR_PATH" = "$PROJECT_DIR/" ]; then
  ALARM_ARTIFACT_DIR_PATH="$AM_DIR/alarm_archive"
fi
if [ "$CROSS_IQ_TABLE_PATH" = "$PROJECT_DIR/" ]; then
  CROSS_IQ_TABLE_PATH="$AM_DIR/cross_iq_alarm_results.csv"
fi

mkdir -p "$RUN_PATH" "$LOG_PATH" "$IQ_PATH" "$OUT_PATH"
mkdir -p "$(dirname "$RESULT_TABLE_PATH")" "$(dirname "$FREQ_TABLE_PATH")" "$(dirname "$UNKNOWN_FREQ_TABLE_PATH")" "$(dirname "$ALARM_TABLE_PATH")" "$(dirname "$ALARM_WINDOW_TABLE_PATH")" "$ALARM_ARTIFACT_DIR_PATH" "$(dirname "$CROSS_IQ_TABLE_PATH")"

# A full start must wait for the current pipeline startup, not a stale
# "Watching folder" line left in a previous log.
: > "$LOG_PATH/pipeline.log"
: > "$LOG_PATH/capture.log"
: > "$LOG_PATH/cloud.log"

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

  if [ "${FIXED_CHANNELS:-auto}" = "auto" ]; then
    FIXED_CHANNELS_VALUE=$("$PY" - "$TARGET_CONFIG_PATH" <<'PY'
import json
import sys
from pathlib import Path

def parse_hz(value):
    text = str(value).strip().lower().replace("_", "").replace(",", "")
    multipliers = {
        "ghz": 1_000_000_000,
        "mhz": 1_000_000,
        "khz": 1_000,
        "hz": 1,
        "g": 1_000_000_000,
        "m": 1_000_000,
        "k": 1_000,
    }
    for suffix, multiplier in multipliers.items():
        if text.endswith(suffix):
            return int(round(float(text[:-len(suffix)]) * multiplier))
    return int(round(float(text)))

def normalize_points(raw_points):
    if isinstance(raw_points, str):
        raw_points = [item.strip() for item in raw_points.split(",") if item.strip()]
    if not isinstance(raw_points, list):
        return []
    values = []
    for item in raw_points:
        if isinstance(item, dict):
            value = item.get("frequency", item.get("value", item.get("mhz")))
        else:
            value = item
        try:
            values.append(parse_hz(value))
        except Exception:
            pass
    return sorted(set(values))

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8-sig")
if path.suffix.lower() == ".json":
    payload = json.loads(text)
    if isinstance(payload, dict) and isinstance(payload.get("bands"), list):
        targets = []
        for band in payload["bands"]:
            if not isinstance(band, dict):
                continue
            mode = str(band.get("mode", "manual")).strip().lower() or "manual"
            if mode != "manual":
                continue
            targets.extend(normalize_points(band.get("monitor_points", band.get("points", []))))
    else:
        targets = payload.get("target_freqs", []) if isinstance(payload, dict) else payload
else:
    targets = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            targets.extend(part.strip() for part in line.split(",") if part.strip())
if isinstance(targets, str):
    targets = [part.strip() for part in targets.split(",") if part.strip()]
print(",".join(str(item).strip() for item in targets if str(item).strip()))
PY
)
  fi

  BAND_AUTO_MODE=$("$PY" - "$TARGET_CONFIG_PATH" <<'PY'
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
  if [ "$BAND_AUTO_MODE" = "1" ]; then
    ENABLE_UNKNOWN_SCAN=1
    if [ -z "${FIXED_CHANNELS_VALUE:-}" ]; then
      FIXED_CHANNELS_VALUE=auto
    fi
  fi
fi

stop_pid_file() {
  file=$1
  name=$2
  if [ -f "$file" ]; then
    pid=$(cat "$file" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      echo "Stopping existing $name pid=$pid"
      kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 30); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.2
      done
      if kill -0 "$pid" 2>/dev/null; then
        echo "Force stopping $name pid=$pid"
        kill -9 "$pid" 2>/dev/null || true
      fi
    fi
    rm -f "$file"
  fi
}

stop_pid_file "$RUN_PATH/capture.pid" "capture"
stop_pid_file "$RUN_PATH/pipeline.pid" "pipeline"
stop_pid_file "$RUN_PATH/cloud.pid" "cloud"

find "$IQ_PATH" -maxdepth 1 -name '*.iq.part' -delete 2>/dev/null || true

if [ "${ENABLE_LOCAL_CLOUD:-1}" = "1" ]; then
  (
    cd "$AM_DIR"
    exec "$PY" -u local_alarm_cloud.py \
      --host "${LOCAL_CLOUD_HOST:-127.0.0.1}" \
      --port "${LOCAL_CLOUD_PORT:-8765}" \
      --output local_alarm_events.jsonl
  ) >> "$LOG_PATH/cloud.log" 2>&1 &
  echo $! > "$RUN_PATH/cloud.pid"
  echo "Started cloud pid=$(cat "$RUN_PATH/cloud.pid")"
fi

PIPELINE_ARGS="
  --input $IQ_PATH
  --watch
  --ignore-existing
  --watch-interval-sec ${WATCH_INTERVAL_SEC:-0.1}
  --ready-checks ${READY_CHECKS:-1}
  --ready-check-interval-sec ${READY_CHECK_INTERVAL_SEC:-0.1}
  --parse-rf-from-filename
  --max-seconds ${MAX_SECONDS:-1}
  --fixed-channels ${FIXED_CHANNELS_VALUE:-119.6M}
  --fixed-channels-config $TARGET_CONFIG_PATH
  --fixed-energy-hop-size ${FIXED_ENERGY_HOP_SIZE:-8192}
  --fixed-energy-fft-size ${FIXED_ENERGY_FFT_SIZE:-4096}
  --fixed-energy-threshold-db ${FIXED_ENERGY_THRESHOLD_DB:-8}
  --fixed-energy-min-signal-ratio ${FIXED_ENERGY_MIN_SIGNAL_RATIO:-0.2}
  --demod-method ${DEMOD_METHOD:-sdr-narrowband}
  --demod-bandwidth ${DEMOD_BANDWIDTH:-10000}
  --demod-decim ${DEMOD_DECIM:-32}
  --demod-decim-method ${DEMOD_DECIM_METHOD:-moving-average}
  --demod-workers ${DEMOD_WORKERS:-1}
  --input-format cu8
  --skip-bytes 0
  --audio-rate ${AUDIO_RATE:-16000}
  --output-dir $OUT_PATH
  --result-table $RESULT_TABLE_PATH
  --freq-table $FREQ_TABLE_PATH
  --unknown-freq-table $UNKNOWN_FREQ_TABLE_PATH
  --unknown-scan-every-n-files ${UNKNOWN_SCAN_EVERY_N_FILES:-5}
  --unknown-ignore-known-hz ${UNKNOWN_IGNORE_KNOWN_HZ:-50000}
  --unknown-min-margin-db ${UNKNOWN_MIN_MARGIN_DB:-12}
  --unknown-max-freqs ${UNKNOWN_MAX_FREQS:-3}
  --unknown-fft-size ${UNKNOWN_FFT_SIZE:-4096}
  --unknown-hop-size ${UNKNOWN_HOP_SIZE:-8192}
  --unknown-min-frequency-frame-ratio ${UNKNOWN_MIN_FREQUENCY_FRAME_RATIO:-0.05}
  --alarm-table $ALARM_TABLE_PATH
  --alarm-window-table $ALARM_WINDOW_TABLE_PATH
  --alarm-artifact-dir $ALARM_ARTIFACT_DIR_PATH
  --cross-iq-table $CROSS_IQ_TABLE_PATH
  --cross-iq-window-files ${CROSS_IQ_WINDOW_FILES:-5}
  --cross-iq-bad-ratio ${CROSS_IQ_BAD_RATIO:-0.60}
  --yamnet-path $PROJECT_DIR/yamnet_1
  --alarm-model-path $PROJECT_DIR/my_yamnet_jam_model_v6
  --alarm-upload-url http://${LOCAL_CLOUD_HOST:-127.0.0.1}:${LOCAL_CLOUD_PORT:-8765}/alarm
  --alarm-site-id orange-pi-site
  --alarm-device-id orangepi3b
  --alarm-location-label local
"

if [ "${ENABLE_YAMNET:-1}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --enable-yamnet-alert"
fi
if [ "${WARMUP_YAMNET_ON_START:-1}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --warmup-yamnet-on-start"
fi
if [ "${WARMUP_PIPELINE_ON_START:-1}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --warmup-pipeline-on-start --warmup-seconds ${WARMUP_SECONDS:-0.25}"
fi
if [ "${WARMUP_ALARM_ANALYSIS_ON_START:-1}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --warmup-alarm-analysis-on-start"
fi
if [ "${ENABLE_CROSS_IQ_ALARM:-1}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --enable-cross-iq-alarm"
fi
if [ "${FIXED_ENERGY_CHECK:-1}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --fixed-energy-check"
fi
if [ "${ENABLE_UNKNOWN_SCAN:-0}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --enable-unknown-scan"
fi
if [ "${DELETE_NO_SIGNAL:-1}" = "1" ]; then
  PIPELINE_ARGS="$PIPELINE_ARGS --delete-no-signal"
fi

(
  cd "$AM_DIR"
  # shellcheck disable=SC2086
  exec "$PY" -u iq_watch_multi_am_pipeline.py $PIPELINE_ARGS
) >> "$LOG_PATH/pipeline.log" 2>&1 &
echo $! > "$RUN_PATH/pipeline.pid"
echo "Started pipeline pid=$(cat "$RUN_PATH/pipeline.pid")"

READY_TIMEOUT_SEC=${PIPELINE_READY_TIMEOUT_SEC:-90}
READY_CHECK_LOOPS=$((READY_TIMEOUT_SEC * 4))
for _ in $(seq 1 "$READY_CHECK_LOOPS"); do
  if grep -q "PIPELINE_READY" "$LOG_PATH/pipeline.log" 2>/dev/null; then
    break
  fi
  sleep 0.25
done

if ! grep -q "PIPELINE_READY" "$LOG_PATH/pipeline.log" 2>/dev/null; then
  echo "Pipeline did not become ready before capture startup timeout." >&2
  echo "Last pipeline log:" >&2
  tail -n 80 "$LOG_PATH/pipeline.log" >&2 || true
  exit 1
fi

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
echo $! > "$RUN_PATH/capture.pid"
echo "Started capture pid=$(cat "$RUN_PATH/capture.pid")"

echo "Realtime monitor started."
echo "Project: $PROJECT_DIR"
echo "Logs: $LOG_PATH"
echo "IQ: $IQ_PATH"
echo "Fixed channels: ${FIXED_CHANNELS_VALUE:-119.6M}"
if [ "${USE_CAPTURE_PLAN:-0}" = "1" ]; then
  echo "Capture plan: $CAPTURE_PLAN_PATH"
fi
