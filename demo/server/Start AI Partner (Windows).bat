@echo off
setlocal EnableExtensions
title STS2 co-op demo: AI Partner client (keep this window open)
cd /d "%~dp0"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
set "PIP_NO_CACHE_DIR=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "VENV=%~dp0.venv"

if exist "%VENV%\installed.ok" goto run

echo First run: setting up a private Python environment in this folder (about a 20 MB download, one time only).
echo Nothing is installed outside this folder. Delete the folder to remove everything.
echo.
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY (
  echo Python 3.10 or newer was not found.
  echo Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^), then double-click this file again.
  pause
  exit /b 1
)
if exist "%VENV%" rmdir /s /q "%VENV%"
%PY% -m venv "%VENV%" || goto failed
"%VENV%\Scripts\python.exe" -m pip install --quiet -r "%~dp0requirements.txt" || goto failed
echo ok> "%VENV%\installed.ok"
echo Setup done.
echo.

:run
if not "%~1"=="" (
  "%VENV%\Scripts\python.exe" "%~dp0agent_client.py" %*
  pause
  exit /b
)
echo This is the AI Partner on its own. Use it when the server was started with --no-agent-client
echo (on this computer or another one). Otherwise the server starts the AI Partner by itself.
echo.
set "HOST="
set /p "HOST=Server address (the server window shows it) [127.0.0.1]: "
if "%HOST%"=="" set "HOST=127.0.0.1"
set "PORT="
set /p "PORT=Port [8765]: "
if "%PORT%"=="" set "PORT=8765"
set "ROOM="
set /p "ROOM=Room code: "
"%VENV%\Scripts\python.exe" "%~dp0agent_client.py" --host %HOST% --port %PORT% --room %ROOM%
pause
exit /b

:failed
echo.
echo Setup didn't finish. Check the internet connection and double-click this file again.
if exist "%VENV%" rmdir /s /q "%VENV%"
pause
exit /b 1
