@echo off
setlocal
chcp 65001 >nul

set "HOST=192.168.50.2"
set "USER=orangepi"
set "PASS=orangepi"
set "PROJECT=/home/orangepi/vhf_realtime_control_center_20260707"
set "WINSCP=D:\WinSCP\WinSCP.com"

if not exist "%WINSCP%" (
  echo WinSCP not found: %WINSCP%
  pause
  exit /b 1
)

echo Restarting Orange Pi control server on %HOST% ...
"%WINSCP%" /timeout=60 /ini=nul /command ^
  "open sftp://%USER%:%PASS%@%HOST%/ -hostkey=*" ^
  "call sh %PROJECT%/scripts/stop_control_server.sh" ^
  "call sh %PROJECT%/scripts/start_control_server.sh" ^
  "call sh %PROJECT%/scripts/status_control_server.sh" ^
  "exit"

if errorlevel 1 (
  echo.
  echo Failed to restart the Orange Pi control server.
  pause
  exit /b 1
)

echo.
echo Orange Pi control server restarted.
pause
