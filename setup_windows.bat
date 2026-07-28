@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHON_CMD=python"
where py >nul 2>nul
if not errorlevel 1 (
  py -3.11 -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PYTHON_CMD=py -3.11"
)

echo [1/3] Creating Python virtual environment...
if not exist ".venv\Scripts\python.exe" (
  %PYTHON_CMD% -m venv .venv
  if errorlevel 1 goto :failed
)

echo [2/3] Updating pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :failed

echo [3/3] Installing Windows dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements-windows.txt
if errorlevel 1 goto :failed

echo.
echo Setup completed. Double-click run_windows_gui.bat to start.
pause
exit /b 0

:failed
echo.
echo Setup failed. Check Python and network access, then run this file again.
pause
exit /b 1
