#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
RUN_DIR="$PROJECT_DIR/run"

echo "Stopping realtime monitor processes..."
sh "$SCRIPT_DIR/stop_realtime_monitor.sh"

echo "Stopping control server..."
sh "$SCRIPT_DIR/stop_control_server.sh"

sleep 1

echo "Starting control server..."
sh "$SCRIPT_DIR/start_control_server.sh"

RUN_ID="run_$(date '+%Y%m%dT%H%M%S')_$(printf '%04x' "$$")"
mkdir -p "$RUN_DIR"
cat > "$RUN_DIR/control_run_state.json" <<EOF
{
  "run_id": "$RUN_ID",
  "created_at": $(date '+%s')
}
EOF

echo "Starting realtime monitor processes..."
echo "Run ID: $RUN_ID"
VHF_RUN_ID="$RUN_ID" sh "$SCRIPT_DIR/start_realtime_monitor.sh"

echo
echo "VHF service status after restart:"
sh "$SCRIPT_DIR/status_control_server.sh"
sh "$SCRIPT_DIR/status_realtime_monitor.sh"
