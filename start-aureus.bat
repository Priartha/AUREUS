@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0.vscode\start-aureus.ps1"
if errorlevel 1 (
    echo.
    pause
)
