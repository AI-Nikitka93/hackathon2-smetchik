@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv. Run run_smetchik.bat once to install dependencies.
  if "%NO_PAUSE%"=="" pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 "scripts\studio_app.py" %*
set "RC=%errorlevel%"
if not "%RC%"=="0" if "%NO_PAUSE%"=="" pause
exit /b %RC%
