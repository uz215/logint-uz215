@echo off
rem 【R92】启动智能测井解释系统：直接进唯一界面，不显示控制台信息
chcp 65001 >nul 2>&1
setlocal
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
set "SRC=F:\360\src"
set "PYW=%SRC%\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=C:\Python314\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw.exe"
cd /d "%SRC%"
start "" "%PYW%" "%SRC%\logInt.py" %*
exit /b 0
