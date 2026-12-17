@echo off
rem Research Log HUB: run this on the always-on machine (the Dell). It only relays the Shared tile.
rem Set the same key on both dashboards under Settings - Sharing.
cd /d "%~dp0"
if "%PHD_HUB_TOKEN%"=="" (echo Set PHD_HUB_TOKEN first, e.g.  set PHD_HUB_TOKEN=your-long-shared-key & pause & exit /b 1)
set PHD_HOST=0.0.0.0
set PHD_DB=%~dp0hub.db
py -3 -m pip install -q flask mistune
py -3 app.py
