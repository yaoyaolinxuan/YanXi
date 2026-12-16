@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
title YanXi - Workbench
echo Keep this window open while using the workbench. Press Ctrl+C to stop.
set "PYTHON_CMD=python"
if exist ".venv\Scripts\python.exe" set "PYTHON_CMD=.venv\Scripts\python.exe"
"%PYTHON_CMD%" -X utf8 -m backend.workbench --open %*
if errorlevel 1 (
    echo Startup failed. Check the message above.
    echo Use Python 3.12 and install the dependencies with: python -m pip install -r requirements.txt
    pause
)
