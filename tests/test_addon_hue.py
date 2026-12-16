"""Exercise the app entry point both from source and inside the installed image."""

from importlib.util import find_spec
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.engine.inventory import InventoryStore, read_inventory
from govee_h6870.hue_control import Pairing
from govee_h6870.server import KEY_RUNTIME

ENTRY = Path(os.environ.get("TEST_ADDON_RUN", Path(__file__).resolve().parents[1] / "addon_wavefront/run.py"))
entrypoint = runpy.run_path(str(ENTRY))
hue_environment = entrypoint["hue_environment"]
import_installation = entrypoint["import_installation"]
KEY = Pairing("192.0.2.4", "0" * 64, "private-user", "ab" * 16)
AREA = str(UUID(int=1))


class TestMoveInstallation(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = base / "new"
        self.backup = base / "offline"
        self.data.mkdir()
        self.backup.mkdir()
        (self.data / "options.json").write_text("new")
        (self.backup / "options.json").write_text("old")
        InventoryStore(self.backup).save(devices=[{"device_id": "tree"}])
        KEY.save(self.backup / "hue" / "hue-pairing.json")
        (self.backup / "sendspin_identity").write_text("original")

    def test_migrate_once_and_keep_supervisor_options(self):
        import_installation(self.data, self.backup)
        self.assertEqual(read_inventory(self.data), read_inventory(self.backup))
        self.assertEqual(Pairing.load(self.data / "hue" / "hue-pairing.json"), KEY)
        self.assertEqual((self.data / "options.json").read_text(), "new")
        self.assertEqual((self.data / "sendspin_identity").read_text(), "original")
        (self.data / "sendspin_identity").write_text("changed")
        import_installation(self.data, self.backup)
        self.assertEqual((self.data / "sendspin_identity").read_text(), "changed")

    def test_unsafe_or_corrupt_backup_stays_out_of_data(self):
        link = self.backup / "hue" / "link"
        link.symlink_to(self.data)
        with self.assertRaises(SystemExit):
            import_installation(self.data, self.backup)
        link.unlink()
        (self.backup / "inventory.sqlite3").write_bytes(b"corrupt")
        with self.assertRaises(SystemExit):
            import_installation(self.data, self.backup)
        self.assertEqual(list(self.data.iterdir()), [self.data / "options.json"])

    def test_abort_on_partial_destination_or_interrupted_copy(self):
        (self.data / "sendspin_identity").write_text("existing")
        with self.assertRaises(SystemExit):
            import_installation(self.data, self.backup)
        InventoryStore(self.data).load()
        (self.data / ".wavefront-importing").touch()
        with self.assertRaises(SystemExit):
            import_installation(self.data, self.backup)

    def test_import_legacy_json_and_reject_invalid_pairing_before_copy(self):
        (self.backup / "inventory.sqlite3").unlink()
        devices = self.backup / "devices.json"
        devices.write_text("[]")
        pairing = self.backup / "hue" / "hue-pairing.json"
        pairing.write_text("invalid")
        with self.assertRaises(SystemExit):
            import_installation(self.data, self.backup)
        self.assertFalse((self.data / "devices.json").exists())
        pairing.unlink()
        KEY.save(pairing)
        import_installation(self.data, self.backup)
        self.assertEqual((self.data / "devices.json").read_bytes(), devices.read_bytes())
        self.assertEqual((self.data / "sendspin_identity").stat().st_mode & 0o077, 0)


class TestAddonHue(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.private = self.data / "hue"
        self.incoming = self.data / ".hue-provision"

    def seed(self, folder, area=AREA):
        KEY.save(folder / "hue-pairing.json")
        (folder / "area-id").write_text(area + "\n")

    def test_fresh_install_and_one_time_import(self):
        self.assertEqual(hue_environment(self.data, self.incoming), {})
        self.assertFalse(self.private.exists())
        KEY.save(self.incoming / "hue-pairing.json")
        env = hue_environment(self.data, self.incoming)
        key = self.private / "hue-pairing.json"
        self.assertEqual(env, {"WAVEFRONT_HUE_PAIRING_FILE": str(key)})
        self.assertEqual(Pairing.load(key), KEY)
        self.assertEqual(key.stat().st_mode & 0o077, 0)
        self.assertEqual(self.private.stat().st_mode & 0o077, 0)
        (self.incoming / "area-id").write_text(str(UUID(int=2)))
        self.assertEqual(hue_environment(self.data, self.incoming), env)
        self.assertEqual(hue_environment(self.data, self.data / "absent"), env)

    def test_invalid_incoming_data_is_retryable_and_redacted(self):
        KEY.save(self.incoming / "hue-pairing.json")
        (self.incoming / "light-ids").write_text(KEY.clientkey + "-invalid")
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(hue_environment(self.data, self.incoming), {})
        self.assertNotIn(KEY.clientkey, str(logs.output))
        self.assertFalse(self.private.exists())
        (self.incoming / "light-ids").write_text(AREA)
        with patch.object(Pairing, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            hue_environment(self.data, self.incoming)
        self.assertEqual(list(self.data.iterdir()), [self.incoming])
        self.assertEqual(hue_environment(self.data, self.incoming)["WAVEFRONT_HUE_LIGHT_IDS"], AREA)

    def test_light_selection_import_does_not_require_an_area(self):
        lights = [str(UUID(int=i)) for i in (2, 3)]
        KEY.save(self.incoming / "hue-pairing.json")
        (self.incoming / "light-ids").write_text("\n".join(lights) + "\n")
        expected = {"WAVEFRONT_HUE_PAIRING_FILE": str(self.private / "hue-pairing.json"),
                    "WAVEFRONT_HUE_LIGHT_IDS": ",".join(lights)}
        self.assertEqual(hue_environment(self.data, self.incoming), expected)
        self.assertFalse((self.private / "area-id").exists())
        self.assertEqual(hue_environment(self.data, self.data / "absent"), expected)

    def test_ambiguous_or_invalid_light_selection_is_never_imported(self):
        self.seed(self.incoming)
        path = self.incoming / "light-ids"
        path.write_text(str(UUID(int=5)))
        with self.assertLogs(level="WARNING"):
            self.assertEqual(hue_environment(self.data, self.incoming), {})
        (self.incoming / "area-id").unlink()
        for invalid in ("", "invalid", AREA + "," + AREA):
            path.write_text(invalid)
            with self.assertLogs(level="WARNING"):
                self.assertEqual(hue_environment(self.data, self.incoming), {})
        path.unlink()
        path.symlink_to(self.data / "missing")
        with self.assertLogs(level="WARNING"):
            self.assertEqual(hue_environment(self.data, self.incoming), {})
        self.assertFalse(self.private.exists())

    def test_damaged_private_setup_never_falls_back_to_another_bridge(self):
        self.seed(self.private)
        (self.private / "hue-pairing.json").write_text("broken")
        self.seed(self.incoming, str(UUID(int=2)))
        with self.assertRaisesRegex(SystemExit, "Invalid saved Hue"):
            hue_environment(self.data, self.incoming)
        self.assertEqual((self.private / "hue-pairing.json").read_text(), "broken")

    def test_missing_invalid_and_linked_pairing_files_are_ignored(self):
        self.incoming.mkdir()
        (self.incoming / "area-id").write_text(AREA)
        key = self.incoming / "hue-pairing.json"
        for kind in ("missing", "malformed", "linked"):
            with self.subTest(kind=kind), self.assertLogs(level="WARNING"):
                if kind == "malformed":
                    key.write_text("invalid")
                elif kind == "linked":
                    key.unlink()
                    KEY.save(self.data / "other.json")
                    key.symlink_to(self.data / "other.json")
                self.assertEqual(hue_environment(self.data, self.incoming), {})
                self.assertFalse(self.private.exists())

    @unittest.skipUnless(find_spec("hue_entertainment"), "requires the Hue streaming extra")
    async def test_app_upgrade_keeps_pairing_without_registering_old_area(self):
        self.seed(self.private)
        env = {"H6870_DATA_DIR": str(self.data), "H6870_OPTIONS_FILE": str(self.data / "options.json")}
        args = ["run.py", "--no-discover", "--no-sendspin", "--no-wled", "--ddp-port", "0", "--artnet-port", "0"]
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", args), patch("aiohttp.web.run_app") as run:
            runpy.run_path(str(ENTRY), run_name="__main__")
            self.assertNotIn("H6870_HUE_AREA_ID", os.environ)
        app, = run.call_args.args
        async with TestClient(TestServer(app)) as client:
            self.assertEqual({d.name for d in app[KEY_RUNTIME].drivers}, {"h6870", "virtual", "hue_light"})
            info = await (await client.get("/api/info")).text()
            for private in (KEY.username, KEY.clientkey, KEY.host, str(self.private)):
                self.assertNotIn(private, info)


if __name__ == "__main__":
    unittest.main()
