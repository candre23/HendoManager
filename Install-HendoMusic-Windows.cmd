@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-HendoMusic-Windows.ps1"
if errorlevel 1 (
    echo.
    echo Installation failed. See messages above.
) else (
    echo.
    echo Setup finished.
)
pause
