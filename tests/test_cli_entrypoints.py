"""The checkout tools must work without an installed application or devices."""

from importlib.util import find_spec
from pathlib import Path
from runpy import run_module
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TOOLS = ROOT / "apps" / "cli"


class TestCheckoutTools(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def invoke(self, script, *args):
        return subprocess.run(
            [sys.executable, "-IBS", script, *args], cwd=self.work,
            capture_output=True, text=True, timeout=10,
        )

    def test_script_paths_and_imports_share_the_same_tools(self):
        for tool in (
            "animations", "ble", "ddp_bridge", "ddp_test_sender", "mapper_server",
            "probes/deep_probe", "probes/probe_ble", "probes/probe_lan", "scenes", "tree_3d",
        ):
            with self.subTest(tool=tool):
                path = TOOLS / f"{tool}.py"
                spec = find_spec("cli." + tool.replace("/", "."))
                self.assertEqual(Path(spec.origin).resolve(), path)
                current = self.invoke(path, "--help")
                legacy = self.invoke(ROOT / "cli" / f"{tool}.py", "--help")
                self.assertEqual(legacy.returncode, current.returncode)
                self.assertEqual(legacy.stdout, current.stdout)
                self.assertEqual(legacy.stderr, current.stderr)
                if tool in ("ble", "probes/probe_ble"):
                    self.assertEqual(current.returncode, 1)
                    self.assertIn("bleak", current.stderr)
                    self.assertNotIn("Traceback", current.stderr)
                else:
                    self.assertEqual(current.returncode, 0, current.stderr)
                    self.assertIn("--help", current.stdout)

    def test_scene_list_works_by_module_and_script(self):
        args = ["list", "--search", "Christmas Stripe B"]
        listing = self.invoke(TOOLS / "scenes.py", *args)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn("code=20234", listing.stdout)
        self.assertEqual(subprocess.check_output(
            [sys.executable, "-EBS", "-m", "cli.scenes", *args], cwd=ROOT, text=True,
        ), listing.stdout)

    def test_mapper_and_exporter_preserve_the_original_data_paths(self):
        from cli import mapper_server, tree_3d

        self.assertEqual(mapper_server.CAPTURES_FILE, ROOT / "cli/captures_2d.json")
        self.assertEqual(mapper_server.MAP_OUT, ROOT / "cli/tree_map_3d.json")
        self.assertEqual(mapper_server.XMODEL_OUT, ROOT / "exports/Govee_H6870_Tree_3D.xmodel")
        self.assertEqual(tree_3d.DEFAULT_MAP_PATH, mapper_server.MAP_OUT)
        self.assertEqual(tree_3d.DEFAULT_XMODEL_PATH, mapper_server.XMODEL_OUT)
        result = self.invoke(ROOT / "cli/tree_3d.py", "--map", "absent.json", "export-xlights",
                             "--out", "test model.xmodel")
        self.assertEqual(result.returncode, 0, result.stderr)
        model = ElementTree.parse(self.work / "test model.xmodel").getroot()
        self.assertEqual(model.tag, "custommodel")
        self.assertTrue(model.get("CustomModel"))


class TestBluetoothProbe(unittest.IsolatedAsyncioTestCase):
    async def test_probe_uses_the_bundled_frame_encoder(self):
        from govee_h6870.protocol import build_ble_frame

        bleak = MagicMock()
        client = bleak.BleakClient.return_value.__aenter__.return_value
        client.services = MagicMock()
        client.services.get_characteristic.return_value = None
        with patch.dict(sys.modules, bleak=bleak), patch("builtins.print"):
            probe = run_module("cli.probes.probe_ble")
            await probe["cmd_write"]("mock", ["3301"], 0)
        client.write_gatt_char.assert_awaited_once_with(
            probe["GOVEE_WRITE_UUID"], build_ble_frame(bytes.fromhex("3301")), response=False,
        )
