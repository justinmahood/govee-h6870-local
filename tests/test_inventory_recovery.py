"""Restart a real engine after process death, including the gap between catalog writes."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime, LayoutConflictError
from govee_h6870.engine import inventory
from govee_h6870.engine.inventory import InventoryStore, read_inventory
from govee_h6870.engine.inventory_export import export_inventory


# os._exit skips close, context managers and the normal exception rollback.
_CRASH = """
import os
from pathlib import Path
import sys
from govee_h6870.engine import DeviceManager, inventory

directory, phase = sys.argv[1:]
manager = DeviceManager({"auto_discover": False}, Path(directory))
replace = inventory._replace

def stop_after_write(db, kind, rows):
    replace(db, kind, rows)
    if kind == phase:
        assert db.in_transaction
        os._exit(86)

if phase == "spaces":
    inventory._replace = stop_after_write
manager.initialize_devices()
inventory._replace = stop_after_write
manager.remove_device("upper")
raise AssertionError("Did not interrupt the transaction")
"""


class TestInventoryRecovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = EngineConfig(data_dir=self.root, auto_discover=False)
        self.devices = [dict(driver="virtual", device_id=k, pixel_count=4) for k in ("lower", "upper", "star")]
        self.tree = dict(id="pine", name="Pine", device_ids=["upper", "lower"], arrangement="side_by_side",
                         offsets={"upper": [1, 0, 0], "lower": [-1, 0, 0]}, state={"brightness": 43})
        self.solo = dict(self.tree, id="solo", name="Solo", device_ids=["upper"], offsets={})
        self.space = dict(id="b" * 32, name="Show", display_ids=["display:pine", "device:star"],
                          placements={"display:pine": {"position": [2, 1, 0], "rotation": [0, 0, 90]}})
        self.sources = {
            "devices.json": self.devices,
            "displays.json": {"version": 2, "assemblies": [self.tree, self.solo], "displays": []},
            "spaces.json": {"version": 1, "spaces": [self.space]},
        }
        for name, value in self.sources.items():
            (self.root / name).write_text(json.dumps(value))

    def crash(self, phase):
        child = subprocess.run([sys.executable, "-c", _CRASH, str(self.root), phase],
                               capture_output=True, text=True, timeout=15)
        self.assertEqual(child.returncode, 86, child.stderr)
        for name, value in self.sources.items():
            self.assertEqual((self.root / name).read_text(), json.dumps(value))

    async def test_process_exit_during_import_and_removal(self):
        self.crash("spaces")
        self.assertFalse((self.root / inventory.DATABASE).exists())
        async with EngineRuntime(self.config) as runtime:
            expected = read_inventory(self.root)
            plan = await runtime.compile_space(self.space["id"])
            music = await runtime.music_catalog()
        for phase in ("devices", "displays"):
            self.crash(phase)
            async with EngineRuntime(self.config) as runtime:
                self.assertEqual(read_inventory(self.root), expected)
                self.assertEqual(list(runtime.devices), ["lower", "upper", "star"])
                for row in (self.tree, self.solo):
                    state = await runtime.display_target("display:" + row["id"]).snapshot()
                    self.assertEqual(state["member_ids"], row["device_ids"])
                    self.assertEqual(state["offsets"], row["offsets"])
                self.assertEqual((await runtime.compile_space(self.space["id"])).points, plan.points)
                self.assertEqual((await runtime.music_catalog())["targets"], music["targets"])

        async with EngineRuntime(self.config) as runtime:
            await runtime.devices["upper"].remove()
        async with EngineRuntime(self.config) as runtime:
            self.assertEqual(list(runtime.devices), ["lower", "star"])
            self.assertNotIn("display:solo", runtime.live_displays)
            tree = await runtime.display_target("display:pine").snapshot()
            self.assertEqual(tree["member_ids"], ["lower"])
            self.assertEqual(tree["offsets"], {"lower": [-1, 0, 0]})
            self.assertEqual(read_inventory(self.root).spaces, expected.spaces)
            self.assertEqual(len((await runtime.compile_space(self.space["id"])).points), 8)

    async def test_export_round_trip_preserves_missing_bindings_and_music_destinations(self):
        async with EngineRuntime(self.config) as runtime:
            catalog = await runtime.display_catalog()
            upper = catalog["devices"][1]["outputs"]
            row = dict(name="Arc", kind="strip", outputs=upper[::-1], points=[[x, 0, 1] for x in range(4)])
            saved = await runtime.save_display(row, revision=catalog["revision"])
            await runtime.display_target(saved["display_id"]).command({"brightness": 56})
            await runtime.devices["upper"].remove()
            old = await runtime.music_catalog()
            destination = self.root / "portable"
            export_inventory(self.root, destination)
        with self.assertRaises(FileExistsError):
            export_inventory(self.root, destination)
        config = EngineConfig(data_dir=destination, auto_discover=False)
        async with EngineRuntime(config) as runtime:
            self.assertEqual(read_inventory(destination), read_inventory(self.root))
            self.assertEqual((await runtime.music_catalog())["targets"], old["targets"])
            arc = (await runtime.display_catalog())["displays"][-1]
            self.assertEqual(arc["outputs"], upper[::-1])
            self.assertEqual(arc["missing"], [0, 1, 2, 3])
            await runtime.add_device(self.devices[1])
            handle = runtime.display_target(saved["display_id"])
            self.assertEqual((await handle.snapshot())["brightness"], 56)

    async def test_failed_export_does_not_publish_an_incomplete_directory(self):
        async with EngineRuntime(self.config):
            destination = self.root / "incomplete"
            with (patch("govee_h6870.engine.inventory_export.atomic_write_json", side_effect=[None, OSError("full")]),
                  self.assertRaisesRegex(OSError, "full")):
                export_inventory(self.root, destination)
            self.assertFalse(destination.exists())
            export_inventory(self.root, destination)
            self.assertEqual(json.loads((destination / "spaces.json").read_text())["spaces"],
                             read_inventory(self.root).spaces)

    async def test_edit_race_and_playback_do_not_use_sqlite_for_frames(self):
        async with EngineRuntime(self.config) as runtime:
            plan = await runtime.compile_display("device:star")
            session = await runtime.start_display("device:star", revision=plan.revision)
            revision = (await runtime.space_catalog())["revision"]
            with patch.object(inventory, "_transaction", wraps=inventory._transaction) as transactions:
                results = await asyncio.gather(*(
                    runtime.save_space({"name": name, "display_ids": self.space["display_ids"]},
                                       space_id=self.space["id"], revision=revision)
                    for name in ("Morning", "Evening")
                ), return_exceptions=True)
                self.assertEqual(sum(isinstance(r, LayoutConflictError) for r in results), 1)
                winner, = [r for r in results if isinstance(r, dict)]
                self.assertEqual((await runtime.space_catalog())["spaces"], winner["spaces"])
                await runtime.compile_space(self.space["id"])
                await runtime.music_catalog()
                async with asyncio.timeout(4):
                    while (await runtime.playback_status()).get("frames", {}).get("star", 0) < 4:
                        await asyncio.sleep(.01)
                self.assertEqual(transactions.call_count, 1)
            self.assertEqual(read_inventory(self.root).spaces[0]["name"], winner["spaces"][0]["name"])
            await runtime.stop_playback(session["session_id"])

    def test_racing_first_imports_publish_one_snapshot(self):
        barrier = threading.Barrier(2)

        def open_store(name):
            def initial():
                barrier.wait(timeout=5)
                return inventory.Inventory(devices=[{"device_id": name}])
            return InventoryStore(self.root).load(initial)

        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(open_store, ("first", "second"))
        self.assertEqual(first, second)
        self.assertEqual(read_inventory(self.root), first)

    async def test_export_succeeds_from_readonly_directory(self):
        async with EngineRuntime(self.config):
            expected = read_inventory(self.root)
        db_path = self.root / inventory.DATABASE
        self.addCleanup(os.chmod, db_path, 0o600)
        self.addCleanup(os.chmod, self.root, 0o700)
        os.chmod(db_path, 0o400)
        os.chmod(self.root, 0o500)

        export_parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        destination = export_parent / "exported"
        export_inventory(self.root, destination)

        self.assertEqual(json.loads((destination / "devices.json").read_text()), expected.devices)
        self.assertEqual(json.loads((destination / "spaces.json").read_text())["spaces"], expected.spaces)
        self.assertEqual(json.loads((destination / "displays.json").read_text())["assemblies"], expected.displays)

    async def test_export_with_hot_rollback_journal_does_not_mutate_source(self):
        async with EngineRuntime(self.config):
            expected = read_inventory(self.root)
        db_path = self.root / inventory.DATABASE
        journal = self.root / f"{inventory.DATABASE}-journal"
        crash_script = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size = 1")
db.execute("BEGIN IMMEDIATE")
for i in range(10):
    db.execute(
        "INSERT INTO records(kind, id, position, data) VALUES (?, ?, ?, ?)",
        ("devices", f"uncommitted_{i}", 10 + i, '{"pad":"' + "x" * 5000 + '"}'),
    )
os._exit(86)
"""
        child = subprocess.run([sys.executable, "-c", crash_script, str(db_path)],
                               capture_output=True, text=True, timeout=15)
        self.assertEqual(child.returncode, 86, child.stderr)
        self.assertTrue(journal.exists())
        journal_bytes = journal.read_bytes()
        db_bytes = db_path.read_bytes()
        self.assertEqual(journal_bytes[:8], bytes.fromhex("d9d505f920a163d7"))

        export_parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        destination = export_parent / "exported"
        with self.assertRaisesRegex(OSError, "inventory.sqlite3"):
            export_inventory(self.root, destination)

        self.assertFalse(destination.exists())
        self.assertTrue(journal.exists())
        self.assertEqual(journal.read_bytes(), journal_bytes)
        self.assertEqual(db_path.read_bytes(), db_bytes)

        async with EngineRuntime(self.config):
            self.assertFalse(journal.exists())
            self.assertEqual(read_inventory(self.root), expected)

        export_inventory(self.root, destination)
        self.assertEqual(json.loads((destination / "devices.json").read_text()), expected.devices)
