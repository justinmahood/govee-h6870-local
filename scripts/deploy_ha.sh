#!/usr/bin/env bash
# Deploy the Wavefront app and integration to a Home Assistant OS host via SSH.
# The old app and integration are left in place for the migration in docs/HOME_ASSISTANT.md.
#
# Usage:
#   ./scripts/deploy_ha.sh                        # defaults to root@homeassistant.local
#   ./scripts/deploy_ha.sh root@<HA_IP>
set -euo pipefail
unset CDPATH

HA_HOST="${1:-root@homeassistant.local}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "[1/4] Staging the Wavefront app and integration..."
STAGE_ADDON="$TMP_DIR/addon"
bash "$REPO_ROOT/scripts/stage_bundle.sh" "$STAGE_ADDON" --addon

COPYFILE_DISABLE=1 tar -C "$STAGE_ADDON" -czf "$TMP_DIR/addon.tar.gz" .

COPYFILE_DISABLE=1 tar -C "$REPO_ROOT/custom_components/wavefront" \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' \
  -czf "$TMP_DIR/component.tar.gz" .

echo "[2/4] Uploading packages to $HA_HOST..."
scp -q "$TMP_DIR/addon.tar.gz" "$TMP_DIR/component.tar.gz" "$HA_HOST:/tmp/"

echo "[3/4] Installing on $HA_HOST and reloading HA App Store..."
ssh "$HA_HOST" "
  set -e
  mkdir -p /local_apps/wavefront /homeassistant/custom_components/wavefront
  rm -rf /local_apps/wavefront/* /homeassistant/custom_components/wavefront/*
  tar -xzf /tmp/addon.tar.gz -C /local_apps/wavefront
  tar -xzf /tmp/component.tar.gz -C /homeassistant/custom_components/wavefront
  rm -f /tmp/addon.tar.gz /tmp/component.tar.gz
  ha store reload
"

echo "[4/4] Checking local_wavefront..."
ssh "$HA_HOST" '
  if ha apps info local_wavefront >/dev/null 2>&1; then
    ha apps update local_wavefront || ha apps rebuild local_wavefront
  else
    echo "Wavefront sources staged. Install the local Wavefront app from the store."
    echo "For an existing setup, follow docs/HOME_ASSISTANT.md before the first start."
  fi
'
echo "Restart Home Assistant Core to load the Wavefront integration."
