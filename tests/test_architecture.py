"""Unit tests for EngineConfig/CLI, atomic persistence, FrameArbiter, and library exports."""

from __future__ import annotations

import ast
import asyncio
from importlib.util import find_spec, resolve_name
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import tomllib
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import wavefront
from wavefront.engine import (
    SYNC_POLICIES,
    DeviceManager,
    EngineConfig,
    FrameArbiter,
    FrameSource,
    atomic_write_json,
    atomic_write_text,
    parse_cli_args,
)


PACKAGE = ROOT / "wavefront"
ENGINE = ROOT / "packages/engine/src/wavefront_engine"
BRIDGES = ROOT / "packages/bridges/src/wavefront_bridges"


def _source_packages(root: Path, name: str = "wavefront") -> set[str]:
    """Follow regular packages only. Build adapters live under non-package directories."""
    packages = {name}
    for init in root.glob("*/__init__.py"):
        packages.update(_source_packages(init.parent, f"{name}.{init.parent.name}"))
    return packages


def _engine_sources() -> set[Path]:
    """Sources shared with the standalone runtime, excluding the legacy launcher."""
    sources = set((ENGINE / "engine").rglob("*.py"))
    sources.discard(ENGINE / "engine/__init__.py")
    sources.add(PACKAGE / "_installation.py")
    sources.update(ENGINE / name for name in (
        "_async.py", "_legacy_calibration.py", "_h6870_output.py",
        "effects/beacons.py", "effects/reconstruction.py", "effects/fixtures.py",
        "effects/registration.py",
        "devices.py", "outputs.py", "effects/calibration.py", "effects/mapper_sfm.py",
    ))
    return sources


def _module_name(source: Path) -> str:
    path = source.parent if source.name == "__init__.py" else source.with_suffix("")
    if path.is_relative_to(BRIDGES):
        return ".".join(("wavefront.bridges", *path.relative_to(BRIDGES).parts))
    if path.is_relative_to(ENGINE):
        return ".".join(("wavefront", *path.relative_to(ENGINE).parts))
    return ".".join(path.relative_to(ROOT).parts)


def _relative_import(package: str, node: ast.ImportFrom, name: str) -> tuple[str, str | None]:
    """Distinguish an imported child module from an attribute on its parent."""
    target = resolve_name("." * node.level + (node.module or ""), package)
    parts = target.split(".")[1:]
    roots = [Path(root).joinpath(*parts) for root in wavefront.__path__]
    # The standalone bridge sources extend the bridges package, not the app root.
    if parts[:1] == ["bridges"]:
        roots.append(BRIDGES.joinpath(*parts[1:]))
    for root in roots:
        child = root / name
        if child.with_suffix(".py").is_file() or (child / "__init__.py").is_file():
            return f"{target}.{name}", None
    return target, name


class TestPublicLibrarySurface(unittest.TestCase):
    def test_engine_exports_the_driver_and_frame_contracts_used_by_embedders(self) -> None:
        from wavefront import devices, engine, rendering
        from wavefront.rendering import audio_features

        for owner, names in (
            (devices, ("CalibrationLayout", "DeviceCapabilities", "DeviceDriver", "DisplayLayout")),
            (rendering, ("Frame", "FrameOutput", "RGB", "check_frame_size")),
            (audio_features, ("AudioState", "SPECTRUM_BINS")),
        ):
            for name in names:
                with self.subTest(name=name):
                    self.assertIn(name, engine.__all__)
                    self.assertIs(getattr(engine, name), getattr(owner, name))

    def test_engine_sources_use_only_headless_dependencies(self) -> None:
        shared = _engine_sources()
        # The bundle also executes effects/__init__.py and its compatibility imports.
        effects = set((PACKAGE / "effects").rglob("*.py")) | {PACKAGE / "_workspace.py"}
        allowed = {_module_name(p) for p in shared} | {"wavefront.engine"}
        bundled = {_module_name(p) for p in effects}
        libraries = {
            "wavefront.protocol", "wavefront.rendering", "wavefront.rendering.audio",
            "wavefront.rendering.audio_features", "wavefront.rendering.composer",
            "wavefront.rendering.geometry", "wavefront.rendering.spatial",
        }
        allowed.update(libraries)
        required = {module: set() for module in libraries}
        for source in sorted(shared | effects):
            dependencies = allowed if source in shared else allowed | bundled
            package = _module_name(source.parent / "__init__.py")
            path = str(source.relative_to(ROOT))
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == "__import__":
                    self.fail(f"{path}:{node.lineno} uses a dynamic import")
                if not isinstance(node, (ast.Import, ast.ImportFrom)):
                    continue
                for alias in node.names:
                    with self.subTest(source=path, line=node.lineno, name=alias.name):
                        self.assertNotEqual(alias.name, "*")
                        if isinstance(node, ast.ImportFrom) and node.level:
                            module, symbol = _relative_import(package, node, alias.name)
                            self.assertIn(module, dependencies)
                            if source in {
                                ENGINE / "engine/driver_registry.py", ENGINE / "engine/commands.py",
                                ENGINE / "engine/h6870_identity.py", ENGINE / "engine/registration.py",
                                ENGINE / "engine/readback.py", ENGINE / "engine/recovery.py",
                                ENGINE / "engine/display_runtime.py", ENGINE / "engine/designer.py",
                                ENGINE / "engine/camera_map.py", ENGINE / "effects/calibration.py",
                                ENGINE / "effects/mapper_sfm.py", ENGINE / "_legacy_calibration.py",
                                ENGINE / "effects/beacons.py", ENGINE / "effects/reconstruction.py", ENGINE / "effects/fixtures.py",
                                ENGINE / "effects/registration.py", ENGINE / "engine/survey.py",
                            }:
                                self.assertNotIn(module, {"wavefront.outputs", "wavefront.protocol"})
                            if module == "wavefront._h6870_output":
                                self.assertEqual(source, ENGINE / "outputs.py")
                            if module == "wavefront.engine.h6870_recovery":
                                self.assertEqual(source, ENGINE / "engine/builtin_drivers.py")
                            if source in shared and module == "wavefront.protocol":
                                self.assertIn(source, {ENGINE / "engine/builtin_drivers.py", ENGINE / "_h6870_output.py"})
                            if source in shared and module in libraries and symbol is not None:
                                required[module].add(symbol)
                        else:
                            module = node.module if isinstance(node, ast.ImportFrom) else alias.name
                            self.assertNotEqual(module, "importlib")
                            self.assertNotEqual((module, alias.name), ("builtins", "__import__"))
                            self.assertIn(module.split(".")[0], sys.stdlib_module_names)

        # Keep deferred and type-only imports in sync with the standalone adapters too.
        # Preserve the public exports of the 0.1.0 protocol adapter.
        required["wavefront.protocol"].update({"PALETTES", "RAZER_COUNT", "razer_index_to_physical_250"})
        for module, symbols in required.items():
            with self.subTest(adapter=module):
                self._check_standalone_adapter(module, symbols)

    def _check_standalone_adapter(self, module: str, symbols: set[str]) -> None:
        relative = module.removeprefix("wavefront.")
        provider = "govee_h6870_control" if relative == "protocol" else f"wavefront_{relative}"
        path = ENGINE.joinpath(*relative.split("."))
        path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")

        imports = set()
        exports = []
        for stmt in ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module == provider and not stmt.level:
                imports.update(alias.asname or alias.name for alias in stmt.names)
            if isinstance(stmt, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__all__" for target in stmt.targets
            ):
                exports.append(ast.literal_eval(stmt.value))
        self.assertEqual(imports, symbols)
        self.assertEqual(len(exports), 1)
        self.assertCountEqual(exports[0], symbols)

    def test_shared_bridges_use_only_their_bindings_and_optional_dependencies(self) -> None:
        shared = set(BRIDGES.rglob("*.py")) - {BRIDGES / "__init__.py", BRIDGES / "_bindings.py"}
        allowed = {_module_name(path) for path in shared} | {"wavefront.bridges._bindings"}
        required = set()
        for path in sorted(shared):
            package = _module_name(path.parent / "__init__.py")
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    self.assertNotEqual(node.id, "__import__")
                if not isinstance(node, (ast.Import, ast.ImportFrom)):
                    continue
                for alias in node.names:
                    with self.subTest(path=path.name, line=node.lineno, name=alias.name):
                        self.assertNotEqual(alias.name, "*")
                        if isinstance(node, ast.ImportFrom) and node.level:
                            module, symbol = _relative_import(package, node, alias.name)
                            self.assertIn(module, allowed)
                            if module == "wavefront.bridges._bindings":
                                required.add(symbol)
                        else:
                            module = node.module if isinstance(node, ast.ImportFrom) else alias.name
                            self.assertNotIn(module, {"importlib", "builtins"})
                            self.assertIn(module.split(".")[0], sys.stdlib_module_names | {"aiohttp", "aiosendspin", "zeroconf"})

        for path in (PACKAGE / "bridges/_bindings.py", BRIDGES / "_bindings.py"):
            with self.subTest(bindings=path):
                syntax = ast.parse(path.read_text(), filename=str(path))
                exports = [ast.literal_eval(stmt.value) for stmt in syntax.body if isinstance(stmt, ast.Assign)
                           and any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets)]
                self.assertEqual(len(exports), 1)
                self.assertCountEqual(exports[0], required)

    def _check_bridge_bindings(self, source: str, *, standalone: bool) -> None:
        from wavefront import engine

        # Binding modules import named symbols so their origin can be checked
        # without loading an optional wheel or executing a hardware adapter.
        engine_module = "wavefront_engine" if standalone else "engine"
        rendering_module = "wavefront_rendering" if standalone else "rendering"
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Name):
                self.assertNotEqual(node.id, "__import__")
            if isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "__import__")
            self.assertNotIsInstance(node, ast.Import, "Use named imports in bridge bindings")
            if not isinstance(node, ast.ImportFrom):
                continue
            self.assertEqual(node.level, 0 if standalone else 2, ast.unparse(node))
            names = {alias.name for alias in node.names}
            self.assertNotIn("*", names)
            module = node.module or ""
            if standalone and module == "importlib.metadata":
                self.assertLessEqual(names, {"PackageNotFoundError", "version"})
            elif not standalone and not module:
                self.assertEqual(names, {"__version__"})
            elif module == engine_module:
                self.assertLessEqual(names, set(engine.__all__))
            else:
                self.assertTrue(module == rendering_module or module.startswith(rendering_module + "."), module)

    def test_bridge_bindings_do_not_import_hardware_control(self) -> None:
        root = PACKAGE / "bridges"
        self._check_bridge_bindings((root / "_bindings.py").read_text(), standalone=False)
        self._check_bridge_bindings((BRIDGES / "_bindings.py").read_text(), standalone=True)

    def test_bridge_binding_guard_rejects_indirect_and_cross_installation_imports(self) -> None:
        for standalone, statements in (
            (False, (
                "from ..engine import server as api", "from .. import protocol",
                "from ..engine.h6870_recovery import plan_recovery",
                "from wavefront_engine import EngineRuntime", "from ..rendering import *",
            )),
            (True, (
                "from ..engine import EngineRuntime", "from wavefront_engine import protocol",
                "from wavefront_engine.protocol import GoveeLanClient",
                "from wavefront_engine._h6870_output import H6870Driver",
                "from wavefront_engine.engine.h6870_recovery import plan_recovery",
                "from wavefront_rendering import *",
            )),
        ):
            for statement in (*statements, "import builtins", "from importlib import import_module",
                              "from builtins import __import__ as load", "__import__('govee_h6870_control')"):
                with self.subTest(standalone=standalone, statement=statement), self.assertRaises(AssertionError):
                    self._check_bridge_bindings(statement, standalone=standalone)

    def test_bundle_includes_each_checkout_package_from_its_source(self) -> None:
        build = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
        packages = set()
        for root in wavefront.__path__:
            packages.update(_source_packages(Path(root)))
        # Some sources extend only a subpackage, such as the shared bridges.
        for package, directory in wavefront._workspace.SHARED_MODULES.items():
            packages.update(_source_packages(ROOT / directory, package))
        self.assertEqual(packages, set(build["packages"]))
        for module, directory in wavefront._workspace.PACKAGE_DIRS.items():
            with self.subTest(module=module):
                self.assertEqual(module, f"wavefront.{Path(directory).name}")
                spec = find_spec(module)
                self.assertIsNotNone(spec, module)
                self.assertIsNotNone(spec.origin, module)
                self.assertEqual(Path(spec.origin).resolve(), (ROOT / directory / "__init__.py").resolve())

    def test_checkout_uses_shared_modules_and_local_application_adapters(self) -> None:
        for module, path in (
            ("bridges.ddp", BRIDGES / "ddp.py"),
            ("bridges.ha_speech", PACKAGE / "bridges/ha_speech.py"),
            ("bridges._bindings", PACKAGE / "bridges/_bindings.py"),
            ("engine.runtime", ENGINE / "engine/runtime.py"),
            ("devices", ENGINE / "devices.py"),
            ("effects.calibration", ENGINE / "effects/calibration.py"),
            ("engine.server", PACKAGE / "engine/server.py"),
            ("_installation", PACKAGE / "_installation.py"),
        ):
            with self.subTest(module=module):
                spec = find_spec("wavefront." + module)
                self.assertIsNotNone(spec)
                self.assertIsNotNone(spec.origin)
                self.assertEqual(Path(spec.origin).resolve(), path.resolve())

    def test_only_application_adapters_shadow_shared_modules(self) -> None:
        from wavefront._workspace import SHARED_MODULES

        shadowed = set()
        for package, directory in SHARED_MODULES.items():
            for path in (ROOT / directory).glob("*.py"):
                if path.name == "__init__.py":
                    continue
                name = f"{package}.{path.stem}"
                spec = find_spec(name)
                self.assertIsNotNone(spec, name)
                self.assertIsNotNone(spec.origin, name)
                if Path(spec.origin).resolve() != path.resolve():
                    shadowed.add(name)
        self.assertEqual(shadowed, {
            "wavefront._installation", "wavefront.protocol", "wavefront.bridges._bindings",
        })

    def test_package_walk_stops_at_non_package_directories(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("engine", "engine/sub", "standalone/adapter"):
            (root / folder).mkdir(parents=True)
            (root / folder / "__init__.py").touch()
        self.assertEqual(_source_packages(root), {
            "wavefront", "wavefront.engine", "wavefront.engine.sub",
        })

    def test_workspace_licenses_match_repository(self) -> None:
        workspace = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["workspace"]
        for member in workspace["members"]:
            with self.subTest(member=member):
                self.assertEqual((ROOT / member / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())

    def test_checkout_lan_source_matches_dotenv_lookup(self) -> None:
        from wavefront.protocol import lan

        self.assertEqual(Path(lan.__file__).resolve().parent, ROOT / "packages/govee-h6870-control/src/protocol")

    def test_boundary_resolves_child_modules_even_when_aliased(self) -> None:
        self.assertIn("wavefront.engine._api", {_module_name(p) for p in _engine_sources()})
        for package, statement, expected in (
            ("engine", "from ..protocol import ble as radio", ("wavefront.protocol.ble", None)),
            ("engine", "from ..rendering import audio", ("wavefront.rendering.audio", None)),
            ("engine", "from ..engine import server", ("wavefront.engine.server", None)),
            ("engine", "from .. import bridges", ("wavefront.bridges", None)),
            ("engine", "from ..protocol import LED_COUNT as count", ("wavefront.protocol", "LED_COUNT")),
            ("bridges", "from . import ddp as receiver", ("wavefront.bridges.ddp", None)),
            ("bridges", "from . import ha_speech", ("wavefront.bridges.ha_speech", None)),
        ):
            with self.subTest(statement=statement):
                node = ast.parse(statement).body[0]
                self.assertEqual(_relative_import(f"wavefront.{package}", node, node.names[0].name), expected)

    def test_cli_ddp_reverses_custom_frames_without_mutating_the_source(self) -> None:
        from cli.ddp_bridge import StrandOutput

        client = Mock(spec=wavefront.GoveeLanClient)
        strand = StrandOutput("192.0.2.1", client, 0, led_count=3, reverse=True)
        original = ((10, 0, 0), (20, 0, 0), (30, 0, 0))
        frame = list(original)
        for source in (frame, frame, original):
            with self.subTest(source=type(source)):
                client.razer_colors.reset_mock()
                strand.write_frame(source)
                self.assertEqual(tuple(source), original)
                client.razer_colors.assert_called_once_with(source[::-1], gradient=False)

    def test_cli_ddp_maps_full_strands_and_preserves_raw_pixel_counts(self) -> None:
        from cli.ddp_bridge import H6870Bridge, StrandOutput

        full, short = Mock(spec=wavefront.GoveeLanClient), Mock(spec=wavefront.GoveeLanClient)
        bridge = H6870Bridge([
            StrandOutput("192.0.2.1", full, 0, reverse=True),
            StrandOutput("192.0.2.2", short, 250, led_count=3, reverse=True),
        ])
        bridge.framebuffer[:] = bytes(v for i in range(253) for v in (i, 0, 0))
        bridge.push_frame()
        expected = wavefront.map_250_to_243([(i, 0, 0) for i in reversed(range(250))])
        full.razer_colors.assert_called_once_with(expected)
        short.razer_colors.assert_called_once_with([(252, 0, 0), (251, 0, 0), (250, 0, 0)], gradient=False)

        bridge.strands[0].reverse = False
        bridge.push_frame(force=True)
        full.razer_colors.assert_called_with(wavefront.map_250_to_243([(i, 0, 0) for i in range(250)]))

    def test_top_level_point_type_loads_only_geometry_and_frames(self) -> None:
        check = dedent("""
            import sys
            from wavefront import Point3D
            from wavefront.rendering import geometry

            assert Point3D is geometry.Point3D
            for name in ("effects", "protocol", "rendering.spatial", "rendering.audio", "rendering.composer"):
                assert f"wavefront.{name}" not in sys.modules, name
        """)
        subprocess.run([sys.executable, "-B", "-S", "-c", check], cwd=ROOT, check=True)

    def test_renderer_is_independent_of_device_and_application(self) -> None:
        check = dedent("""
            import sys
            import wavefront as app
            state = app.AudioState()
            from wavefront.rendering import audio_features, geometry
            assert type(state) is audio_features.AudioState
            assert app.SPECTRUM_BINS == audio_features.SPECTRUM_BINS == len(state.spectrum)
            assert app.Point3D is geometry.Point3D
            for name in ("audio", "composer", "spatial"):
                assert f"wavefront.rendering.{name}" not in sys.modules, name

            from wavefront.rendering import VirtualOutput, composer, generate_cone_spiral, spatial
            for name in ("EffectPreset", "LayerSpec", "ModulatorSpec", "ComposedEffectRenderer", "SyntheticAudioGenerator"):
                assert getattr(app, name) is getattr(composer, name), name
            assert app.STREAM_EFFECTS is spatial.STREAM_EFFECTS
            assert "wavefront.rendering.audio" not in sys.modules
            from wavefront.rendering import audio
            for name in ("MusicEffectEngine", "DEFAULT_VISUALIZER", "MUSIC_VISUALIZERS"):
                assert getattr(app, name) is getattr(audio, name), name

            output = VirtualOutput(37)
            points = generate_cone_spiral(output.pixel_count)
            render = app.STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: [])
            output.write_frame(render(0.5))
            preset = app.EffectPreset.from_dict(composer.STARTER_TEMPLATES[0])
            sample = app.SyntheticAudioGenerator().sample("beat_120", 0.5)
            output.write_frame(app.ComposedEffectRenderer(preset).render(points, 0.5, audio=sample))
            music = app.MusicEffectEngine()
            output.write_frame(music.render(preset.name, sample, points, [], 0.5, custom_preset=preset))
            output.write_frame(music.render("Beat Scroll", sample, points, [], 0.6))
            output.write_frame(music.render("3D Singing Tree", sample, points, [], 0.7, speech_mode=True))
            for name in ("protocol", "effects", "devices", "outputs", "engine", "bridges", "server"):
                assert f"wavefront.{name}" not in sys.modules, name
        """)
        subprocess.run([sys.executable, "-B", "-S", "-c", check], cwd=ROOT, check=True)

    def test_renderer_preserves_bundled_defaults_and_legacy_exports(self) -> None:
        from wavefront import effects, protocol, rendering
        from wavefront.effects import audio as legacy_audio, composer as legacy_composer, spatial as legacy_spatial
        from wavefront.rendering import audio, audio_features, composer, spatial

        for module in (wavefront, effects, legacy_audio, legacy_composer, audio, composer):
            with self.subTest(module=module.__name__):
                self.assertIs(module.AudioState, audio_features.AudioState)
                self.assertIs(module.SPECTRUM_BINS, audio_features.SPECTRUM_BINS)
        for module in (effects, legacy_audio, legacy_composer, legacy_spatial):
            for name in module.__all__:
                with self.subTest(module=module.__name__, name=name):
                    getattr(module, name)

        self.assertEqual(list(rendering.PALETTES.items()), list(protocol.PALETTES.items()))
        self.assertIs(effects.STREAM_EFFECTS, spatial.STREAM_EFFECTS)
        for name in ("MusicEffectEngine", "MUSIC_VISUALIZERS", "DEFAULT_VISUALIZER"):
            self.assertIs(getattr(effects, name), getattr(audio, name))
        for name in ("EffectPreset", "ComposedEffectRenderer", "LayerSpec", "ModulatorSpec", "STARTER_TEMPLATES",
                     "GENERATOR_SCHEMA", "SyntheticAudioGenerator", "designer_schema_dict", "BLEND_MODES"):
            self.assertIs(getattr(effects, name), getattr(composer, name))
        points = effects.generate_cone_spiral()
        self.assertEqual(points, rendering.generate_cone_spiral(protocol.LED_COUNT))
        self.assertEqual(effects.export_xlights_xml(points), spatial.export_xlights_xml(points, "Govee H6870 Tree 3D"))
        self.assertIn('name="Tree 3D"', spatial.export_xlights_xml(points))

    def test_spatial_compatibility_exports(self) -> None:
        from wavefront import protocol, rendering
        from wavefront.effects import calibration, spatial as legacy
        from wavefront.rendering import geometry, spatial

        for owner, names in (
            (rendering, ("PALETTES", "RGB", "Point3D", "geometry")),
            (spatial, ("STREAM_EFFECTS", "EffectBuilder", "EffectRenderer", "clamp8", "compute_face_frame",
                       "density_scale", "lerp_palette", "render_3d_face", "scale_rgb")),
            (geometry, ("compose_unified_points", "normalize_yaw_deg", "rotate_points_z")),
            (protocol, ("LED_COUNT", "RAZER_COUNT", "razer_index_to_physical_250")),
            (calibration, ("triangulate_captures",)),
        ):
            for name in names:
                with self.subTest(name=name):
                    self.assertIn(name, legacy.__all__)
                    self.assertIs(getattr(legacy, name), getattr(owner, name))

        points = wavefront.generate_cone_spiral()
        self.assertEqual(points, geometry.generate_cone_spiral(protocol.LED_COUNT))
        self.assertEqual(wavefront.export_xlights_xml(points),
                         spatial.export_xlights_xml(points, "Govee H6870 Tree 3D"))

    def test_bridges_without_http_require_no_server_extras(self) -> None:
        check = dedent("""
            import asyncio
            import sys
            from pathlib import Path
            import tempfile
            from wavefront.bridges import BridgeServices, DdpArtnetReceiver
            from wavefront.engine import EngineConfig, EngineRuntime

            async def run(directory):
                config = EngineConfig(data_dir=Path(directory), auto_discover=False,
                                      ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False)
                async with EngineRuntime(config) as runtime:
                    for host in (runtime, runtime.manager):
                        async with BridgeServices(host, config).running():
                            assert "aiohttp" not in sys.modules
                            assert "wavefront.engine.server" not in sys.modules
                            assert "wavefront.server" not in sys.modules

            with tempfile.TemporaryDirectory() as tmp:
                asyncio.run(run(tmp))
        """)
        subprocess.run([sys.executable, "-B", "-S", "-c", check], cwd=ROOT, check=True)

    def test_engine_requires_no_server_or_bridge_imports(self) -> None:
        check = dedent("""
            import sys
            from wavefront.engine import EngineConfig, EngineRuntime
            for name in ("wavefront.engine.server", "wavefront.server", "wavefront.bridges", "wavefront.protocol.ble",
                         "aiohttp", "zeroconf", "aiosendspin", "homeassistant"):
                assert name not in sys.modules, name
        """)
        subprocess.run([sys.executable, "-B", "-S", "-c", check], cwd=ROOT, check=True)

    def test_direct_control_does_not_import_application(self) -> None:
        # Start fresh without site-packages, even if the test runner already loaded the server.
        check = dedent("""
            import sys
            import wavefront as app
            from wavefront import protocol
            from wavefront.scenes.catalog import SceneCatalog, build_scene_frames

            assert app.GoveeLanClient is protocol.GoveeLanClient
            assert app.SceneCatalog is SceneCatalog is protocol.SceneCatalog
            assert app.build_scene_frames is build_scene_frames is protocol.build_scene_frames
            assert len(SceneCatalog().scenes) == 161
            for name in ("engine", "effects", "rendering", "bridges", "server", "protocol.ble"):
                assert f"wavefront.{name}" not in sys.modules
            assert set(app.__all__) <= set(dir(app))
            for name in app.__all__:
                getattr(app, name)
        """)
        subprocess.run(
            [sys.executable, "-B", "-S", "-c", check],
            cwd=ROOT,
            check=True,
        )

    def test_scene_cli_uses_library_encoder(self) -> None:
        from cli import scenes

        args = [
            "scenes.py", "--ip", "192.0.2.1", "play", "20234",
            "--type5-mode", "keep-58", "--speed", "78", "--colors", "FF0000,640300",
        ]
        with (
            patch.object(sys, "argv", args),
            patch.object(scenes, "GoveeLanClient") as client,
            patch("time.sleep"),
            patch("builtins.print"),
        ):
            self.assertEqual(scenes.main(), 0)
        scene = wavefront.SceneCatalog().find("Christmas Stripe B")
        frames = wavefront.build_scene_frames(
            scene, speed=78, colors=[(255, 0, 0), (100, 3, 0)], type5_mode="keep-58"
        )
        client.return_value.__enter__.return_value.send_pt_real.assert_called_once_with(frames)

    def test_top_level_exports_and_py_typed(self) -> None:
        self.assertTrue((ROOT / "wavefront" / "py.typed").is_file())
        for sym in (
            "AudioState",
            "EngineConfig",
            "GoveeLanClient",
            "MusicEffectEngine",
            "PALETTES",
            "STREAM_EFFECTS",
            "SceneCatalog",
            "export_xlights_xml",
            "generate_cone_spiral",
            "map_250_to_243",
            "triangulate_captures",
        ):
            self.assertTrue(hasattr(wavefront, sym), f"Missing top-level export: {sym}")


class TestEngineConfigAndAtomicPersistence(unittest.TestCase):
    def test_data_directory_prefers_app_then_wavefront_then_existing_inventory(self) -> None:
        from wavefront.engine.runtime_config import default_data_dir

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch("wavefront.engine.runtime_config.Path", side_effect=lambda path: root / path.lstrip("/")):
            current = root / "tmp/wavefront_data"
            legacy = root / "tmp/h6870_data"
            legacy.mkdir(parents=True)
            self.assertEqual(default_data_dir(), current)
            for name in ("inventory.sqlite3", "devices.json", "wled_identity.json", "sendspin_identity"):
                with self.subTest(name=name):
                    (legacy / name).touch()
                    self.assertEqual(default_data_dir(), legacy)
                    (legacy / name).unlink()
            (legacy / "inventory.sqlite3").touch()
            current.mkdir()
            self.assertEqual(default_data_dir(), current)
            (root / "data").mkdir()
            self.assertEqual(default_data_dir(), root / "data")

    def test_wavefront_environment_takes_precedence_over_legacy_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = Path(tmp) / "options.json"
            options.write_text('{"api_port": 8201, "ddp_port": 0}')
            legacy = {
                "H6870_OPTIONS_FILE": str(options),
                "H6870_API_PORT": "8202",
                "H6870_IP": "192.0.2.1",
                "GOVEE_H6870_IP": "192.0.2.2",
            }
            cfg = parse_cli_args([], env=legacy)
            self.assertEqual((cfg.api_port, cfg.ddp_port), (8202, 0))
            self.assertEqual([d["ip"] for d in cfg.devices], ["192.0.2.1", "192.0.2.2"])
            env = dict(legacy, H6870_OPTIONS_FILE="missing", WAVEFRONT_OPTIONS_FILE=str(options),
                       WAVEFRONT_API_PORT="8203", WAVEFRONT_DATA_DIR=tmp, WAVEFRONT_IP="192.0.2.3")
            cfg = parse_cli_args([], env=env)
            self.assertEqual((cfg.api_port, cfg.ddp_port, cfg.data_dir), (8203, 0, Path(tmp)))
            self.assertEqual([d["ip"] for d in cfg.devices], ["192.0.2.3"])
            self.assertEqual(parse_cli_args(["--port", "8204"], env=env).api_port, 8204)
            self.assertEqual(parse_cli_args([], env=dict(env, WAVEFRONT_IP="")).devices, [])

    def test_precedence_defaults_file_env_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            opt_file = Path(tmp) / "options.json"
            opt_file.write_text(
                json.dumps(
                    {
                        "api_port": 8111,
                        "ddp_port": 4050,
                        "sendspin_enabled": False,
                        "wled_port": 8080,
                        "devices": [{"ip": "10.0.0.10", "name": "Tree A"}],
                    }
                ),
                encoding="utf-8",
            )
            env = {
                "H6870_API_PORT": "8222",
                "H6870_WLED_MDNS": "false",
                "H6870_IP": "10.0.0.11",
                "H6870_DATA_DIR": str(Path(tmp) / "env_data"),
            }
            cfg = parse_cli_args(
                [
                    "--config",
                    str(opt_file),
                    "--port",
                    "8333",
                    "--no-wled",
                    "--no-discover",
                    "--ip",
                    "10.0.0.12",
                    "--data-dir",
                    str(Path(tmp) / "cli_data"),
                ],
                env=env,
            )
            # CLI overrides env & file
            self.assertEqual(cfg.api_port, 8333)
            self.assertFalse(cfg.wled_enabled)
            self.assertFalse(cfg.auto_discover)
            self.assertEqual(cfg.data_dir, Path(tmp) / "cli_data")
            # Env overrides file
            self.assertFalse(cfg.wled_mdns)
            # File overrides defaults
            self.assertEqual(cfg.ddp_port, 4050)
            self.assertFalse(cfg.sendspin_enabled)
            self.assertEqual(cfg.wled_port, 8080)
            # Devices merged without duplicates from file + env + CLI
            ips = [d["ip"] for d in cfg.devices]
            self.assertEqual(ips, ["10.0.0.10", "10.0.0.11", "10.0.0.12"])

    def test_atomic_writes_leave_no_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_json = Path(tmp) / "nested" / "state.json"
            atomic_write_json(p_json, {"ok": True, "count": 250})
            self.assertEqual(json.loads(p_json.read_text(encoding="utf-8")), {"ok": True, "count": 250})

            p_txt = Path(tmp) / "nested" / "secret.key"
            atomic_write_text(p_txt, "abc123", encoding="ascii", mode=0o600)
            self.assertEqual(p_txt.read_text(encoding="ascii"), "abc123")

            leftovers = [f.name for f in p_json.parent.iterdir() if ".tmp." in f.name]
            self.assertEqual(leftovers, [])


class TestFrameArbiterAndDeviceArbitration(unittest.TestCase):
    def test_lease_identity_survives_renewal_but_not_expiry_release_or_clear(self):
        arb = FrameArbiter()
        self.assertTrue(arb.try_acquire("ddp", now=0, ttl_s=3))
        first = arb.active_lease_id("ddp", now=0)
        self.assertIsNotNone(first)
        self.assertTrue(arb.try_acquire("ddp", now=2, ttl_s=3))
        self.assertEqual(arb.active_lease_id("ddp", now=4), first)
        self.assertIsNone(arb.active_lease_id("ddp", now=5))
        for now in (5, 6, 7):
            self.assertTrue(arb.try_acquire("ddp", now=now))
            new = arb.active_lease_id("ddp", now=now)
            self.assertGreater(new, first)
            first = new
            if now == 5:
                arb.release("ddp", now=now)
            else:
                arb.clear()

    def test_only_winner_has_active_id_and_speech_downgrade_preserves_it(self):
        arb = FrameArbiter()
        arb.try_acquire("ddp", now=1)
        arb.try_acquire(FrameSource.music("sendspin", speech=True), now=1)
        self.assertIsNone(arb.active_lease_id("ddp", now=1))
        speech = arb.active_lease_id("sendspin", now=1)
        self.assertIsNotNone(speech)
        self.assertTrue(arb.downgrade_speech(FrameSource.music("sendspin"), now=2))
        self.assertEqual(arb.active_lease_id("sendspin", now=2), speech)
        self.assertIsNone(arb.active_lease_id("sendspin", now=3.5))

    def test_arbiter_priority_preemption_ttl_and_release(self) -> None:
        arb = FrameArbiter(SYNC_POLICIES["sendspin"])
        t = 100.0

        # WLED AudioSync can acquire when Sendspin is idle
        self.assertTrue(arb.can_accept("wled_audiosync", now=t))
        self.assertTrue(arb.try_acquire("wled_audiosync", ttl_s=2.0, now=t))
        self.assertEqual(arb.active_source(now=t), "wled_audiosync")

        # Sendspin (prio 20) preempts WLED AudioSync (prio 10) and blocks DDP (prio 12)
        self.assertTrue(arb.try_acquire("sendspin", ttl_s=2.0, now=t + 0.1))
        self.assertEqual(arb.active_source(now=t + 0.1), "sendspin")
        self.assertFalse(arb.can_accept("wled_audiosync", now=t + 0.2))
        self.assertFalse(arb.try_acquire("wled_audiosync", ttl_s=2.0, now=t + 0.2))
        self.assertFalse(arb.try_acquire("ddp", ttl_s=2.0, now=t + 0.2))

        # Releasing Sendspin immediately yields back to WLED AudioSync (still within TTL)
        self.assertFalse(arb.release("sendspin", now=t + 0.5))
        self.assertEqual(arb.active_source(now=t + 0.5), "wled_audiosync")

        # Releasing WLED leaves no active lease -> returns True (restore prior state)
        self.assertTrue(arb.release("wled_audiosync", now=t + 0.6))
        self.assertIsNone(arb.active_source(now=t + 0.6))

        # TTL expiration clears stale Sendspin lease automatically
        self.assertTrue(arb.try_acquire("sendspin", ttl_s=1.0, now=t + 1.0))
        self.assertFalse(arb.try_acquire("ddp", ttl_s=1.0, now=t + 1.5))
        self.assertTrue(arb.try_acquire("ddp", ttl_s=1.0, now=t + 2.1))
        self.assertEqual(arb.active_source(now=t + 2.1), "ddp")

    def test_arbiter_policy_switch_and_custom_bridge(self) -> None:
        arb = FrameArbiter(SYNC_POLICIES["wled_ddp"])
        t = 50.0
        # Sendspin denied in wled_ddp mode
        self.assertFalse(arb.try_acquire("sendspin", ttl_s=2.0, now=t))
        # WLED AudioSync allowed; DDP (prio 15) preempts WLED AudioSync (prio 10)
        self.assertTrue(arb.try_acquire("wled_audiosync", ttl_s=2.0, now=t))
        self.assertTrue(arb.try_acquire("ddp", ttl_s=2.0, now=t + 0.1))
        self.assertEqual(arb.active_source(now=t + 0.1), "ddp")
        # Custom third-party bridge with higher priority works without modifying arbiter policies
        self.assertTrue(arb.try_acquire("local_mic", ttl_s=2.0, now=t + 0.2, custom_priority=25))
        self.assertEqual(arb.active_source(now=t + 0.2), "local_mic")
        # Switching to off revokes everything
        self.assertTrue(arb.set_policy(SYNC_POLICIES["off"], now=t + 0.3))
        self.assertFalse(arb.try_acquire("local_mic", ttl_s=2.0, now=t + 0.4, custom_priority=25))
        self.assertFalse(arb.try_acquire("ddp", ttl_s=2.0, now=t + 0.4))

    def test_device_manager_decoupled_arbitration_and_generic_broadcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch("wavefront.engine.builtin_drivers.GoveeLanClient") as mock_cls:
            mock_inst = mock_cls.return_value
            mock_inst.get_status.return_value = {"onOff": 1, "brightness": 80, "color": {"r": 255, "g": 100, "b": 40}}

            cfg = EngineConfig(auto_discover=False, devices=[{"ip": "127.0.0.1", "name": "Test"}], data_dir=Path(tmp))
            mgr = DeviceManager(cfg.to_dict(), cfg.data_dir)
            mgr.initialize_devices()
            dev = mgr.ordered_devices()[0]
            leds = [(10, 20, 30)] * 250

            # Start in solid color; Sendspin takes over and blocks WLED AudioSync
            dev.apply_command({"rgb": [255, 0, 0]})
            dev.push_music_frame(leds, source="sendspin")
            self.assertEqual(dev.mode, "music")
            self.assertTrue(dev.effect.startswith("Music:"))

            dev.push_music_frame(leds, source="wled_audiosync")
            self.assertTrue(dev.effect.startswith("Music:"))  # Sendspin kept priority

            # Releasing WLED does NOT interrupt Sendspin
            mgr.release_source("wled_audiosync")
            self.assertEqual(dev.mode, "music")

            # Releasing Sendspin restores solid color
            mgr.release_source("sendspin")
            self.assertEqual(dev.mode, "color")

            # Switching to wled_ddp blocks Sendspin and allows WLED AudioSync
            dev.apply_command({"sync_source": "wled_ddp"})
            dev.push_music_frame(leds, source="sendspin")
            self.assertEqual(dev.mode, "color")
            dev.push_music_frame(leds, source="wled_audiosync")
            self.assertEqual(dev.mode, "music")
            self.assertTrue(dev.effect.startswith("WLED Sync:"))

            # Generic broadcast fan-out delivers custom bridge events to WS subscribers
            async def _check_pubsub() -> dict:
                mgr.attach_loop(asyncio.get_running_loop())
                q = mgr.subscribe()
                mgr.broadcast("custom_bridge_status", {"custom": {"active": True}})
                ev = await asyncio.wait_for(q.get(), timeout=1.0)
                mgr.unsubscribe(q)
                return ev

            ev = asyncio.run(_check_pubsub())
            self.assertEqual(ev, {"type": "custom_bridge_status", "custom": {"active": True}})
            mgr.close_all()


if __name__ == "__main__":
    unittest.main()
