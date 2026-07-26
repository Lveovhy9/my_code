@echo off
setlocal
chcp 65001 >nul

set "PYTHON_EXE=python"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"
"%PYTHON_EXE%" "vhf_frequency_gui.py"
pause
