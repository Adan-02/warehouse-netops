@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONDONTWRITEBYTECODE=1"
python -B tools\lab.py simulate --open
if errorlevel 1 (
    echo Start failed. Check Docker Desktop and the message above.
    pause
    exit /b 1
)
exit /b 0
