@echo off
setlocal
chcp 65001 >nul

set "PYTHON_EXE=python"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "VHF_CONTROL_URLS=http://192.168.50.2:8787;http://192.168.99.170:8787"
set "VHF_CONTROL_URL=http://192.168.50.2:8787"

cd /d "%~dp0"
"%PYTHON_EXE%" "sse_packet_viewer.py"
pause
