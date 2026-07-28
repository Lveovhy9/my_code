#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

echo "Stopping realtime monitor processes..."
sh "$SCRIPT_DIR/stop_realtime_monitor.sh"

echo "Stopping control server..."
sh "$SCRIPT_DIR/stop_control_server.sh"

echo
echo "All VHF services stopped:"
sh "$SCRIPT_DIR/status_realtime_monitor.sh"
sh "$SCRIPT_DIR/status_control_server.sh"
