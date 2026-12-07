@echo off
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"
title WeChat LLM Agent
set "PYTHON=%~dp0.venv\Scripts\python.exe"
set "APP=%~dp0run.py"

if not exist "%PYTHON%" (
  echo Python environment not found.
  echo Expected: %PYTHON%
  echo Run: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)

echo Starting WeChat LLM Agent...
echo Close this window or press Ctrl+C to stop.
echo.
"%PYTHON%" -u "%APP%" run --send
set "EXITCODE=%ERRORLEVEL%"
echo.
echo Program stopped with exit code %EXITCODE%.
pause
exit /b %EXITCODE%
