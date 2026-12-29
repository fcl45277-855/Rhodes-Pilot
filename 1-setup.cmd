@echo off
cd /d "%~dp0"
python -B -X utf8 rhodes.py verify && python -B -X utf8 rhodes.py setup --launch --install-core %* && python -B -X utf8 rhodes.py doctor
if errorlevel 1 (echo See README.md for prerequisites and recovery. & pause & exit /b 1)
echo Ready. Run 2-start.cmd or open this folder in your agent.
pause
