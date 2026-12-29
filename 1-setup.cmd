@echo off
cd /d "%~dp0"
if exist "runtime\pythonw.exe" (
    start "" "runtime\pythonw.exe" -E -s -B -X utf8 installer\first_run.py --repair
    exit /b
)
python -B -X utf8 rhodes.py verify && python -B -X utf8 rhodes.py setup --launch --install-core %* && python -B -X utf8 rhodes.py doctor
if errorlevel 1 (echo See README.md for prerequisites and recovery. & pause & exit /b 1)
echo Ready. Run 2-start.cmd or open this folder in your agent.
pause
