@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>&1
if %errorlevel%==0 (
  py -3 run.py %*
) else (
  where python >nul 2>&1
  if errorlevel 1 (
    echo [ERROR] 未找到 Python。请先安装 Python 3.10 或更高版本：https://www.python.org/downloads/
    pause
    exit /b 1
  )
  python run.py %*
)
if errorlevel 1 pause
