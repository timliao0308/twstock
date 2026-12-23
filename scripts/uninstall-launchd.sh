#!/bin/bash
set -euo pipefail
LAUNCHAGENTS="$HOME/Library/LaunchAgents"
for agent in \
    com.timliao.stock-etl-morning \
    com.timliao.stock-etl-announcements \
    com.timliao.stock-etl-daily \
    com.timliao.stock-etl-monthly \
    com.timliao.stock-etl-quarterly \
    com.timliao.stock-etl-catchup \
    com.timliao.stock-uvicorn; do
    target="$LAUNCHAGENTS/$agent.plist"
    if [ -f "$target" ]; then
        launchctl unload "$target" 2>/dev/null || true
        rm -f "$target"
        echo "  ✓ removed $agent"
    fi
done
