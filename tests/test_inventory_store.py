"""Exercise the storage boundary without opening hardware or starting an engine."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from govee_h6870.engine.inventory import Inventory, InventoryStore, read_inventory


class TestInventoryStore(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="show #1 ?")))
        self.store = InventoryStore(self.directory)
        self.tree = {"id": "tree", "device_ids": ["top", "base"], "offsets": {"base": [0, 1, 2]}}
        self.lamp = {"id": "lamp", "outputs": ["b", "a"], "points": [[0, 0, 1], [0, 0, 0]]}
        self.show = {"id": "yard", "display_ids": ["display:lamp", "display:tree"],
                     "placements": {"display:tree": {"position": [0, 2, 1]}}}
        self.initial = Inventory([{"device_id": "base"}, {"device_id": "top", "options": {"n": 2}}],
                                 [self.tree, self.lamp], [self.show])

    def test_order_nested_fields_and_explicit_deletion_survive_restart(self):
        self.store.load(lambda: self.initial)
        self.assertEqual(read_inventory(self.directory), self.initial)
        self.store.save(devices=self.initial.devices[::-1], displays=[])
        restarted = InventoryStore(self.directory)
        saved = restarted.load(Mock(side_effect=AssertionError("Reimported deleted records")))
        self.assertEqual(saved, Inventory(self.initial.devices[::-1], [], [self.show]))
        saved.spaces[0]["display_ids"].clear()
        self.assertEqual(read_inventory(self.directory).spaces, [self.show])

    def test_failed_second_collection_rolls_back_and_writer_can_retry(self):
        self.store.load(lambda: self.initial)
        with self.assertRaisesRegex(OSError, "UNIQUE"):
            self.store.save(devices=[], displays=[self.tree, self.tree])
        self.assertEqual(read_inventory(self.directory), self.initial)
        self.store.save(devices=[], displays=[self.lamp])
        self.assertEqual(read_inventory(self.directory), Inventory([], [self.lamp], [self.show]))

    def test_failed_bootstrap_does_not_publish_a_partial_schema(self):
        with self.assertRaises(ValueError):
            self.store.load(lambda: Inventory(self.initial.devices, [{"id": "", "points": []}]))
        self.assertFalse(self.store.path.exists())
        self.assertEqual(self.store.load(lambda: self.initial), self.initial)

    def test_stale_engine_cannot_undo_a_delete(self):
        self.store.load(lambda: self.initial)
        other = InventoryStore(self.directory)
        old = other.load()
        self.store.save(displays=[])
        with self.assertRaisesRegex(OSError, "Restart"):
            other.save(displays=old.displays)
        self.assertEqual(read_inventory(self.directory).displays, [])

    def test_simultaneous_saves_on_one_writer_keep_independent_edits(self):
        self.store.load()
        with ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(self.store.save, **{k: getattr(self.initial, k)})
                    for k in ("devices", "displays", "spaces")]
            for job in jobs:
                job.result(timeout=5)
        self.assertEqual(read_inventory(self.directory), self.initial)

    def test_schema_change_or_truncation_never_falls_back_to_legacy_records(self):
        self.store.load(lambda: self.initial)
        with closing(sqlite3.connect(self.store.path)) as db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(OSError, "schema 99"):
            self.store.save(devices=[])
        for contents in (self.store.path.read_bytes(), b"", b"broken"):
            self.store.path.write_bytes(contents)
            with self.assertRaisesRegex(OSError, "inventory.sqlite3"):
                InventoryStore(self.directory).load(Mock(side_effect=AssertionError("Reimport")))
            self.assertEqual(self.store.path.read_bytes(), contents)
