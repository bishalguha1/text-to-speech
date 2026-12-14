@echo off
title Text to Speech
cd /d "%~dp0"
echo [%date% %time%] start.bat launched >> run.log

where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")

if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up Python environment...
  %PY% -m venv .venv >> run.log 2>&1
  if errorlevel 1 (
    echo.
    echo Python was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
    pause
    exit /b 1
  )
)

echo Checking packages...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt >> run.log 2>&1
echo Starting the app...
".venv\Scripts\python.exe" app.py
echo.
echo [%date% %time%] app stopped, exit code %errorlevel% >> run.log
echo The app stopped (exit code %errorlevel%). Details are in run.log
pause
