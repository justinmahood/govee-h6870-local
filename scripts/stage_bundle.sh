#!/usr/bin/env bash
# Stage the same self-contained application for add-on and distribution builds.
set -euo pipefail
unset CDPATH
dest="${1:?Pass the destination directory}"
if [[ $# -gt 2 || ( $# -eq 2 && "$2" != --addon ) ]]; then
  echo "Usage: $0 DEST [--addon]" >&2
  exit 2
fi
[[ "$dest" == /* ]] || dest="./$dest"
mkdir -p -- "$dest"
dest="$(cd -- "$dest" && pwd -P)"
shopt -s dotglob nullglob
entries=("$dest"/*)
if (( ${#entries[@]} )); then
  echo "Staging directory must be empty: $dest" >&2
  exit 1
fi
cd -- "$(dirname "$0")/.."
COPYFILE_DISABLE=1 tar --exclude='build' --exclude='dist' --exclude='*.egg-info' \
  --exclude='__pycache__' --exclude='*.py[cod]' --exclude='.DS_Store' \
  --exclude='.venv*' --exclude='.pytest_cache' --exclude='.ledfx-config' \
  --exclude='.env' --exclude='.env.*' --exclude='*.pem' --exclude='*.key' \
  --exclude='.hue-provision' --exclude='.wavefront-import' --exclude='hue-pairing.json' \
  --exclude='captures_2d.json' --exclude='tree_map_3d_raw.json' \
  -cf - pyproject.toml setup.py README.md LICENSE govee_h6870 apps/server/src/server \
  packages/rendering packages/govee-h6870-control packages/engine packages/bridges packages/hue-control | tar -xf - -C "$dest"
if [[ "${2:-}" == "--addon" ]]; then
  cp addon_wavefront/{config.yaml,build.yaml,Dockerfile,run.py,.dockerignore,DOCS.md,icon.png,logo.png} "$dest/"
fi
