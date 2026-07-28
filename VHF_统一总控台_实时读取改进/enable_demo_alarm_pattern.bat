@echo off
setlocal

echo Switching VHF detection to DEMO alarm mode...
echo Pattern: BAD, NORMAL, BAD, NORMAL, BAD
echo This will restart the Orange Pi VHF services.
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0switch_orangepi_detection_mode.ps1" -Mode Demo
if errorlevel 1 goto failed

echo.
echo DEMO alarm mode is active.
pause
exit /b 0

:failed
echo.
echo Failed to activate DEMO alarm mode.
pause
exit /b 1
