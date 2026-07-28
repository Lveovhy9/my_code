@echo off
setlocal

echo Synchronizing Orange Pi time with Windows...
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync_orangepi_time.ps1"
set "RESULT=%ERRORLEVEL%"

echo.
if "%RESULT%"=="0" (
  echo Time synchronization succeeded.
) else (
  echo Time synchronization failed.
  echo Check the Orange Pi power, network, IP address, and WinSCP.
)

pause
exit /b %RESULT%
