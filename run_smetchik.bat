@echo off
setlocal
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0scripts\gui_launcher.ps1" %*
set "RC=%errorlevel%"
if "%NO_PAUSE%"=="" pause
exit /b %RC%
