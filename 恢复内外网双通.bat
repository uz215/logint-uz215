@echo off
chcp 65001 >nul 2>&1
rem ============================================================
rem  恢复内外网双通（幂等版）
rem  F:\360\src\恢复内外网双通.bat
rem
rem  内网：有线网卡（按 IP 11.0.53.84 自动定位）
rem  外网：WLAN cplgjgcc2021
rem
rem  核心原则：只补静态路由，不动已经连通的无线网卡。
rem   1) WLAN 已连上目标 SSID 时，不执行任何 netsh wlan 命令；
rem   2) 永不自动执行 netsh wlan set radios state=on ——
rem      该命令在 Intel 网卡上会让射频先关再开，整机网络瞬断数秒，
rem      豆包等长连接客户端会因此被判网络不可用而退出或重启；
rem   3) 确需复位射频时，显式加参数 /radio；
rem   4) 路由参数已正确时直接跳过，不做 delete+add 空窗。
rem
rem  参数：
rem    /silent  静默执行，供登录自启调用
rem    /radio   允许复位无线射频（会瞬断数秒）
rem    /check   只读检查，不改动任何配置
rem ============================================================
setlocal EnableExtensions
color 0A
title 恢复内外网双通

set "SILENT=0"
set "ALLOW_RADIO=0"
set "CHECK_ONLY=0"
if /i "%~1"=="/silent" set "SILENT=1"
if /i "%~1"=="/radio"  set "ALLOW_RADIO=1"
if /i "%~1"=="/check"  set "CHECK_ONLY=1"
if /i "%~2"=="/silent" set "SILENT=1"
if /i "%~2"=="/radio"  set "ALLOW_RADIO=1"
if /i "%~2"=="/check"  set "CHECK_ONLY=1"
if /i "%~3"=="/silent" set "SILENT=1"
if /i "%~3"=="/radio"  set "ALLOW_RADIO=1"
if /i "%~3"=="/check"  set "CHECK_ONLY=1"

set "INTRANET_IP=11.0.53.84"
set "GW_FALLBACK=11.0.53.65"
set "WLAN_SSID=cplgjgcc2021"
set "PROXY=10.22.96.29:8080"
set "DNS_INT=10.33.176.66"
set "GW_WLAN=192.168.100.254"
set "ETH_IF="
set "GW="
set "LOCK=%TEMP%\dualnet_restore.lockdir"

echo.
echo ============================================================
echo   恢复内外网双通  （幂等版）
echo ============================================================
echo.

rem ---- 1. 管理员权限：只读检查模式不要求 ----
if "%CHECK_ONLY%"=="1" goto :adm_ok
net session >nul 2>&1
if not errorlevel 1 goto :adm_ok
echo [提示] 需要管理员权限，正在请求 UAC 提权...
set "PS_ELEV=Start-Process -FilePath '%~f0' -Verb RunAs"
if "%SILENT%"=="1" set "PS_ELEV=Start-Process -FilePath '%~f0' -ArgumentList '/silent' -Verb RunAs -WindowStyle Hidden"
powershell -NoProfile -Command "%PS_ELEV%" >nul 2>&1
if errorlevel 1 goto :err_elev
exit /b 0
:err_elev
echo [错误] 提权失败，请右键本文件选「以管理员身份运行」。
if "%SILENT%"=="0" pause
exit /b 1
:adm_ok

rem ---- 2. 单实例锁：避免登录自启与手动运行叠加 ----
if "%CHECK_ONLY%"=="1" goto :lock_ok
if not exist "%LOCK%" goto :lock_new
powershell -NoProfile -Command "$p='%LOCK%'; try { $t=((Get-Date)-(Get-Item -LiteralPath $p -Force).CreationTime).TotalSeconds } catch { $t=0 }; if ($t -lt 90) { exit 1 } else { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue; exit 0 }" >nul 2>&1
if errorlevel 1 goto :lock_busy
:lock_new
2>nul md "%LOCK%"
goto :lock_ok
:lock_busy
echo [跳过] 已有实例正在执行，本次不重复运行。
if "%SILENT%"=="0" pause
exit /b 0
:lock_ok

rem ---- 3. 定位内网网卡接口与网关 ----
for /f "tokens=1" %%i in ('powershell -NoProfile -Command "Get-NetIPAddress -IPAddress %INTRANET_IP% -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty InterfaceIndex" 2^>nul') do set "ETH_IF=%%i"
if not defined ETH_IF set "ETH_IF=7"
echo [1/4] 内网网卡: 接口索引 %ETH_IF%   IP %INTRANET_IP%

for /f "tokens=1" %%g in ('powershell -NoProfile -Command "Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Where-Object { $_.InterfaceIndex -eq %ETH_IF% -and $_.NextHop -ne '0.0.0.0' } | Select-Object -First 1 -ExpandProperty NextHop" 2^>nul') do set "GW=%%g"
if not defined GW set "GW=%GW_FALLBACK%"
echo        内网网关: %GW%

rem ---- 4. 无线：已连上目标 SSID 就完全不碰 ----
echo [2/4] 检查无线状态...
set "WLAN_OK=1"
powershell -NoProfile -Command "if ((netsh wlan show interfaces) -match '%WLAN_SSID%') { exit 0 } else { exit 1 }" >nul 2>&1
if errorlevel 1 set "WLAN_OK=0"

if "%WLAN_OK%"=="1" goto :wlan_done
echo        未连接 %WLAN_SSID%，准备发起连接
if "%CHECK_ONLY%"=="1" goto :wlan_done
if "%ALLOW_RADIO%"=="1" goto :wlan_radio
goto :wlan_connect
:wlan_radio
echo        [警告] 按参数复位无线射频，网络会瞬断数秒
netsh wlan set radios state=on >nul 2>&1
:wlan_connect
netsh wlan connect name="%WLAN_SSID%" >nul 2>&1
if errorlevel 1 goto :wlan_fail
echo        已发起连接请求，等待 3 秒...
ping -n 4 127.0.0.1 >nul 2>&1
goto :wlan_done
:wlan_fail
echo        警告: 连接请求失败，请检查无线开关或热点是否在范围内
:wlan_done

rem ---- 5. 静态路由：已正确就不动，否则重建 ----
if "%CHECK_ONLY%"=="1" goto :route_skip
set "ROUTE_OK=0"
powershell -NoProfile -Command "if (@(Get-NetRoute -DestinationPrefix '10.0.0.0/8','11.0.0.0/8' -ErrorAction SilentlyContinue | Where-Object { $_.NextHop -eq '%GW%' -and $_.InterfaceIndex -eq %ETH_IF% }).Count -ge 2) { exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 set "ROUTE_OK=1"
if "%ROUTE_OK%"=="1" goto :route_keep
echo [3/4] 配置内网静态路由（重建）...
route delete 10.0.0.0 mask 255.0.0.0 >nul 2>&1
route -p delete 10.0.0.0 mask 255.0.0.0 >nul 2>&1
route delete 11.0.0.0 mask 255.0.0.0 >nul 2>&1
route -p delete 11.0.0.0 mask 255.0.0.0 >nul 2>&1
route -p add 10.0.0.0 mask 255.0.0.0 %GW% IF %ETH_IF% metric 20 >nul 2>&1
route -p add 11.0.0.0 mask 255.0.0.0 %GW% IF %ETH_IF% metric 20 >nul 2>&1
echo        已写入 10.0.0.0/8 与 11.0.0.0/8，指向 %GW%（IF %ETH_IF%）
goto :route_ok
:route_keep
echo [3/4] 内网静态路由已正确，不重建
goto :route_ok
:route_skip
echo [3/4] 检查模式：跳过路由写入
:route_ok

rem ---- 6. 连通性验证 ----
echo [4/4] 连通性验证:
echo.
echo   --- 内网 ---
ping -n 1 -w 800 10.22.96.29 >nul 2>&1 && echo     10.22.96.29   内网代理   OK || echo     10.22.96.29   内网代理   FAIL
ping -n 1 -w 800 %DNS_INT%   >nul 2>&1 && echo     %DNS_INT%    内网DNS    OK || echo     %DNS_INT%    内网DNS    FAIL
echo   --- 外网 ---
ping -n 1 -w 800 %GW_WLAN%   >nul 2>&1 && echo     %GW_WLAN%    WLAN网关   OK || echo     %GW_WLAN%    WLAN网关   FAIL
ping -n 1 -w 800 223.5.5.5   >nul 2>&1 && echo     223.5.5.5     公网       OK || echo     223.5.5.5     公网       FAIL
echo   --- 代理 ---
curl -s -m 10 -x http://%PROXY% -o nul -w "    GitHub via proxy: HTTP %%{http_code}  （000 表示不通）\n" https://github.com 2>nul

rem ---- 7. 收尾 ----
if "%CHECK_ONLY%"=="0" rmdir "%LOCK%" 2>nul

echo.
echo ============================================================
echo   完成。本次未复位无线射频，不会造成网络瞬断。
echo   - 公网 FAIL 但代理 HTTP 200：正常，公网走代理即可
echo   - 内网 FAIL：检查内网网线是否插好
echo   - 可重复执行：路由已正确则不动，无线已连接则不重连
echo ============================================================
echo.
if "%SILENT%"=="0" pause
endlocal