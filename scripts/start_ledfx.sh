#!/usr/bin/env bash
# Start both the Govee H6870 DDP bridge and LedFx (Ctrl+C stops both cleanly).
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$DIR/.." && pwd)"
IP="${1:-}"

if [[ -n "$IP" ]]; then
  python3 "$REPO_ROOT/apps/cli/ddp_bridge.py" --ip "$IP" &
else
  python3 "$REPO_ROOT/apps/cli/ddp_bridge.py" &
fi
BRIDGE_PID=$!

cleanup() {
  echo ""
  echo "Stopping LedFx and the Wavefront DDP bridge..."
  kill "$BRIDGE_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

sleep 1
echo "Starting LedFx at http://localhost:8888 ..."
"$REPO_ROOT/.venv-ledfx/bin/ledfx" --no-tray --open-ui --config "$REPO_ROOT/.ledfx-config"
