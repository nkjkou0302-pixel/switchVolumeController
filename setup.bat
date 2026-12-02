@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -m venv .venv
) else (
    python -m venv .venv
)
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --upgrade --force-reinstall -r requirements.txt
if errorlevel 1 goto failed
call start.bat
exit /b 0
:failed
echo Setup failed. Please check that Python 3.10 or later is installed.
pause
exit /b 1
