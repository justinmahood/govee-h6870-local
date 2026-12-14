#!/usr/bin/env bash
# Stage the same self-contained application for add-on and distribution builds.
set -euo pipefail
dest="${1:?Pass the destination directory}"
mkdir -p "$dest"
dest="$(cd "$dest" && pwd)"
cd "$(dirname "$0")/.."
COPYFILE_DISABLE=1 tar --exclude='build' --exclude='dist' --exclude='*.egg-info' \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.DS_Store' --exclude='.env' \
  -cf - pyproject.toml README.md LICENSE govee_h6870 \
  packages/rendering packages/govee-h6870-control | tar -xf - -C "$dest"
