@echo off
chcp 65001 >nul
setlocal

rem ============================================================
rem AI Test Agent - backend dev mode with auto-reload
rem Pinned to E:\AI\python312; session-only PATH change
rem Frontend hot reload needs another terminal: cd ui ^& npm run dev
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
echo [INFO] Starting backend in reload dev mode on http://localhost:4000
python run.py

endlocal
pause
