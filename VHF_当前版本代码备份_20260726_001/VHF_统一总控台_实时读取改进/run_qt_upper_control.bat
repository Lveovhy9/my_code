@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"
set "VHF_CONTROL_URLS=http://192.168.50.2:8787;http://192.168.99.170:8787"
set "VHF_CONTROL_URL=http://192.168.50.2:8787"

"%PYTHON_EXE%" "vhf_windows_app\main.py"
pause
