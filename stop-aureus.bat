@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0.vscode\stop-aureus.ps1"
if errorlevel 1 (
    echo.
    pause
)
