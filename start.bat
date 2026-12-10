@echo off
chcp 65001 >nul
setlocal

rem ============================================================
rem AI Test Agent - backend launcher (pinned to E:\AI\python312)
rem Session-only PATH change; system/user environment untouched
rem ============================================================
set "PY_HOME=E:\AI\python312"

if not exist "%PY_HOME%\python.exe" (
    echo [ERROR] python.exe not found at %PY_HOME%
    pause
    exit /b 1
)

set "PATH=%PY_HOME%;%PY_HOME%\Scripts;%PATH%"
cd /d "%~dp0"

echo [INFO] Python interpreter:
python --version
echo [INFO] Starting backend on http://localhost:4000 ^(Ctrl+C to stop^)
python main.py

endlocal
pause
