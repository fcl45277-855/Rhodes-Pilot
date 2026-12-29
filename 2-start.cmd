@echo off
cd /d "%~dp0"
python -B -X utf8 rhodes.py desktop
if errorlevel 1 pause
