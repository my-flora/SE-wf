@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHON_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD (
  python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if not errorlevel 1 set "PYTHON_CMD=python"
)
if not defined PYTHON_CMD (
  echo.
  echo [启动失败] 未找到 Python 3.10 或更高版本。
  echo 请先安装 Python 3.10+，安装时勾选 Add Python to PATH，然后重新双击本文件。
  echo.
  pause
  exit /b 1
)

echo 正在启动本地成品，请保持此窗口打开。
%PYTHON_CMD% launcher.py
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo 启动失败，退出码 %CODE%。
  pause
)
exit /b %CODE%
