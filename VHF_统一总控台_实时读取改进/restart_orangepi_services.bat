@echo off
setlocal
chcp 65001 >nul

set "PRIMARY_HOST=192.168.50.2"
set "FALLBACK_HOST=192.168.177.170"
set "USER=orangepi"
set "PASS=orangepi"
set "PROJECT=/home/orangepi/vhf_realtime_control_center_20260707"
set "WINSCP=D:\WinSCP\WinSCP.com"

if not exist "%WINSCP%" (
  echo 找不到 WinSCP 命令行程序：
  echo %WINSCP%
  pause
  exit /b 1
)

echo 正在通过 %PRIMARY_HOST% 重启香橙派全部 VHF 服务...
echo 模型加载可能需要一段时间，请等待状态检查完成。
call :restart_on_host "%PRIMARY_HOST%"
if not errorlevel 1 goto :success

echo.
echo 网口地址连接失败，尝试 WiFi 地址 %FALLBACK_HOST%...
call :restart_on_host "%FALLBACK_HOST%"
if not errorlevel 1 goto :success

echo.
echo 重启失败：两个地址均无法完成操作。
echo 请确认香橙派已开机、网络连通，并检查 IP 地址。
pause
exit /b 1

:success
echo.
echo 香橙派 VHF 服务已重启，以上状态应显示 RUNNING。
pause
exit /b 0

:restart_on_host
"%WINSCP%" /timeout=300 /ini=nul /command ^
  "open sftp://%USER%:%PASS%@%~1/ -hostkey=*" ^
  "call sh %PROJECT%/scripts/restart_all_services.sh" ^
  "exit"
exit /b %errorlevel%
