@echo off
chcp 65001 >nul
setlocal

rem ============================================================
rem AI Test Agent - ARQ worker (optional, requires Redis)
rem Pinned to E:\AI\python312; set REDIS_URL in .env first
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
echo [INFO] Starting ARQ worker ^(Ctrl+C to stop^)
python -m arq worker.arq_worker.WorkerSettings

endlocal
pause
