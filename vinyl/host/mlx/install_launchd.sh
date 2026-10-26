#!/bin/bash
# Install (or reinstall) the launchd agent that keeps mlx_vlm.server running.
#   host/mlx/install_launchd.sh [model]
# Uninstall: launchctl bootout gui/$(id -u)/com.vinyl.mlx-vlm
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
MODEL="${1:-${VINYL_VLM_MODEL:-mlx-community/Qwen2.5-VL-7B-Instruct-4bit}}"
LABEL=com.vinyl.mlx-vlm
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" -e "s|__MODEL__|$MODEL|g" \
    "$HERE/$LABEL.plist" > "$DEST"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "installed $DEST serving $MODEL"
echo "logs: tail -f ~/Library/Logs/vinyl-mlx-vlm.log"
echo "check: curl -s http://127.0.0.1:8080/health"
