#!/usr/bin/env bash
# Build the UI-only Home Assistant app from this checkout. No engine, drivers or data.
set -euo pipefail
cd "$(dirname "$0")"
dest="${1:?Pass an absolute path to an empty directory}"
[[ "$dest" == /* ]] || exit 2
mkdir -p "$dest"
[[ -z "$(ls -A "$dest")" ]] || exit 2
cp config.yaml.in "$dest/config.yaml"
cp Dockerfile panel.py ../server/src/server/ui.py "$dest/"
cp -R ../server/src/server/static "$dest/"
cp "$dest/static/icon.png" "$dest/icon.png"
# Docker copies files as root, but the panel runs as UID 65534. A checkout
# with private file modes must still yield readable scripts and assets.
chmod a+r "$dest"/{panel.py,ui.py,icon.png}
chmod -R a+rX "$dest/static"
