"""Offline control tests for both the checkout and the installed standalone wheel."""

import base64
from importlib import import_module
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if find_spec("govee_h6870") is None:
    import govee_h6870_control as control
else:
    from govee_h6870 import protocol as control


class TestControlExports(unittest.TestCase):
    def test_lazy_exports(self):
        self.assertLessEqual(set(control.__all__), set(dir(control)))
        for name in control.__all__:
            with self.subTest(name=name):
                getattr(control, name)
        with self.assertRaises(AttributeError):
            getattr(control, "nonexistent")


class TestScenes(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = control.SceneCatalog()

    def test_catalog_and_checksums(self) -> None:
        self.assertEqual(len(self.catalog.scenes), 161)
        for name in ("Twinkle", "Classic Christmas", "Christmas Stripe B"):
            self.assertIsNotNone(self.catalog.find(name))
        for scene in self.catalog.scenes:
            with self.subTest(scene=scene["label"]):
                frames = control.build_scene_frames(scene)
                self.assertEqual(frames[-1][:3], bytes.fromhex("33 05 04"))
                self.assertEqual(int.from_bytes(frames[-1][3:5], "little"), scene["code"])
                for frame in frames:
                    self.assertEqual(len(frame), 20)
                    self.assertEqual(control.xor_checksum(frame[:19]), frame[19])

    def test_builtin_palettes_are_read_only_and_usable_as_scene_colors(self):
        colors = control.PALETTES["Aurora"]
        with self.assertRaises(TypeError):
            control.PALETTES["New"] = colors
        with self.assertRaises(TypeError):
            colors[0] = (1, 2, 3)
        scene = self.catalog.find("Christmas Stripe B")
        self.assertEqual(control.build_scene_frames(scene, colors=colors),
                         control.build_scene_frames(scene, colors=list(colors)))

    def test_type5_custom_palette_and_speed_mutation(self) -> None:
        scene = self.catalog.find("Christmas Stripe B")
        frames = control.build_scene_frames(scene, speed=78, colors=[(255, 0, 0), (100, 3, 0)])
        # Reference bytes captured from the original CLI before unifying the encoders.
        self.assertEqual([frame.hex() for frame in frames], [
            "a3000102580e000107014e00000002ff00006426",
            "a3ff03000000000000000000000000000000005f",
            "3305040a4f000000000000000000000000000077",
        ])
        longer = control.build_scene_frames(scene, speed=50, colors=[(0, 128, 255), (255, 0, 192), (255, 255, 255)])
        self.assertEqual(longer[0][5:7], bytes.fromhex("11 00"))
        self.assertEqual(longer[0][10], 50)
        self.assertEqual(longer[0][14], 3)

    def test_framing_overrides(self) -> None:
        scene = self.catalog.find("Christmas Stripe B")
        for mode, prefix in (
            ("strip-58", "58 0e"), ("strip-04", "04 0e"),
            ("keep-raw", "49 0e"), ("keep-58", "58 49"),
        ):
            first = control.build_scene_frames(scene, type5_mode=mode)[0]
            self.assertEqual(first[4:6], bytes.fromhex(prefix))
        with self.assertRaises(ValueError):
            control.build_scene_frames(scene, type5_mode="unknown")
        forest = self.catalog.find("Forest")
        self.assertEqual(control.build_scene_frames(forest)[0][4], 2)
        self.assertEqual(control.build_scene_frames(forest, type2_header=0)[0][4], 0)


class TestStrandControl(unittest.TestCase):
    def _checkout(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        project = root / "packages" / "govee-h6870-control"
        source = project / "src" / "protocol" / "lan.py"
        source.parent.mkdir(parents=True)
        for folder in (root, project):
            (folder / "pyproject.toml").touch()
        return root, source

    def test_checkout_dotenv_from_outside_repo_and_local_override(self):
        lan = import_module(f"{control.__name__}.lan")
        root, source = self._checkout()
        cwd = root / "elsewhere"
        cwd.mkdir()
        (root / ".env").write_text("TEST_IP=192.0.2.1\n")
        with (
            patch.object(lan, "__file__", str(source)),
            patch.object(Path, "cwd", return_value=cwd),
            patch.dict(lan.os.environ, {}, clear=True),
            patch.object(lan, "discover", side_effect=AssertionError("unexpected discovery")),
        ):
            self.assertEqual(control.resolve_device_ip(env_var="TEST_IP"), "192.0.2.1")
            (cwd / ".env").write_text("TEST_IP=192.0.2.2\n")
            self.assertEqual(control.resolve_device_ip(env_var="TEST_IP"), "192.0.2.2")

    def test_checkout_dotenv_is_read_only_once_for_an_absent_key(self):
        lan = import_module(f"{control.__name__}.lan")
        root, source = self._checkout()
        (root / ".env").touch()
        with (
            patch.object(lan, "__file__", str(source)),
            patch.object(Path, "cwd", return_value=root),
            patch.object(Path, "read_text", return_value="OTHER_KEY=1") as read,
        ):
            self.assertEqual(lan._read_dotenv_var("TEST_IP"), "")
            read.assert_called_once()

    def test_installed_control_does_not_read_unrelated_parent_dotenv(self):
        lan = import_module(f"{control.__name__}.lan")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        venv = root / "work" / "venv"
        site = venv / "site-packages"
        # Both layouts must look like projects except for the checkout path itself.
        for name, project, parent in (
            ("govee_h6870_control", venv, root),
            ("govee_h6870/protocol", site, root / "work"),
        ):
            source = site / name / "lan.py"
            source.parent.mkdir(parents=True)
            (project / "pyproject.toml").touch()
            (parent / "pyproject.toml").touch()
            (parent / ".env").write_text("TEST_IP=192.0.2.3\n")
            with (
                self.subTest(name=name),
                patch.object(lan, "__file__", str(source)),
                patch.object(Path, "cwd", return_value=site),
            ):
                self.assertEqual(lan._read_dotenv_var("TEST_IP"), "")

    def test_mapping_covers_each_physical_led_once(self) -> None:
        frame = [(i, 0, 249 - i) for i in range(control.LED_COUNT)]
        pixels = control.map_250_to_243(frame)
        self.assertEqual(len(pixels), control.RAZER_COUNT)
        indices = []
        for i, pixel in enumerate(pixels):
            group = control.razer_index_to_physical_250(i)
            indices.extend(group)
            expected = tuple(sum(frame[j][k] for j in group) // len(group) for k in range(3))
            self.assertEqual(pixel, expected)
        self.assertEqual(indices, list(range(250)))
        for i in (-1, 243):
            with self.assertRaises(ValueError):
                control.razer_index_to_physical_250(i)

    @patch("socket.socket")
    def test_udp_stream_packet(self, socket) -> None:
        colors = control.map_250_to_243([(1, 2, 3)] * 250)
        with control.GoveeLanClient("192.0.2.1") as client:
            client.razer_colors(colors)
        data, address = socket.return_value.sendto.call_args.args
        self.assertEqual(address, ("192.0.2.1", 4003))
        message = json.loads(data)["msg"]
        self.assertEqual(message["cmd"], "razer")
        packet = base64.b64decode(message["data"]["pt"])
        self.assertEqual(packet[:6], bytes.fromhex("bb 02 db b0 00 f3"))
        self.assertEqual(packet[6:-1], bytes([1, 2, 3]) * 243)
        self.assertEqual(control.xor_checksum(packet), 0)
        socket.return_value.close.assert_called_once()
