@echo off
cd /d "%~dp0"
start "" pythonw desktop_app.py %*
if errorlevel 1 (
    python desktop_app.py %*
    pause
)
