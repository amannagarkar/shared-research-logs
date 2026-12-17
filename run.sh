#!/bin/bash
# Research Log: start the dashboard. Add --setup-autostart to start it at every login.
cd "$(dirname "$0")"
exec python3 start.py "$@"
