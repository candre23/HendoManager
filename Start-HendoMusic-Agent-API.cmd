@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run Install-HendoMusic-Windows.cmd first.
    pause
    exit /b 1
)
rem Localhost-only by default. Edit --host only after restricting the firewall.
".venv\Scripts\python.exe" -m manager serve-agent-api --project-root "%CD%" --host 127.0.0.1 --port 8766
pause
