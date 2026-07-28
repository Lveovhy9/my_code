@echo off
setlocal

echo Switching VHF detection to NORMAL model mode...
echo This will restart the Orange Pi VHF services.
echo.

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0switch_orangepi_detection_mode.ps1" -Mode Normal
if errorlevel 1 goto failed

echo.
echo NORMAL model mode is active.
pause
exit /b 0

:failed
echo.
echo Failed to activate NORMAL model mode.
pause
exit /b 1
