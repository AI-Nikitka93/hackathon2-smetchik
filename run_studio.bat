@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -X utf8 "scripts\studio_app.py" %*
) else (
  echo Missing .venv. Run run_smetchik.bat once to install dependencies.
  exit /b 1
)
set "RC=%errorlevel%"
if not "%RC%"=="0" if "%NO_PAUSE%"=="" pause
exit /b %RC%
