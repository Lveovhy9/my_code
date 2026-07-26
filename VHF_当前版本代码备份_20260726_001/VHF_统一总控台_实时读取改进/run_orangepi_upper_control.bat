@echo off
setlocal
chcp 65001 >nul

set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"

cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
set "VHF_CONTROL_URLS=http://192.168.50.2:8787;http://192.168.99.170:8787"
set "VHF_CONTROL_URL=http://192.168.50.2:8787"

"%PYTHON_EXE%" "orangepi_upper_control.py"
pause
