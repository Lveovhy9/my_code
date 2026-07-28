@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
) else (
  set "PYTHON_EXE=python"
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "VHF_ALARM_VIEWER_PYTHON=%PYTHON_EXE%"

"%PYTHON_EXE%" "%~dp0VHF框架\vhf_frequency_gui.py"
if errorlevel 1 (
  echo.
  echo GUI exited with an error. Run setup_windows.bat first if dependencies are missing.
  pause
)
