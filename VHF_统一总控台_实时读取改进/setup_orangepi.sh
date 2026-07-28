#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"

echo "[1/4] Installing Orange Pi system packages..."
sudo apt update
sudo apt install -y \
  python3 python3-venv python3-pip \
  rtl-sdr librtlsdr0 libusb-1.0-0 \
  libsndfile1 libopenblas0

echo "[2/4] Creating Python virtual environment..."
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi

echo "[3/4] Installing Python dependencies..."
.venv/bin/python -m pip install --upgrade pip wheel setuptools
.venv/bin/python -m pip install -r requirements-py311.txt

echo "[4/4] Preparing runtime directories and scripts..."
mkdir -p run logs rtl_iq_capture_windows/iq_output
chmod +x scripts/*.sh

echo
echo "Orange Pi setup completed."
echo "Start the control service with:"
echo "  ./scripts/start_control_server.sh"
