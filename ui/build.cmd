@echo off
REM Build the UI using the local vite binary directly, bypassing the (broken) global npm CLI.
REM Equivalent to: npm run build
cd /d "%~dp0"
node node_modules\vite\bin\vite.js build %*
