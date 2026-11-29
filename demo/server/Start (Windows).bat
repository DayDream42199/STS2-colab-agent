@echo off
setlocal EnableExtensions
title STS2 co-op demo server (keep this window open)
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
  "%VENV%\Scripts\python.exe" "%~dp0server.py" %*
  pause
  exit /b
)
set "HUMANS="
set /p "HUMANS=How many people will play (1-3)? [2] "
if "%HUMANS%"=="" set "HUMANS=2"
set "BOTS=0"
if "%HUMANS%"=="1" set /p "BOTS=Add scripted teammates to fill seats (0-2)? [0] "
if "%HUMANS%"=="2" set /p "BOTS=Add a scripted teammate to fill the last seat (0-1)? [0] "
if "%BOTS%"=="" set "BOTS=0"
"%VENV%\Scripts\python.exe" "%~dp0server.py" --humans %HUMANS% --bots %BOTS%
pause
exit /b

:failed
echo.
echo Setup didn't finish. Check the internet connection and double-click this file again.
if exist "%VENV%" rmdir /s /q "%VENV%"
pause
exit /b 1
