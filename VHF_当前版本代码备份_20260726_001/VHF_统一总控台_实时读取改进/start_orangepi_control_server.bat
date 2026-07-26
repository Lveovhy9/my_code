@echo off
setlocal

set "HOST=192.168.177.170"
set "USER=orangepi"
set "PASS=orangepi"
set "PROJECT=/home/orangepi/vhf_realtime_control_center_20260707"
set "WINSCP=D:\WinSCP\WinSCP.com"

if not exist "%WINSCP%" (
  echo WinSCP not found: %WINSCP%
  pause
  exit /b 1
)

echo Starting Orange Pi control server on %HOST% ...
"%WINSCP%" /timeout=20 /ini=nul /command "open sftp://%USER%:%PASS%@%HOST%/ -hostkey=*" "call %PROJECT%/scripts/start_control_server.sh" "call %PROJECT%/scripts/status_control_server.sh" "exit"

echo.
echo If you see "control server: RUNNING", open the upper-control GUI and click refresh.
pause
