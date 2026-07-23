@echo off
setlocal

cd /d "%~dp0"

set "PYTHON_EXE=python"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
chcp 65001 >nul

echo Starting VHF RTL-SDR control center...
echo.

"%PYTHON_EXE%" "vhf_control_center.py"

pause
