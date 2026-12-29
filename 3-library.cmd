@echo off
cd /d "%~dp0"
setlocal
if exist "runtime\python.exe" (
    "runtime\python.exe" -E -s -B -X utf8 rhodes.py library
    if errorlevel 1 pause
    exit /b
)
python -B -X utf8 rhodes.py library
if errorlevel 1 pause
