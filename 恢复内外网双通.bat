@echo off
chcp 65001 >nul 2>&1
rem ============================================================
rem  Restore dual-network: internal LAN cable always + WLAN wifi
rem  Usage: right-click Run as admin; auto-elevates if not admin
rem  Steps: 1) enable WLAN radio 2) connect saved WLAN
rem         3) add static routes 4) verify connectivity
rem  Usage with /silent: no pause (for auto-start at login)
rem  Idempotent: routes deleted before re-adding
rem ============================================================
setlocal
color 0A
title 恢复内外网双通
set "SILENT=0"
if /i "%~1"=="/silent" set "SILENT=1"

echo.
echo ============================================================
echo   恢复内外网双通  (F:\360\src)
echo ============================================================
echo.

rem ---- 1. auto request admin privileges ----
net session >nul 2>&1
if errorlevel 1 (
    echo [提示] 需要管理员权限，正在请求 UAC 提权...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '/silent' -Verb RunAs -WindowStyle Hidden" >nul 2>&1
    if errorlevel 1 (
        echo [错误] 提权失败，请右键本文件 - 以管理员身份运行。
        if "%SILENT%"=="0" pause
        exit /b 1
    )
    exit /b 0
)

rem ---- 2. locate ethernet interface index by IP 11.0.53.84 ----
set "ETH_IF=7"
for /f "tokens=1" %%i in ('powershell -NoProfile -Command "Get-NetIPAddress -IPAddress 11.0.53.84 -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty InterfaceIndex" 2^>nul') do set "ETH_IF=%%i"
echo [1/4] 内网网卡接口索引: %ETH_IF%

rem ---- 3. enable WLAN radio and connect saved profile ----
echo [2/4] 启用无线并连接 WLAN...
netsh wlan set radios state=on >nul 2>&1
netsh wlan connect name="cplgjgcc2021" >nul 2>&1
if errorlevel 1 (
    echo        警告: WLAN 连接未成功（可能已连上，或热点不在范围内）
) else (
    echo        已发起 WLAN 连接请求
)

rem ---- 4. add static routes (delete first, idempotent) ----
echo [3/4] 配置内网静态路由...
route delete 10.0.0.0 mask 255.0.0.0 >nul 2>&1
route delete 11.0.0.0 mask 255.0.0.0 >nul 2>&1
route -p add 10.0.0.0 mask 255.0.0.0 11.0.53.65 IF %ETH_IF% metric 20 >nul 2>&1
route -p add 11.0.0.0 mask 255.0.0.0 11.0.53.65 IF %ETH_IF% metric 20 >nul 2>&1
echo        已添加 10.0.0.0/8 与 11.0.0.0/8 -^> 11.0.53.65 IF %ETH_IF%

rem ---- wait for WLAN IP ----
ping -n 4 127.0.0.1 >nul 2>&1

rem ---- 5. verify via ping exit code (encoding-safe) ----
echo [4/4] 连通性验证：
echo.
echo   --- 内网 ---
ping -n 1 -w 800 10.22.96.29  >nul 2>&1 && echo    10.22.96.29   (内网代理)  OK || echo    10.22.96.29   (内网代理)  FAIL
ping -n 1 -w 800 10.33.176.66 >nul 2>&1 && echo    10.33.176.66  (内网DNS)   OK || echo    10.33.176.66  (内网DNS)   FAIL
echo   --- 外网 ---
ping -n 1 -w 800 192.168.100.254 >nul 2>&1 && echo    192.168.100.254 (WLAN网关) OK || echo    192.168.100.254 (WLAN网关) FAIL
ping -n 1 -w 800 223.5.5.5      >nul 2>&1 && echo    223.5.5.5     (公网)     OK || echo    223.5.5.5     (公网)     FAIL
echo   --- 代理 ---
curl -s -m 10 -x http://10.22.96.29:8080 -o nul -w "    GitHub via proxy: HTTP %%{http_code}\n" https://github.com 2>nul || echo    GitHub via proxy: check failed

echo.
echo ============================================================
echo   完成说明:
echo   - 公网 FAIL 但代理 HTTP 200: 正常,公网走代理即可
echo   - 内网 FAIL: 检查内网网线是否插好
echo   - 接口索引可用 route print 核对（默认 7=以太网）
echo ============================================================
echo.
if "%SILENT%"=="0" pause
endlocal
