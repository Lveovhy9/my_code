@echo off
setlocal

cd /d "%~dp0"

set "PYTHON_EXE=python"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
chcp 65001 >nul

echo Starting normal dataset collector GUI...
echo.

"%PYTHON_EXE%" "normal_dataset_collector_gui.py"

pause
