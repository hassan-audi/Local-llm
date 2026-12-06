@echo off
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Stack.ps1" -Action Restart %*
exit /b %errorlevel%
