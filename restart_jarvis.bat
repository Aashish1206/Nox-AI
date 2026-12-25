@echo off
cd /d "%~dp0"

powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0scripts\stop_jarvis.ps1" >nul 2>&1
taskkill /FI "WINDOWTITLE eq Jarvis Backend*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Jarvis Overlay*" /T /F >nul 2>&1

timeout /t 1 /nobreak >nul

powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0scripts\start_jarvis.ps1" >nul 2>&1
exit /b 0
