@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run Install-HendoMusic-Windows.cmd first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m manager serve-phase2 --project-root "%CD%" --port 8765
pause
