@echo off
rem Research Log: start the dashboard now (no autostart). Add --port 5060 to change the port.
cd /d "%~dp0"
where py >nul 2>nul && (py -3 start.py %*) || (python start.py %*)
if errorlevel 1 pause
