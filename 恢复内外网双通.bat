@echo off
chcp 936 >nul 2>&1
rem ============================================================
rem  恢复内外网双通（稳定版 / 幂等 / 可守护）
rem  F:\360\src\恢复内外网双通.bat
rem
rem  内网：有线网卡（按 IP 11.0.53.84 自动定位接口）
rem  外网：WLAN cplgjgcc2021
rem
rem  设计原则：
rem   1) 只补缺失的路由与连接，已正确的一律不动，避免瞬断；
rem   2) 默认不复位无线射频（Intel 网卡会先关再开，长连接会掉）；
rem   3) 内网默认路由只降优先级不删除，静态路由精确指向内网；
rem   4) 每次运行做连通性验证，/loop 可常驻自愈。
rem
rem  本文件必须保存为 GBK(936) 编码，不要改成 UTF-8：
rem  cmd 在 UTF-8 无 BOM 的 bat 里执行 chcp 后会按字符偏移读错字节，
rem  中文注释行会被拆成片段当成命令执行（旧版运行报错的根因）。
rem
rem  参数（可组合，任意顺序）：
rem    /silent  静默，供登录自启调用
rem    /radio   允许复位无线射频（会瞬断数秒）
rem    /check   只读检查，不改动任何配置
rem    /loop    守护模式，每 60 秒复查一次（隐含静默）
rem ============================================================
setlocal EnableExtensions EnableDelayedExpansion
color 0A
title 恢复内外网双通

set "SILENT=0"
set "ALLOW_RADIO=0"
set "CHECK_ONLY=0"
set "LOOP=0"
for %%a in (%*) do (
    if /i "%%~a"=="/silent" set "SILENT=1"
    if /i "%%~a"=="/radio"  set "ALLOW_RADIO=1"
    if /i "%%~a"=="/check"  set "CHECK_ONLY=1"
    if /i "%%~a"=="/loop"   set "LOOP=1"
)
if "%LOOP%"=="1" set "SILENT=1"
if "%CHECK_ONLY%"=="1" set "LOOP=0"
if "%CHECK_ONLY%"=="1" set "SILENT=1"

set "INTRANET_IP=11.0.53.84"
set "GW_FALLBACK=11.0.53.65"
set "WLAN_SSID=cplgjgcc2021"
set "PROXY=10.22.96.29:8080"
set "DNS_INT=10.33.176.66"
set "GW_WLAN=192.168.100.254"
set "WLAN_IF="
set "ETH_IF="
set "GW="
set "LOCK=%TEMP%\dualnet_restore.lockdir"

echo.
echo ============================================================
echo   恢复内外网双通  （稳定版）
echo ============================================================
echo.

rem ---- 1. 管理员权限：只读检查模式不要求 ----
if "%CHECK_ONLY%"=="1" goto :adm_ok
net session >nul 2>&1
if not errorlevel 1 goto :adm_ok
echo [提示] 需要管理员权限，正在请求 UAC 提权...
set "PS_ELEV=Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
if "%SILENT%"=="1" set "PS_ELEV=Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs -WindowStyle Hidden"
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
powershell -NoProfile -Command "$p='%LOCK%'; try { $t=((Get-Date)-(Get-Item -LiteralPath $p -Force).LastWriteTime).TotalSeconds } catch { $t=0 }; if ($t -lt 600) { exit 1 } else { Remove-Item -LiteralPath $p -Recurse -Force -EA SilentlyContinue; exit 0 }" >nul 2>&1
if errorlevel 1 goto :lock_busy
:lock_new
2>nul md "%LOCK%"
goto :lock_ok
:lock_busy
echo [跳过] 已有实例正在执行，本次不重复运行。
if "%SILENT%"=="0" pause
exit /b 0
:lock_ok

:run_once
echo ------------------------------------------------------------
echo [%DATE% %TIME%] 开始检查（内网 %INTRANET_IP% / 外网 %WLAN_SSID%）

rem ---- 3. 定位内网网卡接口与网关 ----
for /f "tokens=1" %%i in ('powershell -NoProfile -Command "Get-NetIPAddress -IPAddress %INTRANET_IP% -EA SilentlyContinue | Select-Object -First 1 -ExpandProperty InterfaceIndex" 2^>nul') do set "ETH_IF=%%i"
if not defined ETH_IF set "ETH_IF=7"
for /f "tokens=1" %%g in ('powershell -NoProfile -Command "Get-NetRoute -DestinationPrefix '0.0.0.0/0' -EA SilentlyContinue | Where-Object { $_.InterfaceIndex -eq %ETH_IF% -and $_.NextHop -ne '0.0.0.0' } | Select-Object -First 1 -ExpandProperty NextHop" 2^>nul') do set "GW=%%g"
if not defined GW set "GW=%GW_FALLBACK%"
echo [1/5] 内网网卡: 接口 %ETH_IF%   IP %INTRANET_IP%   网关 %GW%

for /f "tokens=1" %%w in ('powershell -NoProfile -Command "Get-NetAdapter -Name 'WLAN' -EA SilentlyContinue | Select-Object -First 1 -ExpandProperty ifIndex" 2^>nul') do set "WLAN_IF=%%w"
if not defined WLAN_IF set "WLAN_IF=19"
echo        WLAN 接口: %WLAN_IF%   外网网关 %GW_WLAN%

rem ---- 4. 无线：已连上目标 SSID 就完全不碰；否则重连并等待确认 ----
echo [2/5] 检查无线状态...
set "WLAN_OK=0"
netsh wlan show interfaces | findstr /i /c:"SSID" | findstr /i /c:"%WLAN_SSID%" >nul 2>&1
if not errorlevel 1 set "WLAN_OK=1"
if "%WLAN_OK%"=="1" goto :wlan_done
echo        未连接 %WLAN_SSID%，准备重连
if "%CHECK_ONLY%"=="1" goto :wlan_done
if "%ALLOW_RADIO%"=="1" goto :wlan_radio
goto :wlan_connect
:wlan_radio
echo        [警告] 按参数复位无线射频，网络会瞬断数秒
netsh wlan set radios state=on >nul 2>&1
:wlan_connect
netsh wlan connect name="%WLAN_SSID%" ssid="%WLAN_SSID%" >nul 2>&1
set /a TRIES=0
:wlan_wait
ping -n 3 127.0.0.1 >nul 2>&1
netsh wlan show interfaces | findstr /i /c:"SSID" | findstr /i /c:"%WLAN_SSID%" >nul 2>&1
if not errorlevel 1 goto :wlan_connected
set /a TRIES+=1
if %TRIES% LSS 8 goto :wlan_wait
echo        [警告] 20 秒内未连上 %WLAN_SSID%，请检查热点与无线开关
goto :wlan_done
:wlan_connected
set "WLAN_OK=1"
echo        已连接 %WLAN_SSID%
:wlan_done
if "%WLAN_OK%"=="1" echo        无线状态: OK
if "%CHECK_ONLY%"=="1" goto :route_skip

rem ---- 5. 内网静态路由：已正确就不动，否则重建 ----
set "ROUTE_OK=0"
powershell -NoProfile -Command "if (@(Get-NetRoute -DestinationPrefix '10.0.0.0/8','11.0.0.0/8' -EA SilentlyContinue | Where-Object { $_.NextHop -eq '%GW%' -and $_.InterfaceIndex -eq %ETH_IF% }).Count -ge 2) { exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 set "ROUTE_OK=1"
if "%ROUTE_OK%"=="1" goto :route_keep
echo [3/5] 配置内网静态路由（重建）...
route delete 10.0.0.0 mask 255.0.0.0 >nul 2>&1
route -p delete 10.0.0.0 mask 255.0.0.0 >nul 2>&1
route delete 11.0.0.0 mask 255.0.0.0 >nul 2>&1
route -p delete 11.0.0.0 mask 255.0.0.0 >nul 2>&1
route -p add 10.0.0.0 mask 255.0.0.0 %GW% IF %ETH_IF% metric 20 >nul 2>&1
route -p add 11.0.0.0 mask 255.0.0.0 %GW% IF %ETH_IF% metric 20 >nul 2>&1
echo        已写入 10.0.0.0/8 与 11.0.0.0/8，指向 %GW%（IF %ETH_IF%）
goto :route_default
:route_keep
echo [3/5] 内网静态路由已正确，不重建

rem ---- 6. 默认路由：外网优先 + 内网默认路由降优先级 ----
:route_default
echo [4/5] 校准默认路由...
if "%WLAN_OK%"=="0" goto :default_skip
powershell -NoProfile -Command "$r=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -EA SilentlyContinue | Where-Object { $_.InterfaceIndex -eq %WLAN_IF% -and $_.NextHop -eq '%GW_WLAN%' }); if ($r.Count -gt 0) { exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 goto :default_wlan_ok
route add 0.0.0.0 mask 0.0.0.0 %GW_WLAN% IF %WLAN_IF% metric 5 >nul 2>&1
echo        补写外网默认路由 %GW_WLAN%（IF %WLAN_IF% metric 5）
:default_wlan_ok
powershell -NoProfile -Command "$r=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -EA SilentlyContinue | Where-Object { $_.InterfaceIndex -eq %ETH_IF% -and $_.NextHop -eq '%GW%' }); if ($r.Count -gt 0 -and $r[0].RouteMetric -lt 400) { exit 1 } else { exit 0 }" >nul 2>&1
if not errorlevel 1 goto :default_skip
route change 0.0.0.0 mask 0.0.0.0 %GW% metric 400 IF %ETH_IF% >nul 2>&1
echo        内网默认路由降为 metric 400（只作备用，不抢公网流量）
goto :route_done
:default_skip
echo        默认路由已正确或无线未就绪，跳过写入
goto :route_done
:route_skip
echo [3/5] 检查模式：跳过静态路由写入
echo [4/5] 检查模式：跳过默认路由校准
:route_done

rem ---- 7. 连通性验证 ----
echo [5/5] 连通性验证:
echo.
echo   --- 内网 ---
ping -n 1 -w 800 10.22.96.29 >nul 2>&1 && echo     10.22.96.29   内网代理   OK || echo     10.22.96.29   内网代理   FAIL
ping -n 1 -w 800 %DNS_INT%   >nul 2>&1 && echo     %DNS_INT%    内网DNS    OK || echo     %DNS_INT%    内网DNS    FAIL
echo   --- 外网 ---
ping -n 1 -w 800 %GW_WLAN%   >nul 2>&1 && echo     %GW_WLAN%    WLAN网关   OK || echo     %GW_WLAN%    WLAN网关   FAIL
ping -n 1 -w 800 223.5.5.5   >nul 2>&1 && echo     223.5.5.5     公网       OK || echo     223.5.5.5     公网       FAIL
echo   --- 路由摘要 ---
powershell -NoProfile -Command "Get-NetRoute -DestinationPrefix '0.0.0.0/0' -EA SilentlyContinue | ForEach-Object { '     IF ' + $_.InterfaceIndex + '  ' + $_.NextHop + '  metric ' + $_.RouteMetric }"
echo   --- 代理 ---
curl -s -m 8 -x http://%PROXY% -o nul -w "    GitHub via proxy: HTTP %%{http_code}  (000 = proxy unavailable)\n" https://github.com 2>nul
curl -s -m 8 -o nul -w "    GitHub direct   : HTTP %%{http_code}  (000 = no direct route)\n" https://github.com 2>nul

if not "%LOOP%"=="1" goto :finish
echo [%TIME%] 守护模式：60 秒后复查，Ctrl+C 退出
powershell -NoProfile -Command "(Get-Item -LiteralPath '%LOCK%' -EA SilentlyContinue).LastWriteTime = Get-Date" >nul 2>&1
ping -n 61 127.0.0.1 >nul 2>&1
goto :run_once

:finish
if "%CHECK_ONLY%"=="0" rmdir "%LOCK%" 2>nul
echo.
echo ============================================================
echo   检查完成。未复位无线射频则不会造成网络瞬断。
echo   - 内网靠 10/8 与 11/8 静态路由，外网靠 WLAN 默认路由
echo   - 公网 FAIL：先看 [2/5] 无线是否已连上目标 SSID
echo   - 代理 000：代理服务本身不可用，不代表内网不通
echo   - 可重复执行；需要长期自愈用 /silent /loop
echo ============================================================
echo.
if "%SILENT%"=="0" pause
endlocal
exit /b 0
