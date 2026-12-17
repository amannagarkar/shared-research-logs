#!/bin/bash
# Research Log HUB: run on the always-on machine. It only relays the Shared tile; it holds no notes or entries.
# Usage: PHD_HUB_TOKEN=your-long-shared-key ./run-hub.sh
cd "$(dirname "$0")"
[ -z "$PHD_HUB_TOKEN" ] && { echo "Set PHD_HUB_TOKEN first (same key as in Settings > Sharing on both dashboards)."; exit 1; }
PHD_HOST=0.0.0.0 PHD_DB="$PWD/hub.db" python3 app.py
