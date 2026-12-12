#!/usr/bin/env bash
# Build each wheel from its sdist, then test the installs away from the checkout.
set -euo pipefail
export PIP_NO_CACHE_DIR=1
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

mkdir "$tmp/bundle"
cp pyproject.toml README.md LICENSE "$tmp/bundle/"
cp -R govee_h6870 "$tmp/bundle/"
cp -R govee_h6870/protocol "$tmp/control"
cp tests/test_control.py "$tmp/"
cd "$tmp"

for name in control bundle; do
  python -m build --no-isolation --outdir "$name-dist" "$name"
  python -m venv "$name-env"
  "$name-env/bin/python" -I -m pip install --no-index --no-deps "$name-dist"/*.whl
  "$name-env/bin/python" -I -m pip check
done

control-env/bin/python -I - <<'PY'
from importlib.resources import files
from importlib.util import find_spec
import govee_h6870_control as control

assert find_spec("govee_h6870") is None
assert find_spec("govee_h6870_control.ble") is not None
assert files(control).joinpath("py.typed").is_file()
for name in ("engine", "effects", "bridges"):
    assert find_spec(f"govee_h6870_control.{name}") is None
PY
control-env/bin/python -I -m unittest discover -s . -p test_control.py

bundle-env/bin/python -I - <<'PY'
from importlib.resources import files
from importlib.util import find_spec
from govee_h6870 import EngineConfig, SceneCatalog
from govee_h6870.scenes.catalog import SceneCatalog as LegacyCatalog

assert find_spec("govee_h6870_control") is None
assert SceneCatalog is LegacyCatalog
assert len(SceneCatalog().scenes) == 161
assert files("govee_h6870").joinpath("py.typed").is_file()
assert files("govee_h6870.engine").joinpath("static/index.html").is_file()
PY

bundle-env/bin/python -I -m pip install --no-index --no-deps control-dist/*.whl
bundle-env/bin/python -I - <<'PY'
from importlib.metadata import files
import govee_h6870.protocol as bundled
import govee_h6870_control as standalone

assert set(files("govee-h6870")).isdisjoint(files("govee-h6870-control"))
assert bundled.__all__ == standalone.__all__
assert bundled.SceneCatalog().scenes == standalone.SceneCatalog().scenes
PY
echo "Verified standalone control, bundled engine and side-by-side installs."
