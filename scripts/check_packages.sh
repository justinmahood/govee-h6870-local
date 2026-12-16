#!/usr/bin/env bash
# Build each wheel from its sdist, then test the installs away from the checkout.
set -euo pipefail
unset CDPATH
export PIP_NO_CACHE_DIR=1
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

mkdir "$tmp/tests"
bash scripts/stage_bundle.sh "$tmp/bundle" --addon
cp examples/rgb_output.py examples/standalone_engine.py "$tmp/"
cp -R "$tmp/bundle/packages/govee-h6870-control" "$tmp/control"
cp -R "$tmp/bundle/packages/rendering" "$tmp/rendering"
cp -R "$tmp/bundle/packages/engine" "$tmp/engine"
cp -R "$tmp/bundle/packages/bridges" "$tmp/bridges"
cp -R "$tmp/bundle/packages/hue-control" "$tmp/hue"
cmp LICENSE "$tmp/hue/LICENSE"
cmp LICENSE "$tmp/bridges/LICENSE"
cp tests/test_bridge_consumer.py tests/test_bridge_identity.py "$tmp/tests/"
cp tests/test_hue_control.py tests/test_control.py tests/test_rendering.py tests/test_outputs.py tests/test_headless.py tests/test_engine_consumer.py \
  tests/test_inventory_store.py tests/test_events.py tests/test_inventory.py tests/test_driver_registry.py tests/test_runtime_drivers.py \
  tests/test_readback.py tests/test_readback_concurrency.py tests/test_recovery_policy.py \
  tests/test_driver_discovery.py tests/test_runtime_presets.py tests/test_runtime_calibration.py \
  tests/test_live_calibration.py tests/test_runtime_designer.py tests/test_runtime_speech.py \
  tests/test_runtime_audio.py tests/test_runtime_pixels.py tests/test_runtime_controls.py "$tmp/tests/"
cd "$tmp"

for name in control rendering engine bridges hue bundle; do
  python -m build --no-isolation --outdir "$name-dist" "$name"
  python -m venv "$name-env"
  # Resolve the standalone dependency graph entirely from local builds.
  install_args=(--no-deps)
  if [[ "$name" == engine ]]; then
    # Deliberately omit the control wheel so a hard dependency fails here.
    install_args=(--find-links rendering-dist)
  elif [[ "$name" == bridges ]]; then
    # No physical driver should be needed for network inputs either.
    install_args=(--find-links rendering-dist --find-links engine-dist)
  fi
  "$name-env/bin/python" -I -m pip install --no-index "${install_args[@]}" "$name-dist"/*.whl
  "$name-env/bin/python" -I -m pip check
done

hue-env/bin/python -I -m unittest discover -s tests -p test_hue_control.py
control-env/bin/python -I - <<'PY'
from importlib.resources import files
from importlib.util import find_spec
import govee_h6870_control as control

assert find_spec("govee_h6870") is None
assert find_spec("govee_h6870_rendering") is None
assert find_spec("govee_h6870_engine") is None
assert find_spec("govee_h6870_control.ble") is not None
assert files(control).joinpath("py.typed").is_file()
for name in ("engine", "effects", "bridges", "server", "rendering", "outputs"):
    assert find_spec(f"govee_h6870_control.{name}") is None
for name in control.__all__:
    getattr(control, name)
PY
control-env/bin/python -I -m unittest discover -s tests -p test_control.py

rendering-env/bin/python -I - <<'PY'
from importlib.resources import files
from importlib.util import find_spec
import govee_h6870_rendering as rendering

assert find_spec("govee_h6870") is None
assert find_spec("govee_h6870_control") is None
assert find_spec("govee_h6870_engine") is None
assert files(rendering).joinpath("py.typed").is_file()
for name in ("engine", "effects", "bridges", "server", "protocol", "outputs", "devices", "calibration"):
    assert find_spec(f"govee_h6870_rendering.{name}") is None
for name in rendering.__all__:
    getattr(rendering, name)
PY
rendering-env/bin/python -I -m unittest discover -s tests -p test_rendering.py

engine-env/bin/python -I - <<'PY'
from importlib.util import find_spec
import sys
import govee_h6870_engine as engine
from govee_h6870_engine import outputs

for name in ("govee_h6870", "govee_h6870_control", "govee_h6870_bridges"):
    assert find_spec(name) is None, name
assert engine.DriverRegistry().enabled_builtins == {"virtual"}
assert {"H6870Device", "ManagedDevice"} <= set(engine.__all__)
assert outputs.VirtualDriver(7).pixel_count == 7
assert not hasattr(outputs, "H6870Driver")
for name in engine.__all__:
    getattr(engine, name)
for name in ("protocol", "_h6870_output", "engine.h6870_recovery"):
    assert f"govee_h6870_engine.{name}" not in sys.modules
PY
engine-env/bin/python -I -m unittest discover -s tests -p test_engine_consumer.py
engine-env/bin/python -I -m govee_h6870_engine.engine.inventory_export --help >/dev/null
engine-env/bin/python -I rgb_output.py
engine-env/bin/python -I standalone_engine.py

# A leftover namespace directory must not prevent a virtual-only startup.
engine-env/bin/python -I - <<'PY'
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

with TemporaryDirectory() as tmp:
    Path(tmp, "govee_h6870_control").mkdir()
    sys.path.insert(0, tmp)
    import govee_h6870_engine as engine
    from govee_h6870_engine import outputs

    assert engine.DriverRegistry().enabled_builtins == {"virtual"}
    assert not hasattr(outputs, "H6870Driver")
    assert "govee_h6870_control" not in sys.modules
    assert outputs.VirtualDriver(7).pixel_count == 7
PY

# A broken installed library must not be mistaken for an absent one.
engine-env/bin/python -I - <<'PY'
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

with TemporaryDirectory() as tmp:
    Path(tmp, "govee_h6870_control.py").write_text("import missing_control_dependency\n")
    sys.path.insert(0, tmp)
    try:
        import govee_h6870_engine
    except ModuleNotFoundError as exc:
        assert exc.name == "missing_control_dependency", exc
    else:
        raise AssertionError("Suppressed an import error inside the control library")
PY

# Exercise the supported upgrade path and require pip to resolve the extra.
engine-env/bin/python -I -m pip install --no-index --find-links engine-dist --find-links control-dist \
  --find-links rendering-dist 'govee-h6870-engine[h6870]'
engine-env/bin/python -I -m pip check
engine-env/bin/python -I - <<'PY'
from importlib.metadata import distribution
from importlib.resources import files
from importlib.util import find_spec
from pathlib import Path
import tarfile
import govee_h6870_control as control
import govee_h6870_engine as engine
from govee_h6870_engine import outputs, protocol
import govee_h6870_rendering as rendering
from govee_h6870_rendering import FrameOutput
from govee_h6870_rendering.audio_features import AudioState

assert find_spec("govee_h6870") is None
assert find_spec("govee_h6870_bridges") is None
for optional in ("aiohttp", "homeassistant", "aiosendspin", "zeroconf", "bleak"):
    assert find_spec(optional) is None, optional
for module in ("bridges", "server", "engine.server"):
    assert find_spec(f"govee_h6870_engine.{module}") is None
dist = distribution("govee-h6870-engine")
assert not dist.entry_points
assert files(engine).joinpath("py.typed").is_file()
# Check the actual files, including assets that would be invisible to find_spec.
forbidden = {"bridges", "server", "server.py", "static", "scenes", "scenes_h6870_raw.json", "standalone", "ble.py"}
with tarfile.open(next(Path("engine-dist").glob("*.tar.gz"))) as archive:
    for member in archive.getmembers():
        if member.isdir():
            continue
        parts = Path(member.name).parts[1:]
        assert forbidden.isdisjoint(parts), member.name
for path in dist.files:
    if path.parts[0] == f"govee_h6870_engine-{dist.version}.dist-info":
        continue
    assert path.parts[0] == "govee_h6870_engine" and ".." not in path.parts, path
    assert forbidden.isdisjoint(path.parts), path
    assert path.suffix in (".py", ".pyc") or path.name == "py.typed", path
assert {"H6870Device", "ManagedDevice"} <= set(engine.__all__)
assert engine.AudioState is AudioState
assert engine.FrameOutput is FrameOutput
assert engine.rendering.PALETTES is rendering.PALETTES
assert engine.DriverRegistry().enabled_builtins == {"virtual", "h6870"}
assert hasattr(outputs, "H6870Driver")
assert protocol.GoveeLanClient is control.GoveeLanClient
assert protocol.PALETTES is control.PALETTES
assert protocol.SceneCatalog is control.SceneCatalog
for name in engine.__all__:
    getattr(engine, name)
PY
engine-env/bin/python -I -m unittest discover -s tests -p test_engine_consumer.py
engine-env/bin/python -I -m govee_h6870_engine.engine.inventory_export --help >/dev/null
engine-env/bin/python -I rgb_output.py
engine-env/bin/python -I standalone_engine.py

bridges-env/bin/python -I - <<'PY'
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
import tarfile
import govee_h6870_bridges as bridges
import govee_h6870_engine as engine

for name in ("govee_h6870", "govee_h6870_control", "aiohttp", "homeassistant", "zeroconf", "aiosendspin", "bleak"):
    assert find_spec(name) is None, name
assert engine.DriverRegistry().enabled_builtins == {"virtual"}
assert bridges._bindings.EngineRuntime is engine.EngineRuntime
assert bridges._bindings.AudioState is engine.AudioState
assert find_spec("govee_h6870_bridges.ha_speech") is None
for name in bridges.__all__:
    getattr(bridges, name)
dist = distribution("govee-h6870-bridges")
assert not dist.entry_points and bridges.ddp.VERSION == bridges.sendspin.VERSION == dist.version
modules = {"__init__.py", "_api.py", "_bindings.py", "_host.py", "ddp.py", "identity.py", "music_targets.py", "services.py", "sendspin.py", "wled.py", "py.typed"}
with tarfile.open(next(Path("bridges-dist").glob("*.tar.gz"))) as archive:
    sources = {Path(m.name).relative_to(Path(m.name).parts[0]).as_posix()
               for m in archive.getmembers() if m.isfile()}
    package_files = {f"src/govee_h6870_bridges/{name}" for name in modules}
    metadata = {"README.md", "pyproject.toml", "PKG-INFO", "LICENSE", "setup.cfg"}
    assert {p for p in sources if not p.startswith("src/govee_h6870_bridges.egg-info/")} == (
        package_files | metadata
    ), sources
installed = set()
for path in dist.files:
    if path.parts[0] == f"govee_h6870_bridges-{dist.version}.dist-info":
        continue
    assert path.parts[0] == "govee_h6870_bridges" and ".." not in path.parts, path
    if path.suffix != ".pyc":
        installed.add(path.relative_to(path.parts[0]).as_posix())
assert installed == modules, installed
PY
bridges-env/bin/python -I - <<'PY'
from importlib.metadata import PackageNotFoundError
from unittest.mock import patch
with patch("importlib.metadata.version", side_effect=PackageNotFoundError("govee-h6870-bridges")):
    import govee_h6870_bridges as bridges
assert bridges.ddp.VERSION == bridges.sendspin.VERSION == "0+unknown"
PY
bridges-env/bin/python -I -m unittest discover -s tests -p 'test_bridge_*.py'

# Adding LAN support must preserve the same bridge contracts.
bridges-env/bin/python -I -m pip install --no-index --find-links engine-dist --find-links control-dist \
  --find-links rendering-dist 'govee-h6870-engine[h6870]'
bridges-env/bin/python -I -m pip check
bridges-env/bin/python -I - <<'PY'
from importlib.util import find_spec
import govee_h6870_bridges as bridges
import govee_h6870_engine as engine

assert find_spec("govee_h6870") is None
assert engine.DriverRegistry().enabled_builtins == {"virtual", "h6870"}
assert bridges._bindings.EngineRuntime is engine.EngineRuntime
PY
bridges-env/bin/python -I -m unittest discover -s tests -p 'test_bridge_*.py'

bundle-env/bin/python -I - <<'PY'
from importlib.metadata import distribution
from importlib.resources import files
from importlib.util import find_spec
from pathlib import Path
import sys
from govee_h6870.rendering import VirtualOutput, generate_cone_spiral

assert "govee_h6870.protocol" not in sys.modules
from govee_h6870.rendering.spatial import STREAM_EFFECTS

output = VirtualOutput(37)
render = STREAM_EFFECTS["3D: Double Helix"](generate_cone_spiral(output.pixel_count), lambda: 50, lambda: [])
output.write_frame(render(0.5))
assert len(output.last_frame) == 37
for module in ("protocol", "effects", "devices", "outputs", "engine", "bridges", "server"):
    assert f"govee_h6870.{module}" not in sys.modules

from govee_h6870 import EngineConfig, SceneCatalog
from govee_h6870 import engine
from govee_h6870.engine import EngineRuntime, DisplayCommandError, RuntimeTarget
from govee_h6870.scenes.catalog import SceneCatalog as LegacyCatalog

assert {"EngineConfig", "RuntimeConfig", "EngineRuntime", "EngineSnapshot", "RuntimeTarget", "DisplayCommandError"} <= set(engine.__all__)
assert "EngineNotRunningError" in engine.__all__
assert {"H6870Device", "ManagedDevice"} <= set(engine.__all__)
assert {"PresetCatalog", "PresetChange", "SceneCatalogSnapshot"} <= set(engine.__all__)
assert "LiveCalibrationSession" in engine.__all__
assert {"AudioInput", "AudioSource"} <= set(engine.__all__)
assert {"PixelInput", "PixelTarget"} <= set(engine.__all__)
assert {"ControlSnapshot", "DeviceControl"} <= set(engine.__all__)
assert {"CalibrationConflictError", "validate_device_entry"} <= set(engine.__all__)
assert {"DesignerFrame", "DesignerSession", "SpeechActivation"} <= set(engine.__all__)
assert {
    "DriverConfig", "DriverDiscovery", "DriverFactory", "DriverInfo", "DriverOption", "DriverRegistry", "DriverValidator",
} <= set(engine.__all__)
assert {"RecoveryEdit", "RecoveryPlan", "RecoveryPolicy"} <= set(engine.__all__)
assert {"CalibrationLayout", "DeviceCapabilities", "DeviceDriver", "Frame", "FrameOutput", "RGB", "check_frame_size"} <= set(engine.__all__)
assert {"AudioState", "SPECTRUM_BINS"} <= set(engine.__all__)
for name in engine.__all__:
    getattr(engine, name)
assert issubclass(DisplayCommandError, OSError)
assert find_spec("govee_h6870_control") is None
assert find_spec("govee_h6870_rendering") is None
assert find_spec("govee_h6870_engine") is None
assert find_spec("govee_h6870_bridges") is None
assert find_spec("govee_h6870.standalone") is None
for module in ("govee_h6870.engine.server", "govee_h6870.server", "govee_h6870.bridges",
               "govee_h6870.protocol.ble", "aiohttp", "homeassistant", "aiosendspin", "zeroconf"):
    assert module not in sys.modules, module
assert SceneCatalog is LegacyCatalog
assert len(SceneCatalog().scenes) == 161
assert files("govee_h6870").joinpath("py.typed").is_file()
assert not files("govee_h6870").joinpath("pyproject.toml").is_file()
assert files("govee_h6870.protocol").joinpath("py.typed").is_file()
assert files("govee_h6870.rendering").joinpath("py.typed").is_file()
assert find_spec("govee_h6870.server") is not None
for module in ("__main__", "app", "ui", "websockets", "catalog"):
    assert find_spec(f"govee_h6870.server.{module}") is not None, module
assert "govee_h6870.server.app" not in sys.modules
assert find_spec("govee_h6870.bridges.standalone") is None
from govee_h6870.server import STATIC_DIR
assert "aiohttp" not in sys.modules
assets = files("govee_h6870.server").joinpath("static")
assert STATIC_DIR == assets.resolve()
source = Path("bundle/apps/server/src/server/static")
asset_names = {p.name for p in source.iterdir() if p.suffix in {".html", ".css", ".js", ".svg", ".png"}}
assert {"index.html", "icon.png", "styles.css", "light_commands.js", "driver_setup.js", "position_editor.js", "displays.js", "music_targets.js", "playback.js", "spaces.js", "app.js", "mapper_live.js"} <= asset_names
installed_names = {p.name for p in assets.iterdir()}
assert installed_names == asset_names, sorted(installed_names ^ asset_names)
for name in asset_names:
    assert assets.joinpath(name).read_bytes() == (source / name).read_bytes(), name
assert not files(engine).joinpath("static").is_dir()
assert find_spec("govee_h6870.engine.server") is not None
scripts = distribution("govee-h6870").entry_points.select(group="console_scripts")
assert scripts["wavefront-server"].value == scripts["govee-h6870-server"].value == "govee_h6870.server:main"
PY
bundle-env/bin/python -I -m govee_h6870.engine.inventory_export --help >/dev/null
bundle-env/bin/python -I -m unittest discover -s tests
# This application must work outside the checkout using only the installed base wheel.
bundle-env/bin/python -I rgb_output.py

bundle-env/bin/python -I -m pip install --no-index --find-links control-dist --find-links rendering-dist \
  --find-links engine-dist hue-dist/*.whl bridges-dist/*.whl 'govee-h6870-engine[h6870]'
bundle-env/bin/python -I -m pip check
bundle-env/bin/python -I - <<'PY'
import asyncio
from importlib.metadata import files as distribution_files, version
from importlib.resources import files
from itertools import combinations
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import govee_h6870
from govee_h6870 import bridges as bundled_bridges
import govee_h6870_bridges as standalone_bridges
import hue_area_control as standalone_hue
from govee_h6870 import hue_control as bundled_hue
import govee_h6870.protocol as bundled
import govee_h6870_control as standalone
from govee_h6870 import engine as bundled_engine
import govee_h6870_engine as standalone_engine
from govee_h6870_engine import protocol as engine_control
from govee_h6870 import rendering as bundled_rendering
from govee_h6870.rendering.audio_features import AudioState as BundledAudio
import govee_h6870_rendering as standalone_rendering
from govee_h6870_rendering.audio_features import AudioState as StandaloneAudio
from govee_h6870_rendering.spatial import STREAM_EFFECTS

distributions = ("govee-h6870", "govee-h6870-control", "govee-h6870-rendering", "govee-h6870-engine", "govee-h6870-bridges", "hue-area-control")
for a, b in combinations(distributions, 2):
    assert set(distribution_files(a)).isdisjoint(distribution_files(b)), (a, b)
for package in (govee_h6870, bundled, standalone, bundled_rendering, standalone_rendering, bundled_engine,
                standalone_engine, bundled_bridges, standalone_bridges, bundled_hue, standalone_hue):
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        assert not files(package).joinpath(name).is_file(), (package.__name__, name)
assert standalone_rendering.PALETTES == bundled_rendering.PALETTES == standalone.PALETTES == bundled.PALETTES
assert bundled_rendering.__all__ == standalone_rendering.__all__
assert bundled.__all__ == standalone.__all__
assert bundled.SceneCatalog().scenes == standalone.SceneCatalog().scenes

def payload(root, prefix=""):
    result = {}
    for entry in root.iterdir():
        path = prefix + entry.name
        if entry.is_file():
            result[path] = entry.read_bytes()
        elif entry.name != "__pycache__":
            result.update(payload(entry, path + "/"))
    return result

for library, packaged in ((standalone, bundled), (standalone_rendering, bundled_rendering), (standalone_hue, bundled_hue)):
    assert payload(files(library)) == payload(files(packaged)), library.__name__

assert bundled_engine.__all__ == standalone_engine.__all__
assert bundled_engine.EngineRuntime is not standalone_engine.EngineRuntime
assert bundled_bridges.__all__ == standalone_bridges.__all__
assert bundled_bridges._bindings.__all__ == standalone_bridges._bindings.__all__
assert bundled_bridges._bindings.EngineRuntime is bundled_engine.EngineRuntime
assert standalone_bridges._bindings.EngineRuntime is standalone_engine.EngineRuntime
assert bundled_bridges.ddp.VERSION == bundled_bridges.sendspin.VERSION == govee_h6870.__version__
assert version("govee-h6870") == govee_h6870.__version__
bridge_files = payload(files(standalone_bridges))
app_bridge_files = payload(files(bundled_bridges))
different_paths = app_bridge_files.keys() ^ bridge_files.keys()
assert different_paths == {"ha_speech.py"}, different_paths
assert "ha_speech.py" in app_bridge_files
for path in bridge_files.keys() - {"__init__.py", "_bindings.py"}:
    assert bridge_files[path] == app_bridge_files[path], path
for api, foreign in ((bundled_engine, standalone_engine), (standalone_engine, bundled_engine)):
    for config in (foreign.RuntimeConfig(), foreign.EngineConfig()):
        try:
            api.EngineRuntime(config)
        except TypeError as exc:
            assert "same installation" in str(exc)
        else:
            raise AssertionError("EngineRuntime accepted a foreign configuration")
assert bundled_engine.AudioState is BundledAudio
assert standalone_engine.AudioState is StandaloneAudio
assert BundledAudio is not StandaloneAudio
assert engine_control.SceneCatalog is standalone.SceneCatalog
assert engine_control.SceneCatalog is not bundled.SceneCatalog
assert run_path("rgb_output.py")["EngineRuntime"] is bundled_engine.EngineRuntime

# Both wheels must ship the same implementation, apart from the server shim.
def runtime_sources(dist):
    return {
        path.relative_to(path.parts[0]) for path in distribution_files(dist)
        if path.parts[1:2] == ("engine",) and path.suffix == ".py"
    }

shared = runtime_sources("govee-h6870") - {Path("engine/server.py")}
standalone_sources = runtime_sources("govee-h6870-engine")
assert shared == standalone_sources, shared ^ standalone_sources
shared.update(Path(name) for name in (
    "_async.py", "_h6870_output.py", "_legacy_calibration.py", "devices.py", "outputs.py",
    "effects/calibration.py", "effects/mapper_sfm.py",
))
# Each distribution has its own initializer. The public exports are checked above.
shared.remove(Path("engine/__init__.py"))
for path in shared:
    app_source = files(govee_h6870).joinpath(*path.parts)
    engine_source = files(standalone_engine).joinpath(*path.parts)
    assert app_source.read_bytes() == engine_source.read_bytes(), path

def reject_mixed_installation(factory, *args, **kwargs):
    try:
        factory(*args, **kwargs)
    except TypeError as exc:
        assert "same installation" in str(exc), exc
    else:
        raise AssertionError(f"{factory} accepted a foreign installation")

async def check_installations(api, bridges, foreign_audio, foreign_bridges):
    with TemporaryDirectory() as directory:
        config = api.EngineConfig(data_dir=Path(directory), auto_discover=False)
        async with api.EngineRuntime(config) as runtime, runtime.audio_input() as audio:
            identity = foreign_bridges.BridgeIdentity(
                name="Studio", manufacturer="Example", model="Panel", mdns_prefix="studio",
            )
            reject_mixed_installation(bridges.BridgeConfig, identity=identity)
            for host in (runtime, runtime.manager):
                reject_mixed_installation(bridges.WledBridge, host, identity=identity)
                reject_mixed_installation(bridges.DdpArtnetReceiver, host, identity=identity)
                reject_mixed_installation(
                    bridges.SendspinVisualizerBridge, host, "", "Test", Path(directory), identity=identity,
                )
                reject_mixed_installation(foreign_bridges.BridgeServices, host, foreign_bridges.BridgeConfig())
                reject_mixed_installation(foreign_bridges.WledBridge, host)
                reject_mixed_installation(foreign_bridges.DdpArtnetReceiver, host)
                reject_mixed_installation(foreign_bridges.SendspinVisualizerBridge, host, "", "Test", Path(directory))
                reject_mixed_installation(foreign_bridges._host.status_publisher, host, "wled")
                reject_mixed_installation(bridges.BridgeServices, host, foreign_bridges.BridgeConfig())
                reject_mixed_installation(bridges.BridgeServices, host, foreign_bridges._bindings.EngineConfig())
            try:
                await audio.push(foreign_audio(playing=True))
            except ValueError as exc:
                assert "AudioState" in str(exc), exc
            else:
                raise AssertionError(f"{api.__name__} accepted the other engine's audio type")

asyncio.run(check_installations(bundled_engine, bundled_bridges, StandaloneAudio, standalone_bridges))
asyncio.run(check_installations(standalone_engine, standalone_bridges, BundledAudio, bundled_bridges))

# Pass ordinary RGB tuples from the standalone renderer to both control encoders.
points = standalone_rendering.generate_cone_spiral(standalone.LED_COUNT)
render = STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: [])
frame = render(0.5)
mapped = standalone.map_250_to_243(frame)
assert len(mapped) == standalone.RAZER_COUNT
assert standalone.build_razer_frame(mapped) == bundled.build_razer_frame(bundled.map_250_to_243(frame))
PY
bundle-env/bin/python -I rgb_output.py
bundle-env/bin/python -I standalone_engine.py

# Exercise each workspace project from outside its source tree. Strict editable
# installs link the bundled modules into a separate tree beside __init__.py.
python -m venv editable-env
for mode in default strict; do
  python - "$mode" <<'PY'
from build import ProjectBuilder
from pathlib import Path
import sys
import tomllib

mode = sys.argv[1]
settings = {"editable_mode": "strict"} if mode == "strict" else {}
root = Path("bundle")
workspace = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["uv"]["workspace"]
for project in [root, *(root / member for member in workspace["members"])]:
    ProjectBuilder(project).build("editable", f"{mode}-dist", config_settings=settings)
PY
  editable-env/bin/python -I -m pip install --no-index --no-deps --force-reinstall "$mode-dist"/govee_h6870-*.whl
  editable-env/bin/python -I - "$mode" <<'PY'
import importlib
import importlib.util
from importlib.resources import files
import sys

import govee_h6870 as app
from govee_h6870 import bridges, devices, effects, engine, outputs, protocol, rendering, server
from govee_h6870.effects import calibration
from govee_h6870.engine import runtime

for project in ("bridges", "engine", "rendering", "control"):
    assert importlib.util.find_spec(f"govee_h6870_{project}") is None
assert bridges._bindings.EngineRuntime is engine.EngineRuntime
assert engine.FrameOutput is rendering.FrameOutput
assert importlib.util.find_spec("govee_h6870.bridges.ha_speech") is not None
assert runtime.EngineRuntime is engine.EngineRuntime
assert devices.DeviceCapabilities is engine.DeviceCapabilities
assert outputs.VirtualDriver(5).pixel_count == 5
assert calibration.triangulate_captures is app.triangulate_captures
assert importlib.util.find_spec("govee_h6870.engine.server") is not None
assert "aiohttp" not in sys.modules
for name in ("index.html", "icon.png", "styles.css", "light_commands.js", "driver_setup.js", "position_editor.js", "displays.js", "music_targets.js", "playback.js", "spaces.js", "app.js", "mapper_live.js"):
    asset = server.STATIC_DIR / name
    assert asset.is_file() and not asset.is_symlink(), asset
    assert asset.read_bytes() == files(server).joinpath("static", name).read_bytes(), asset
for package in (app, engine, effects, bridges):
    paths = list(package.__path__)
    assert len(paths) == len(set(paths)), (package, paths)
    if sys.argv[1] == "strict":
        assert len(paths) == 1, (package, paths)
    importlib.reload(package)
    assert list(package.__path__) == paths, (package, package.__path__)
    assert "_extend_package" not in vars(package), package
assert not {"_Path", "_here", "_project", "_module", "_src", "_add_checkout_package"} & set(dir(app))
assert app.SceneCatalog is protocol.SceneCatalog
assert len(app.SceneCatalog().scenes) == 161
assert app.Point3D is rendering.Point3D
for library in (protocol, rendering):
    assert files(library).joinpath("py.typed").is_file()
PY

  # Resolve the editable dependency chain from bridges down to rendering.
  python -m venv "$mode-libs"
  python_bin="$mode-libs/bin/python"
  "$python_bin" -I -m pip install --no-index --find-links "$mode-dist" govee-h6870-bridges
  "$python_bin" -I - <<'PY'
from importlib.util import find_spec
import govee_h6870_bridges as bridges
import govee_h6870_engine as engine
from govee_h6870_rendering.audio_features import AudioState

for name in ("govee_h6870", "govee_h6870_control", "govee_h6870_engine.engine.server",
             "govee_h6870_bridges.ha_speech"):
    assert find_spec(name) is None, name
assert engine.DriverRegistry().enabled_builtins == {"virtual"}
assert bridges._bindings.EngineRuntime is engine.EngineRuntime
assert bridges._bindings.AudioState is engine.AudioState is AudioState
PY
  "$python_bin" -I -m pip install --no-index --find-links "$mode-dist" govee-h6870 hue-area-control 'govee-h6870-engine[h6870]'
  "$python_bin" -I -m pip check
  "$python_bin" -I - <<'PY'
import govee_h6870_bridges as bridges
import govee_h6870_control as control
import govee_h6870_engine as engine
from govee_h6870_engine import protocol
import hue_area_control
from govee_h6870 import hue_control
assert hue_area_control.__all__ == hue_control.__all__
from govee_h6870 import bridges as app_bridges, engine as app_engine, protocol as app_protocol

assert engine.DriverRegistry().enabled_builtins == {"virtual", "h6870"}
assert protocol.SceneCatalog is control.SceneCatalog
assert app_protocol.SceneCatalog is not control.SceneCatalog
assert app_bridges._bindings.EngineRuntime is app_engine.EngineRuntime
assert bridges._bindings.EngineRuntime is engine.EngineRuntime
assert engine.EngineRuntime is not app_engine.EngineRuntime
assert app_bridges._bindings.AudioState is app_engine.AudioState
assert bridges._bindings.AudioState is engine.AudioState
assert app_engine.AudioState is not engine.AudioState
PY
done
echo "Verified Hue and H6870 control, rendering, engine and bridges with and without H6870, and the application bundle."
