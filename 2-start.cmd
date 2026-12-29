@echo off
cd /d "%~dp0"
if exist "runtime\pythonw.exe" (
    start "" "runtime\pythonw.exe" -E -s -B -X utf8 installer\first_run.py
    exit /b
)
python -B -X utf8 rhodes.py desktop
if errorlevel 1 pause
