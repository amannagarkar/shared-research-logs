@echo off
rem Research Log, first-time setup on Windows: double-click this once.
rem It installs what is needed, starts the dashboard, and makes it start with Windows.
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% --version >nul 2>nul || (echo Python 3 is not installed. Get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH". & pause & exit /b 1)
%PY% start.py --setup-autostart %*
if errorlevel 1 pause
