#!/usr/bin/env bash
# Deploy the Govee H6870 Add-on (staging the core library + thin wrapper)
# and Custom Integration directly to a Home Assistant OS host via SSH.
#
# Usage:
#   ./scripts/deploy_ha.sh                        # defaults to root@homeassistant.local
#   ./scripts/deploy_ha.sh root@<HA_IP>
set -euo pipefail

HA_HOST="${1:-root@homeassistant.local}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "[1/4] Staging add-on + core library (govee_h6870)..."
STAGE_ADDON="$TMP_DIR/addon"
mkdir -p "$STAGE_ADDON"
cp "$REPO_ROOT/addon_h6870_engine/config.yaml" \
   "$REPO_ROOT/addon_h6870_engine/build.yaml" \
   "$REPO_ROOT/addon_h6870_engine/Dockerfile" \
   "$REPO_ROOT/pyproject.toml" \
   "$REPO_ROOT/README.md" "$REPO_ROOT/LICENSE" \
   "$STAGE_ADDON/"
cp -R "$REPO_ROOT/govee_h6870" "$STAGE_ADDON/govee_h6870"

COPYFILE_DISABLE=1 tar -C "$STAGE_ADDON" \
  --exclude='build' --exclude='dist' --exclude='*.egg-info' \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' \
  -czf "$TMP_DIR/addon.tar.gz" .

COPYFILE_DISABLE=1 tar -C "$REPO_ROOT/custom_components/govee_h6870" \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' \
  -czf "$TMP_DIR/component.tar.gz" .

echo "[2/4] Uploading packages to $HA_HOST..."
scp -q "$TMP_DIR/addon.tar.gz" "$TMP_DIR/component.tar.gz" "$HA_HOST:/tmp/"

echo "[3/4] Installing on $HA_HOST and reloading HA App Store..."
ssh "$HA_HOST" "
  mkdir -p /local_apps/govee_h6870_engine /homeassistant/custom_components/govee_h6870
  rm -rf /local_apps/govee_h6870_engine/* /homeassistant/custom_components/govee_h6870/*
  tar -xzf /tmp/addon.tar.gz -C /local_apps/govee_h6870_engine
  tar -xzf /tmp/component.tar.gz -C /homeassistant/custom_components/govee_h6870
  rm -f /tmp/addon.tar.gz /tmp/component.tar.gz
  ha store reload
"

echo "[4/4] Updating/rebuilding local_govee_h6870_engine..."
ssh "$HA_HOST" "ha apps update local_govee_h6870_engine || ha apps rebuild local_govee_h6870_engine"

echo "Done! Verify status with: curl -sS http://homeassistant.local:8099/api/info"
