@echo off
setlocal EnableExtensions EnableDelayedExpansion
set "SYSCP=%SystemRoot%\System32\chcp.com"
"%SYSCP%" 936 >nul 2>&1
rem ==================================================================
rem  恢复内外网双通.bat   稳定版 v3
rem ------------------------------------------------------------------
rem  解决三件事：
rem    1) 无线一抖外网就没了、豆包显示离线；
rem    2) 有线内网"系统不在线"（11/26 网段双网卡冲突）；
rem    3) 掉线后不会自愈（原来必须手动双击）。
rem
rem  本机排查出的四个根因（脚本按此逐条治）：
rem    A. 存在持久默认路由 0.0.0.0/0 -> 11.0.53.65，而 11.0.53.65 是许可
rem       服务虚拟网卡（以太网 2 / VirtNet）自己的地址，此口不通外网。
rem       它一旦被选中，外网流量进死胡同 -> "系统不在线 / 豆包离线"。
rem    B. 三张网卡 AutomaticMetric 全为 Enabled：无线速率在 150/180Mbps
rem       之间跳变时跃点重算，有线或虚拟网卡可能反超无线。
rem       本脚本钉死跃点：无线 10 / 有线 20 / 许可虚拟 5000。
rem    C. 无线网卡被允许断电休眠、电池档"中等节能"、驱动开包合并，
rem       造成实测 38 分钟才重连的长断线。本脚本全部改掉。
rem    D. 11.0.53.64/26 同时挂在有线网卡与许可虚拟网卡上（强主机模型），
rem       内网时通时不通。本脚本把两张卡改成弱主机收发。
rem
rem  编码纪律：本文件必须保存为 GBK(936)。不要改成 UTF-8，也不要 chcp 65001：
rem  cmd 执行 chcp 后按字符偏移续读文件会错字节，中文注释会被拆成
rem  片段当命令执行（v2 的头注事故就是这个）。
rem
rem  写法纪律：外部命令一律用绝对路径（PATH 被改坏也能跑）；绝不在
rem  for /f 的反引号里嵌带引号的命令（cmd 引号配对会截断），所有
rem  探测交给 PowerShell 写 ASCII 键值文件，bat 只读文件。
rem
rem  用法：
rem    恢复内外网双通.bat                     单次修复，窗口保留
rem    恢复内外网双通.bat /silent             单次修复，10 秒后自动关窗
rem    恢复内外网双通.bat /loop               常驻看门狗（推荐：掉线自愈）
rem    恢复内外网双通.bat /loop /interval=45  自检间隔秒（默认 45，范围 20-600）
rem    恢复内外网双通.bat /check              只读体检，不改任何设置
rem    恢复内外网双通.bat /radio              应急：复位无线网卡并恢复出厂默认
rem    恢复内外网双通.bat /restore            撤销本脚本的改动
rem    恢复内外网双通.bat /task               注册计划任务（开机+登录自愈）
rem    恢复内外网双通.bat /untask             删除计划任务
rem ==================================================================

rem ---- 0. 绝对路径，抗 PATH 破坏 ----
set "SYS=%SystemRoot%\System32"
set "PS=%SYS%\WindowsPowerShell\v1.0\powershell.exe"
set "ROUTE=%SYS%\route.exe"
set "NETSH=%SYS%\netsh.exe"
set "PING=%SYS%\ping.exe"
set "PWC=%SYS%\powercfg.exe"
set "SCHT=%SYS%\schtasks.exe"
set "FIND=%SYS%\find.exe"

rem ---- 1. 可调参数 ----
set "SILENT=0"
set "LOOPMODE=0"
set "CHECK_ONLY=0"
set "DORADIO=0"
set "DORESTORE=0"
set "DOTASK=0"
set "INTERVAL=45"
set "WLAN_SSID=cplgjgcc2021"
set "INTRANET_IP=11.0.53.84"
set "GW=11.0.53.65"
set "PROXY=http://10.22.96.29:8080"
set "PROXY_IP=10.22.96.29"
set "PROXY_PORT=8080"
set "DOUBAO=https://www.doubao.com/"
set "EXT_IP=223.5.5.5"
set "INT_TEST=10.33.176.66"
set "EXT_SUB=192.168.100."
set "M_WLAN=10"
set "M_ETH=20"
set "M_VIRT=5000"
set "M_ETH_DEFAULT=5000"

rem ---- 2. 解析参数（纯延迟展开字符串比较，不依赖外部命令）----
for %%a in (%*) do (
    set "A=%%~a"
    if /i "!A!"=="/silent"     set "SILENT=1"
    if /i "!A!"=="/loop"       set "LOOPMODE=1"
    if /i "!A!"=="/check"      set "CHECK_ONLY=1"
    if /i "!A!"=="/radio"      set "DORADIO=1"
    if /i "!A!"=="/restore"    set "DORESTORE=1"
    if /i "!A!"=="/task"       set "DOTASK=1"
    if /i "!A!"=="/untask"     set "DOTASK=2"
    if /i "!A:~0,9!"=="/interval" set "INTERVAL=!A:~10!"
    if /i "!A:~0,5!"=="/ssid"     set "WLAN_SSID=!A:~6!"
)
set "INTERVAL=%INTERVAL: =%"
for /f "delims=0123456789 tokens=1" %%x in ("%INTERVAL%") do set "INTERVAL=45"
if %INTERVAL% LSS 20 set "INTERVAL=20"
if %INTERVAL% GTR 600 set "INTERVAL=600"

set "LOGD=C:\ProgramData\dualnet"
set "LOGF=%LOGD%\dualnet.log"
set "PROBE=%LOGD%\probe.txt"
set "VFY=%LOGD%\verify.txt"
set "BOUNCE=%LOGD%\bounce.txt"
set "LOCKD=%LOGD%\running.lockdir"
set "HB=%LOGD%\running.lockdir\hb.txt"
set "TASKNAME=DualNetRestore"
if not exist "%LOGD%" md "%LOGD%" >nul 2>&1

echo.
echo ============================================================
echo   恢复内外网双通  稳定版 v3
echo   内网 %INTRANET_IP%   外网 WLAN !WLAN_SSID!
echo ============================================================
echo.

rem ---- 3. 管理员权限（/check 只读，不需要）----
if "%CHECK_ONLY%"=="1" goto :adm_ok
"%SYS%\net.exe" session >nul 2>&1
if not errorlevel 1 goto :adm_ok
echo [提示] 需要管理员权限，正在请求 UAC 授权...
set "EARGS="
if "%SILENT%"=="1"    set "EARGS=/silent"
if "%LOOPMODE%"=="1"  set "EARGS=%EARGS% /loop"
if "%DORADIO%"=="1"   set "EARGS=%EARGS% /radio"
if "%DORESTORE%"=="1" set "EARGS=%EARGS% /restore"
if "%DOTASK%"=="1"    set "EARGS=%EARGS% /task"
if "%DOTASK%"=="2"    set "EARGS=%EARGS% /untask"
set "EARGS=%EARGS% /interval=%INTERVAL%"
set "PS_ELEV=$a='%EARGS%'; $p='%~f0'; Start-Process -FilePath $p -ArgumentList $a -Verb RunAs"
if "%SILENT%"=="1" set "PS_ELEV=$a='%EARGS%'; $p='%~f0'; Start-Process -FilePath $p -ArgumentList $a -Verb RunAs -WindowStyle Hidden"
"%PS%" -NoProfile -Command "%PS_ELEV%" >nul 2>&1
if errorlevel 1 (
    echo [错误] 未获得管理员权限，无法修改路由与网卡设置。
    if "%SILENT%"=="0" pause
    exit /b 1
)
endlocal & exit /b 0
:adm_ok

rem ---- 4. 一次性动作分支 ----
if "%DOTASK%"=="1"    goto :do_task
if "%DOTASK%"=="2"    goto :do_untask
if "%DORADIO%"=="1"   goto :do_radio
if "%DORESTORE%"=="1" goto :do_restore

rem ---- 5. 看门狗单实例：心跳锁 ----
if "%LOOPMODE%"=="0" goto :run_once
if exist "%HB%" (
    "%PS%" -NoProfile -Command "$t=[long](Get-Content -LiteralPath '%HB%' -EA SilentlyContinue); if((Get-Date).Ticks - $t -lt (3 * %INTERVAL% * 10000000)){ exit 1 }; exit 0" >nul 2>&1
    if errorlevel 1 (
        echo [提示] 已有看门狗在运行，本次退出（间隔 %INTERVAL% 秒）。
        echo        若要停止它：任务管理器结束对应 cmd 窗口，或运行 /untask。
        if "%SILENT%"=="0" pause
        exit /b 0
    )
    echo [提示] 发现失效的心跳锁，接管看门狗。
)
if not exist "%LOCKD%" md "%LOCKD%" >nul 2>&1
call :heartbeat
call :log "LOOP start interval=%INTERVAL%s"
echo [看门狗] 每 %INTERVAL% 秒自检一次；关闭窗口即停止。
echo.

:run_once
rem ---- 6. 探测现状 ----
call :probe
if not exist "%PROBE%" (
    echo [警告] 接口探测失败，按默认有线 7 / 无线 19 处理。
    set "ETH_IF=7"
    set "WLAN_IF=19"
    set "VIRT_IF=0"
    set "ETH_GW=%GW%"
    goto :probe_ok
)
set "ETH_IF=0"
set "WLAN_IF=0"
set "VIRT_IF=0"
set "ETH_GW=%GW%"
set "DEFIF="
set "DEFNH="
set "GHOST="
set "WSTATE="
set "WIP="
set "SSIDNOW="
set "MW_MET="
set "ME_MET="
for /f "usebackq tokens=1,* delims==" %%k in ("%PROBE%") do (
    if "%%k"=="ETH"    set "ETH_IF=%%l"
    if "%%k"=="WLAN"   set "WLAN_IF=%%l"
    if "%%k"=="VIRT"   set "VIRT_IF=%%l"
    if "%%k"=="ETHGW"  set "ETH_GW=%%l"
    if "%%k"=="DEFIF"  set "DEFIF=%%l"
    if "%%k"=="DEFNH"  set "DEFNH=%%l"
    if "%%k"=="GHOST"  set "GHOST=%%l"
    if "%%k"=="WSTATE" set "WSTATE=%%l"
    if "%%k"=="WIP"    set "WIP=%%l"
    if "%%k"=="SSID"   set "SSIDNOW=%%l"
    if "%%k"=="MW"     set "MW_MET=%%l"
    if "%%k"=="ME"     set "ME_MET=%%l"
    if "%%k"=="PWSAVE" set "PWSAVE=%%l"
    if "%%k"=="PSAVE"  set "PSAVE=%%l"
)
:probe_ok
if "%ETH_IF%"=="0" set "ETH_IF=7"
if "%WLAN_IF%"=="0" set "WLAN_IF=19"
echo [%DATE% %TIME%] 有线 IF%ETH_IF%  无线 IF%WLAN_IF%  许可虚拟 IF%VIRT_IF%  内网网关 %ETH_GW%
echo               无线状态 !WSTATE!  地址 !WIP!  已连SSID !SSIDNOW!
if not "!GHOST!"=="" echo               危险：默认路由同时存在于非无线接口 !GHOST!（外网死胡同）
if /i not "!PWSAVE!"=="False" echo               危险：无线网卡仍被允许断电休眠（Enable=!PWSAVE!），这是长断线主因
if not "!PSAVE!"=="0/0" echo               注意：无线节能模式 交流/直流=!PSAVE!（期望 0/0 最高性能）
call :log "IF eth=%ETH_IF% wlan=%WLAN_IF% virt=%VIRT_IF% gw=%ETH_GW% wstate=%WSTATE% ghost=%GHOST%"

rem ---- 7. [1/6] 钉死接口度量 ----
if "%CHECK_ONLY%"=="1" goto :s1_show
set "PS_MET=$ErrorActionPreference='SilentlyContinue'; $ix=@([int]'%WLAN_IF%',[int]'%ETH_IF%'); $mt=@(%M_WLAN%,%M_ETH%); for($j=0;$j -lt 2;$j++){ if($ix[$j] -le 0){ continue }; $n=Get-NetIPInterface -InterfaceIndex $ix[$j] -AddressFamily IPv4; if($n -and ($n.AutomaticMetric -ne 'Disabled' -or [int]$n.InterfaceMetric -ne $mt[$j])){ Set-NetIPInterface -InterfaceIndex $ix[$j] -AddressFamily IPv4 -AutomaticMetric Disabled -InterfaceMetric $mt[$j] } }"
if not "%VIRT_IF%"=="0" set "PS_MET=%PS_MET%; Set-NetIPInterface -InterfaceIndex ([int]'%VIRT_IF%') -AddressFamily IPv4 -AutomaticMetric Disabled -InterfaceMetric %M_VIRT%"
"%PS%" -NoProfile -Command "%PS_MET%" >nul 2>&1
echo [1/6] 跃点钉死：无线 %M_WLAN% / 有线 %M_ETH% / 许可虚拟 %M_VIRT%（自动跃点关闭）
call :log "METRIC wlan=%M_WLAN% eth=%M_ETH% virt=%M_VIRT%"
:s1_show
call :probe
for /f "usebackq tokens=1,* delims==" %%k in ("%PROBE%") do (
    if "%%k"=="MW"    set "MW_MET=%%l"
    if "%%k"=="ME"    set "ME_MET=%%l"
    if "%%k"=="GHOST" set "GHOST=%%l"
)
echo               现状：无线跃点 !MW_MET!   有线跃点 !ME_MET!
for /f "tokens=1 delims=/" %%a in ("!MW_MET!") do set "MW_V=%%a"
for /f "tokens=2 delims=/" %%b in ("!MW_MET!") do set "MW_A=%%b"
if not "!MW_V!"=="" if !MW_V! GTR %M_ETH% echo               危险：无线跃点高于有线，外网会优先走有线死路
if not "!MW_A!"=="" if /i not "!MW_A!"=="Disabled" echo               危险：无线自动跃点仍开启，速率变化时会重算

rem ---- 8. [2/6] 删除挂在许可虚拟网卡上的默认路由 ----
if "%CHECK_ONLY%"=="1" goto :s2_show
rem GHOST 由上一步探针给出：非无线/非有线接口上的默认路由，才需要清
if "!GHOST!"=="" (
    echo [2/6] 无死胡同默认路由，无需清理
    goto :s2_show
)
if "%VIRT_IF%"=="0" (
    echo [2/6] 未发现许可虚拟网卡，跳过死胡同路由清理
    goto :s2_show
)
"%PS%" -NoProfile -Command "Remove-NetRoute -DestinationPrefix '0.0.0.0/0' -InterfaceIndex ([int]'%VIRT_IF%') -Confirm:$false -EA SilentlyContinue" >nul 2>&1
"%ROUTE%" -p delete 0.0.0.0 mask 0.0.0.0 %GW% >nul 2>&1
"%ROUTE%" delete 0.0.0.0 mask 0.0.0.0 %GW% IF %VIRT_IF% >nul 2>&1
"%PS%" -NoProfile -Command "$r=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -InterfaceIndex ([int]'%ETH_IF%') -EA SilentlyContinue | Where-Object { $_.NextHop -ne '0.0.0.0' }); if($r.Count -gt 0 -and [int]$r[0].RouteMetric -lt %M_ETH_DEFAULT%){ Set-NetRoute -DestinationPrefix '0.0.0.0/0' -InterfaceIndex ([int]'%ETH_IF%') -NextHop '%ETH_GW%' -RouteMetric %M_ETH_DEFAULT% -Confirm:$false }" >nul 2>&1
echo [2/6] 已删除 IF%VIRT_IF% 上的默认路由（含持久项）；有线默认降为兜底 %M_ETH_DEFAULT%
call :log "GHOST-ROUTE removed on IF%VIRT_IF%; wired default -> %M_ETH_DEFAULT%"
:s2_show
call :probe
for /f "usebackq tokens=1,* delims==" %%k in ("%PROBE%") do (
    if "%%k"=="GHOST" set "GHOST=%%l"
    if "%%k"=="DEFIF" set "DEFIF=%%l"
    if "%%k"=="DEFNH" set "DEFNH=%%l"
)
echo               默认出口：IF !DEFIF! via !DEFNH!
if not "!GHOST!"=="" (echo               仍存在 !GHOST!) else (echo               默认出口仅无线，正确)

rem ---- 9. [3/6] 内网持久路由（正确就不动，避免瞬断）----
set "ROUTE_OK=0"
"%PS%" -NoProfile -Command "$k=@(Get-NetRoute -DestinationPrefix '10.0.0.0/8','11.0.0.0/8' -EA SilentlyContinue | Where-Object { $_.NextHop -eq '%ETH_GW%' -and $_.InterfaceIndex -eq [int]'%ETH_IF%' }); if($k.Count -ge 2){ exit 0 }; exit 1" >nul 2>&1
if not errorlevel 1 set "ROUTE_OK=1"
if "%ROUTE_OK%"=="1" (echo [3/6] 内网路由已正确：10/8 与 11/8 -^> %ETH_GW% IF%ETH_IF% & goto :s3_done)
if "%CHECK_ONLY%"=="1" (echo [3/6] 只读模式：内网持久路由需要重建（10/8 与 11/8） & goto :s3_done)
echo [3/6] 重建内网持久路由 10.0.0.0/8 与 11.0.0.0/8 -^> %ETH_GW% IF %ETH_IF%
"%ROUTE%" delete 10.0.0.0 mask 255.0.0.0 >nul 2>&1
"%ROUTE%" delete 11.0.0.0 mask 255.0.0.0 >nul 2>&1
"%ROUTE%" -p add 10.0.0.0 mask 255.0.0.0 %ETH_GW% metric %M_ETH% if %ETH_IF% >nul 2>&1
if errorlevel 1 echo      [失败] 10.0.0.0/8 添加失败
"%ROUTE%" -p add 11.0.0.0 mask 255.0.0.0 %ETH_GW% metric %M_ETH% if %ETH_IF% >nul 2>&1
if errorlevel 1 echo      [失败] 11.0.0.0/8 添加失败
call :log "ROUTE rebuild 10/8 11/8 -> %ETH_GW% IF%ETH_IF%"
:s3_done

rem ---- 10. [4/6] 无线链路：仅在没拿到地址时才重连 ----
if "%CHECK_ONLY%"=="1" (echo [4/6] 只读模式：跳过无线连接动作（当前 !WSTATE! / !WIP!） & goto :s4_done)
echo [4/6] 无线状态 %WSTATE%  地址 %WIP%
set "NEED_CONNECT=1"
"%PS%" -NoProfile -Command "$v='%WIP%'; if($v -like '*%EXT_SUB%*'){ exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 set "NEED_CONNECT=0"
if "%NEED_CONNECT%"=="0" (
    echo      已拿到外网地址，不做重连（旧版每次抢连正是掉线来源）
    goto :s4_done
)
echo      未获得 %EXT_SUB%* 地址，发起重连...
"%NETSH%" wlan set autoconfig enabled=yes interface="WLAN" >nul 2>&1
"%NETSH%" wlan set connectionmode=auto >nul 2>&1
"%NETSH%" wlan connect name="%WLAN_SSID%" ssid="%WLAN_SSID%" >nul 2>&1
if errorlevel 1 echo      [提示] 未找到该无线配置，请在托盘手动连接一次
set "WAITED=0"
:s4_poll
call :sleep 2
set /a WAITED+=2
"%PS%" -NoProfile -Command "$i=@(Get-NetIPAddress -InterfaceIndex ([int]'%WLAN_IF%') -AddressFamily IPv4 -EA SilentlyContinue | Where-Object { $_.PrefixOrigin -ne 'WellKnown' }); if($i.Count -gt 0){ exit 0 }; exit 1" >nul 2>&1
if not errorlevel 1 goto :s4_up
if %WAITED% LSS 15 goto :s4_poll
echo      [警告] 15 秒内未拿到 DHCP 地址，继续后面的步骤
goto :s4_done
:s4_up
echo      重连成功，已获取 DHCP 地址
:s4_done

rem ---- 11. [5/6] 无线省电与漫游参数 ----
if "%CHECK_ONLY%"=="1" (echo [5/6] 只读模式：跳过网卡调优 & goto :s5_done)
echo [5/6] 关闭无线省电、节能拉到最高性能、收紧漫游参数
"%NETSH%" interface set interface name="WLAN" admin=enabled >nul 2>&1
rem 关键：Disable-NetAdapterPowerManagement 在这台机器上改不动真正的省电开关，
rem 必须写 root\wmi 的 MSPower_DeviceEnable（等价于设备管理器里取消勾选
rem 「允许计算机关闭此设备以节约电源」）。实测只有这一步让它变成 False。
set "PS_TUNE=$ErrorActionPreference='SilentlyContinue'"
set "PS_TUNE=%PS_TUNE%; Disable-NetAdapterPowerManagement -Name 'WLAN' -NoRestart -Confirm:$false"
set "PS_TUNE=%PS_TUNE%; $pn=(Get-NetAdapter -Name 'WLAN').PnPDeviceID"
set "PS_TUNE=%PS_TUNE%; @(Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable | Where-Object { $_.InstanceName.StartsWith($pn) }) | ForEach-Object { Set-CimInstance -InputObject $_ -Property @{ Enable = $false } }"
set "PS_TUNE=%PS_TUNE%; Set-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword '*PacketCoalescing' -RegistryValue '0' -NoRestart"
set "PS_TUNE=%PS_TUNE%; Set-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword 'RoamAggressiveness' -RegistryValue '1' -NoRestart"
"%PS%" -NoProfile -Command "%PS_TUNE%" >nul 2>&1
set "WIFI_SUB=19cbb8fa-5279-450e-9fac-8a3d5fedd0c1"
set "PSAVE=12bbebe6-58d6-4636-95bb-3217ef867c1a"
"%PWC%" /setacvalueindex scheme_current %WIFI_SUB% %PSAVE% 0 >nul 2>&1
"%PWC%" /setdcvalueindex scheme_current %WIFI_SUB% %PSAVE% 0 >nul 2>&1
"%PWC%" /setactive scheme_current >nul 2>&1
"%NETSH%" interface ipv4 set interface %ETH_IF% weakhostreceive=enabled weakhostsend=enabled >nul 2>&1
if not "%VIRT_IF%"=="0" "%NETSH%" interface ipv4 set interface %VIRT_IF% weakhostreceive=enabled weakhostsend=enabled >nul 2>&1
call :probe
set "PWSAVE="
set "PSAVE="
for /f "usebackq tokens=1,* delims==" %%k in ("%PROBE%") do (
    if "%%k"=="PWSAVE" set "PWSAVE=%%l"
    if "%%k"=="PSAVE"  set "PSAVE=%%l"
)
echo      复核：设备可关闭省电=!PWSAVE!（期望 False）  无线节能 交流/直流=!PSAVE!（期望 0/0）
call :log "TUNING verified: MSPower_DeviceEnable=!PWSAVE! PSAVE_AC/DC=!PSAVE!"
:s5_done

rem ---- 12. [6/6] 连通验证 ----
call :verify
if "%CHECK_ONLY%"=="1" goto :ver_done
if "%OUT_OK%"=="OK" goto :ver_done
rem 外网不通才复位无线；15 分钟限速，避免反复拔网卡
set "BOUNCE_OK=1"
if exist "%BOUNCE%" (
    "%PS%" -NoProfile -Command "$t=[long](Get-Content -LiteralPath '%BOUNCE%' -EA SilentlyContinue); if((Get-Date).Ticks - $t -lt 9000000000){ exit 1 }; exit 0" >nul 2>&1
    if errorlevel 1 set "BOUNCE_OK=0"
)
if "%BOUNCE_OK%"=="0" (
    echo [看门狗] 外网仍不通，15 分钟内已复位过无线，本次只记录不重复复位
    call :log "OUTBOUND FAIL but bounce-limited, skip adapter reset"
    goto :ver_done
)
"%PS%" -NoProfile -Command "Set-Content -LiteralPath '%BOUNCE%' -Value (Get-Date).Ticks -Encoding Ascii" >nul 2>&1
echo [看门狗] 外网不通，复位无线网卡（期间断网约 10 秒）...
"%PS%" -NoProfile -Command "Disable-NetAdapter -Name 'WLAN' -Confirm:$false -PassOnErr -EA SilentlyContinue" >nul 2>&1
call :sleep 3
"%PS%" -NoProfile -Command "Enable-NetAdapter -Name 'WLAN' -Confirm:$false -PassOnErr -EA SilentlyContinue" >nul 2>&1
call :sleep 10
"%NETSH%" wlan connect name="%WLAN_SSID%" ssid="%WLAN_SSID%" >nul 2>&1
call :sleep 5
call :verify
call :log "ADAPTER bounce done: OUT=%OUT_OK% DOUBAO=%DB_OK%"
:ver_done

if "%LOOPMODE%"=="0" goto :summary
call :heartbeat
call :sleep %INTERVAL%
goto :run_once

rem ==================================================================
:summary
echo.
echo ============================================================
echo   路由摘要（总分小者优先出网）：
call :probe
for /f "usebackq tokens=1,* delims==" %%k in ("%PROBE%") do (
    if "%%k"=="ROUTES" echo      %%l
)
echo   连通结果：内网 %IN_OK%   外网 %OUT_OK%   豆包 %DB_OK%   代理 %PX_OK%
echo.
if "%CHECK_ONLY%"=="1" (
    echo   只读体检结束：本次未修改任何系统设置。
) else (
    echo   本次已做：跃点钉死 / 清除死胡同默认路由 / 内网精确路由 / 关无线省电
    echo   建议执行一次：恢复内外网双通.bat /loop   （掉线自动恢复，不抢连）
    echo   建议执行一次：恢复内外网双通.bat /task   （重启后免登录自愈）
)
echo   日志：%LOGF%
echo ============================================================
call :log "RUN done IN=%IN_OK% OUT=%OUT_OK% DOUBAO=%DB_OK% PROXY=%PX_OK%"
if "%SILENT%"=="1" exit /b 0
pause
endlocal
exit /b 0

rem ==================================================================
rem  探测：网络现状交给 PowerShell 写成 ASCII 键值文件，bat 只读文件。
rem  值里不出现 ^| & ^< ^> 等 cmd 特殊字符（分隔用分号），保证 echo 安全。
rem ==================================================================
:probe
set "PS_PROBE=$ErrorActionPreference='SilentlyContinue'"
set "PS_PROBE=%PS_PROBE%; $e=@(Get-NetIPAddress -IPAddress '%INTRANET_IP%' | Select-Object -ExpandProperty InterfaceIndex)"
set "PS_PROBE=%PS_PROBE%; $w=@(Get-NetAdapter -Name 'WLAN' | Select-Object -ExpandProperty ifIndex)"
set "PS_PROBE=%PS_PROBE%; $eth=0; if($e.Count){$eth=[int]$e[0]}"
set "PS_PROBE=%PS_PROBE%; $wlan=0; if($w.Count){$wlan=[int]$w[0]}"
set "PS_PROBE=%PS_PROBE%; $g=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Where-Object { $_.NextHop -eq '0.0.0.0' -and $_.InterfaceIndex -ne $eth -and $_.InterfaceIndex -ne $wlan } | Select-Object -ExpandProperty InterfaceIndex)"
set "PS_PROBE=%PS_PROBE%; $gi=@(Get-NetIPAddress -IPAddress '%GW%' | Where-Object { $_.InterfaceIndex -ne $eth -and $_.InterfaceIndex -ne $wlan } | Select-Object -ExpandProperty InterfaceIndex)"
set "PS_PROBE=%PS_PROBE%; $virt=0; if($g.Count){$virt=[int]$g[0]} elseif($gi.Count){$virt=[int]$gi[0]}"
set "PS_PROBE=%PS_PROBE%; $gw=''"
set "PS_PROBE=%PS_PROBE%; $r1=@(Get-NetRoute -DestinationPrefix '10.0.0.0/8' -EA SilentlyContinue | Where-Object { $_.InterfaceIndex -eq $eth } | Select-Object -First 1 -ExpandProperty NextHop)"
set "PS_PROBE=%PS_PROBE%; if($r1.Count){$gw=$r1[0]}"
set "PS_PROBE=%PS_PROBE%; if(-not $gw){ $r2=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -InterfaceIndex $eth -EA SilentlyContinue | Where-Object { $_.NextHop -ne '0.0.0.0' } | Select-Object -First 1 -ExpandProperty NextHop); if($r2.Count){$gw=$r2[0]} }"
set "PS_PROBE=%PS_PROBE%; if(-not $gw){$gw='%GW%'}"
set "PS_PROBE=%PS_PROBE%; $o=@(); $o+=('ETH='+$eth); $o+=('WLAN='+$wlan); $o+=('VIRT='+$virt); $o+=('ETHGW='+$gw)"
set "PS_PROBE=%PS_PROBE%; $mtf=@{e=0;w=0;v=0}"
set "PS_PROBE=%PS_PROBE%; $dm=@{ e=$eth; w=$wlan; v=$virt }"
set "PS_PROBE=%PS_PROBE%; function IM($i){ if($i -gt 0){ $n=Get-NetIPInterface -InterfaceIndex $i -AddressFamily IPv4 -EA SilentlyContinue; if($n){ return [int]$n.InterfaceMetric } }; return 0 }"
set "PS_PROBE=%PS_PROBE%; $d=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -EA SilentlyContinue | Sort-Object { [int]$_.RouteMetric + (IM $_.InterfaceIndex) })"
set "PS_PROBE=%PS_PROBE%; if($d.Count){ $o+=('DEFIF='+$d[0].InterfaceIndex); $o+=('DEFNH='+$d[0].NextHop) } else { $o+=('DEFIF=none'); $o+=('DEFNH=none') }"
set "PS_PROBE=%PS_PROBE%; $gh=@($d | Where-Object { $_.InterfaceIndex -ne $wlan -and $_.InterfaceIndex -ne $eth } | ForEach-Object { ('IF'+$_.InterfaceIndex+' via '+$_.NextHop) })"
set "PS_PROBE=%PS_PROBE%; if($gh.Count){ $o+=('GHOST='+($gh -join ' ; ')) } else { $o+=('GHOST=') }"
set "PS_PROBE=%PS_PROBE%; if($wlan){ $ad=Get-NetAdapter -InterfaceIndex $wlan; $o+=('WSTATE='+$ad.Status); $ip=@(Get-NetIPAddress -InterfaceIndex $wlan -AddressFamily IPv4 -EA SilentlyContinue | ForEach-Object { $_.IPAddress }); $o+=('WIP='+($ip -join ',')) } else { $o+=('WSTATE=NOADAPTER'); $o+=('WIP=') }"
set "PS_PROBE=%PS_PROBE%; if($wlan){ $pr=@(Get-NetConnectionProfile -InterfaceIndex $wlan -EA SilentlyContinue); if($pr.Count){ $o+=('SSID='+$pr[0].Name) } else { $o+=('SSID=none') } } else { $o+=('SSID=') }"
set "PS_PROBE=%PS_PROBE%; if($wlan){ $nw=Get-NetIPInterface -InterfaceIndex $wlan -AddressFamily IPv4 -EA SilentlyContinue; if($nw){ $o+=('MW='+[int]$nw.InterfaceMetric+'/'+$nw.AutomaticMetric) } }"
set "PS_PROBE=%PS_PROBE%; if($eth){ $ne=Get-NetIPInterface -InterfaceIndex $eth -AddressFamily IPv4 -EA SilentlyContinue; if($ne){ $o+=('ME='+[int]$ne.InterfaceMetric+'/'+$ne.AutomaticMetric) } }"
set "PS_PROBE=%PS_PROBE%; $rt=@($d | ForEach-Object { ('IF'+$_.InterfaceIndex+' via '+$_.NextHop+' route'+[int]$_.RouteMetric+'+if'+(IM $_.InterfaceIndex)+'='+( [int]$_.RouteMetric + (IM $_.InterfaceIndex) )) })"
set "PS_PROBE=%PS_PROBE%; $o+=('ROUTES='+($rt -join ' ;; '))"
set "PS_PROBE=%PS_PROBE%; if($wlan){ $pn=(Get-NetAdapter -InterfaceIndex $wlan).PnPDeviceID; $pe=@(Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable -EA SilentlyContinue | Where-Object { $_.InstanceName.StartsWith($pn) } | ForEach-Object { $_.Enable }); if($pe.Count){ $o+=('PWSAVE=' + $pe[0]) } else { $o+=('PWSAVE=unknown') } }"
set "PS_PROBE=%PS_PROBE%; $q=@(& "$env:SystemRoot\System32\powercfg.exe" /query 381b4222-f694-41f0-9685-ff5bb260df2e 19cbb8fa-5279-450e-9fac-8a3d5fedd0c1 12bbebe6-58d6-4636-95bb-3217ef867c1a 2>$null)"
set "PS_PROBE=%PS_PROBE%; $hx=@($q | ForEach-Object { if($_ -match '0x([0-9a-fA-F]{8})'){ $matches[1] } })"
set "PS_PROBE=%PS_PROBE%; if($hx.Count -ge 2){ $o+=('PSAVE=' + [Convert]::ToInt32($hx[0],16) + '/' + [Convert]::ToInt32($hx[1],16)) } else { $o+=('PSAVE=?') }"
set "PS_PROBE=%PS_PROBE%; Set-Content -LiteralPath '%PROBE%' -Value $o -Encoding Ascii"
"%PS%" -NoProfile -Command "%PS_PROBE%" >nul 2>&1
exit /b 0

rem ==================================================================
rem  验证：内网 / 外网 / 豆包 / 代理，结果写 ASCII 文件再读
rem ==================================================================
:verify
echo [6/6] 连通验证：
set "PS_VF=$ErrorActionPreference='SilentlyContinue'; $o=@()"
set "PS_VF=%PS_VF%; $okIn=0; $t=@(Test-Connection -ComputerName '%INT_TEST%' -Count 1 -Quiet); if($t.Count -and $t[0]){ $okIn=1 }"
set "PS_VF=%PS_VF%; $px=0; $c=New-Object Net.Sockets.TcpClient; try{ $a=$c.BeginConnect('%PROXY_IP%',%PROXY_PORT%,$null,$null); if($a.AsyncWaitHandle.WaitOne(3000)){ $c.EndConnect($a); $px=1 }; $c.Close() } catch { $px=0 }"
set "PS_VF=%PS_VF%; if($okIn -eq 1 -and $px -eq 1){ $o+='IN=OK' } elseif($okIn -eq 1){ $o+='IN=PART' } else { $o+='IN=FAIL' }"
set "PS_VF=%PS_VF%; $out=0; $c2=New-Object Net.Sockets.TcpClient; try{ $a2=$c2.BeginConnect('%EXT_IP%',443,$null,$null); if($a2.AsyncWaitHandle.WaitOne(3000)){ $c2.EndConnect($a2); $out=1 }; $c2.Close() } catch { $out=0 }"
set "PS_VF=%PS_VF%; if($out -eq 1){ $o+='OUT=OK' } else { $o+='OUT=FAIL' }"
set "PS_VF=%PS_VF%; $dc='0'; try{ $r=Invoke-WebRequest -Uri '%DOUBAO%' -TimeoutSec 12 -UseBasicParsing; $dc=[string][int]$r.StatusCode; if([int]$r.StatusCode -lt 500){ $o+='DOUBAO=OK' } else { $o+='DOUBAO=FAIL' } } catch { $o+='DOUBAO=FAIL' }"
set "PS_VF=%PS_VF%; $o+=('DOUBAO_CODE='+$dc)"
set "PS_VF=%PS_VF%; if($px -eq 1){ $o+='PROXY=OK' } else { $o+='PROXY=FAIL' }"
set "PS_VF=%PS_VF%; Set-Content -LiteralPath '%VFY%' -Value $o -Encoding Ascii"
"%PS%" -NoProfile -Command "%PS_VF%" >nul 2>&1
set "IN_OK=FAIL"
set "OUT_OK=FAIL"
set "DB_OK=FAIL"
set "PX_OK=FAIL"
set "DB_CODE=0"
if not exist "%VFY%" goto :vf_read_done
for /f "usebackq tokens=1,* delims==" %%k in ("%VFY%") do (
    if "%%k"=="IN"          set "IN_OK=%%l"
    if "%%k"=="OUT"         set "OUT_OK=%%l"
    if "%%k"=="DOUBAO"      set "DB_OK=%%l"
    if "%%k"=="DOUBAO_CODE" set "DB_CODE=%%l"
    if "%%k"=="PROXY"       set "PX_OK=%%l"
)
:vf_read_done
echo      内网  %IN_OK%   （%INT_TEST% 可达 + 代理 %PROXY_IP%:%PROXY_PORT%）
echo      外网  %OUT_OK%   （%EXT_IP%:443 TCP 可达）
echo      豆包  %DB_OK%   （%DOUBAO% HTTP %DB_CODE%）
echo      代理  %PX_OK%   （%PROXY%）
exit /b 0

rem ==================================================================
:heartbeat
"%PS%" -NoProfile -Command "if(-not (Test-Path -LiteralPath '%LOCKD%')){ New-Item -ItemType Directory -Path '%LOCKD%' -EA SilentlyContinue | Out-Null }; Set-Content -LiteralPath '%HB%' -Value (Get-Date).Ticks -Encoding Ascii" >nul 2>&1
exit /b 0

:sleep
set "MS=%~1"
set "MS=!MS: =!"
if "%MS%"=="" set "MS=1"
"%PS%" -NoProfile -Command "Start-Sleep -Milliseconds ([Math]::Min(600000,[int]!MS!*1000))" >nul 2>&1
exit /b 0

:log
if not exist "%LOGD%" md "%LOGD%" >nul 2>&1
"%PS%" -NoProfile -Command "Add-Content -LiteralPath '%LOGF%' -Value ('[' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '] %~1')" >nul 2>&1
exit /b 0

rem ==================================================================
:do_task
rem 先把无线配置授权给所有用户：开机看门狗以 SYSTEM 身份运行时才连得上，
rem 否则会报"找不到配置文件"，重启后的自愈能力会打折。
set "PROFDIR=%LOGD%\wlanprofile"
if not exist "%PROFDIR%" md "%PROFDIR%" >nul 2>&1
if exist "%PROFDIR%\*.xml" del /q "%PROFDIR%\*.xml" >nul 2>&1
"%NETSH%" wlan export profile name="%WLAN_SSID%" folder="%PROFDIR%" >nul 2>&1
if exist "%PROFDIR%\*.xml" (
    for /f "usebackq delims=" %%f in ("%PROFDIR%\*.xml") do "%NETSH%" wlan add profile filename="%PROFDIR%\%%f" user=allusers >nul 2>&1
    echo      无线配置已对所有用户授权，SYSTEM 看门狗可重连
) else (
    echo      未导出到无线配置：看门狗只修路由与跃点，不主动重连
)

rem 用 Register-ScheduledTask 注册隐藏任务：开机(SYSTEM)+登录双触发、无弹窗、失败重启。
set "PS_TASK=$ErrorActionPreference='SilentlyContinue'"
set "PS_TASK=%PS_TASK%; $ac=New-ScheduledTaskAction -Execute '%~f0' -Argument '/silent /loop /interval=%INTERVAL%'"
set "PS_TASK=%PS_TASK%; $t1=New-ScheduledTaskTrigger -AtStartup; $t2=New-ScheduledTaskTrigger -AtLogOn"
set "PS_TASK=%PS_TASK%; $se=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Hidden -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) -ExecutionTimeLimit ([TimeSpan]::Zero)"
set "PS_TASK=%PS_TASK%; $pr=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest"
set "PS_TASK=%PS_TASK%; Unregister-ScheduledTask -TaskName '%TASKNAME%' -Confirm:$false | Out-Null"
set "PS_TASK=%PS_TASK%; try { Register-ScheduledTask -TaskName '%TASKNAME%' -Action $ac -Trigger $t1,$t2 -Settings $se -Principal $pr -Description 'dual-net watchdog' | Out-Null; exit 0 } catch { exit 1 }"
"%PS%" -NoProfile -Command "%PS_TASK%" >nul 2>&1
set "RC1=%errorlevel%"
if not "%RC1%"=="0" (
    "%SCHT%" /create /tn "%TASKNAME%" /tr "\"%~f0\" /silent /loop" /sc onstart /ru SYSTEM /rl HIGHEST /f >nul 2>&1
    set "RC1=%errorlevel%"
)
if not "%RC1%"=="0" (echo [注意] 计划任务注册失败 rc=%RC1%，请在开机后以管理员再跑一次 /task ^) else (
    echo [完成] 已注册隐藏自愈任务：%TASKNAME%
    echo        开机 SYSTEM 与登录双触发，无弹窗；间隔 %INTERVAL% 秒自检一次
    echo        查看：schtasks /query /tn %TASKNAME%   删除：本脚本 /untask
)
call :log "TASK register rc=%RC1%"
goto :cleanup_exit

:do_untask
"%SCHT%" /delete /tn "%TASKNAME%" /f >nul 2>&1
"%SCHT%" /delete /tn "%TASKNAME%Boot" /f >nul 2>&1
"%PS%" -NoProfile -Command "Unregister-ScheduledTask -TaskName '%TASKNAME%' -Confirm:$false -EA SilentlyContinue" >nul 2>&1
if exist "%LOCKD%" rd /s /q "%LOCKD%" >nul 2>&1
echo [完成] 已删除计划任务 %TASKNAME% 与 %TASKNAME%Boot，并清除看门狗锁。
call :log "TASK delete"
goto :cleanup_exit

:do_radio
call :probe
echo [应急] 复位无线网卡并恢复出厂电源/驱动默认（期间断网约 15 秒）
"%NETSH%" interface set interface name="WLAN" admin=disabled >nul 2>&1
call :sleep 3
"%NETSH%" interface set interface name="WLAN" admin=enabled >nul 2>&1
call :sleep 5
set "PS_RADIO=$ErrorActionPreference='SilentlyContinue'"
set "PS_RADIO=%PS_RADIO%; Enable-NetAdapterPowerManagement -Name 'WLAN' -Confirm:$false"
set "PS_RADIO=%PS_RADIO%; $pn=(Get-NetAdapter -Name 'WLAN').PnPDeviceID"
set "PS_RADIO=%PS_RADIO%; @(Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable | Where-Object { $_.InstanceName.StartsWith($pn) }) | ForEach-Object { Set-CimInstance -InputObject $_ -Property @{ Enable = $true } }"
set "PS_RADIO=%PS_RADIO%; Reset-NetAdapterAdvancedProperty -Name 'WLAN'"
"%PS%" -NoProfile -Command "%PS_RADIO%" >nul 2>&1
echo [完成] 无线网卡已复位，省电与驱动高级属性回到默认值。
echo        若仍频繁掉线，请更新 Intel AC 3165 驱动（当前 19.51.10.4）；
echo        确认稳定后再运行本脚本重新应用防掉线设置。
call :log "RADIO restore done"
goto :cleanup_exit

:do_restore
rem 撤销/应急分支在探测之前就被跳转过来，这里必须自己补一次接口定位，
rem 否则 %WLAN_IF%/%ETH_IF% 为空，Set-NetIPInterface 会整段落空。
call :probe
for /f "usebackq tokens=1,* delims==" %%k in ("%PROBE%") do (
    if "%%k"=="ETH"  set "ETH_IF=%%l"
    if "%%k"=="WLAN" set "WLAN_IF=%%l"
    if "%%k"=="VIRT" set "VIRT_IF=%%l"
)
echo [撤销] 恢复自动跃点与无线节能默认值
set "PS_REST=$ErrorActionPreference='SilentlyContinue'"
set "PS_REST=%PS_REST%; Set-NetIPInterface -InterfaceIndex ([int]'%WLAN_IF%') -AddressFamily IPv4 -AutomaticMetric Enabled"
set "PS_REST=%PS_REST%; Set-NetIPInterface -InterfaceIndex ([int]'%ETH_IF%') -AddressFamily IPv4 -AutomaticMetric Enabled"
set "PS_REST=%PS_REST%; if([int]'%VIRT_IF%' -gt 0){ Set-NetIPInterface -InterfaceIndex ([int]'%VIRT_IF%') -AddressFamily IPv4 -AutomaticMetric Enabled }"
set "PS_REST=%PS_REST%; Enable-NetAdapterPowerManagement -Name 'WLAN' -Confirm:$false"
set "PS_REST=%PS_REST%; $pn=(Get-NetAdapter -Name 'WLAN').PnPDeviceID"
set "PS_REST=%PS_REST%; @(Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable | Where-Object { $_.InstanceName.StartsWith($pn) }) | ForEach-Object { Set-CimInstance -InputObject $_ -Property @{ Enable = $true } }"
"%PS%" -NoProfile -Command "%PS_REST%" >nul 2>&1
set "WIFI_SUB=19cbb8fa-5279-450e-9fac-8a3d5fedd0c1"
set "PSAVE=12bbebe6-58d6-4636-95bb-3217ef867c1a"
"%PWC%" /setdcvalueindex scheme_current %WIFI_SUB% %PSAVE% 2 >nul 2>&1
"%PWC%" /setactive scheme_current >nul 2>&1
echo [完成] 已恢复自动跃点与无线节能默认。
echo        注意：许可虚拟网卡那条 0.0.0.0/0 死胡同默认路由不恢复
echo        （恢复它等于把外网掉线毛病重新装回来）。确实要恢复，
echo        在管理员 cmd 执行：route -p add 0.0.0.0 mask 0.0.0.0 %GW%
call :log "RESTORE defaults done"
goto :cleanup_exit

:cleanup_exit
if exist "%LOCKD%" rd /s /q "%LOCKD%" >nul 2>&1
if "%SILENT%"=="1" exit /b 0
pause
endlocal
exit /b 0
