@echo off
setlocal EnableExtensions
chcp 65001 >nul

set "DEFAULT_HOST=192.168.50.2"
set "USER=orangepi"
set "PASS=orangepi"
set "PROJECT=/home/orangepi/vhf_realtime_control_center_20260707"
set "WINSCP=D:\WinSCP\WinSCP.com"

if not exist "%WINSCP%" (
  echo WinSCP not found: %WINSCP%
  pause
  exit /b 1
)

set "HOST="
set /p "HOST=Orange Pi IP [%DEFAULT_HOST%]: "
if not defined HOST set "HOST=%DEFAULT_HOST%"

echo.
echo This operation will stop monitoring and clear:
echo   - normal capture IQ files and metadata
echo   - pipeline, YAMNet, window, and cross-IQ result CSV files
echo   - temporary demodulated audio and runtime logs
echo.
echo It will keep source code, models, frequency configuration,
echo archived alarm artifacts, and the control server.
echo.
set "CONFIRM="
set /p "CONFIRM=Type CLEAR to continue: "
if /I not "%CONFIRM%"=="CLEAR" (
  echo Cancelled. No remote files were changed.
  pause
  exit /b 0
)

echo.
echo Connecting to %HOST% and clearing runtime data...
"%WINSCP%" /timeout=20 /ini=nul /command ^
  "open sftp://%USER%:%PASS%@%HOST%/ -hostkey=*" ^
  "call /bin/sh %PROJECT%/scripts/stop_realtime_monitor.sh" ^
  "call /bin/sh %PROJECT%/scripts/clear_runtime_data.sh" ^
  "call find %PROJECT% -maxdepth 2 -type f -name yamnet_window_results.csv -delete" ^
  "call sync" ^
  "call echo Remaining normal IQ files:" ^
  "call find %PROJECT%/rtl_iq_capture_windows/iq_output -maxdepth 1 -type f -name '*.iq' -print" ^
  "call echo Remaining active result CSV files:" ^
  "call find %PROJECT% -maxdepth 2 -type f -name '*results.csv' -print" ^
  "exit"

if errorlevel 1 (
  echo.
  echo Clear failed. Check the IP address, network connection, and output above.
  pause
  exit /b 1
)

echo.
echo Runtime data cleared successfully.
echo Monitoring remains stopped. Start it again from the GUI when ready.
pause
