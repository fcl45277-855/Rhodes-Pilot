@echo off
cd /d "%~dp0"
python -B -X utf8 rhodes.py library
if errorlevel 1 pause
