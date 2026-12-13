"""Headless preset persistence, application and notification contracts."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime
from govee_h6870.engine.config import atomic_write_json


class TestRuntimePresets(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(
            data_dir=Path(directory), auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 4}],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config))
        self.desk = self.engine.devices["desk"]
        self.room = await self.engine.create_group(name="Room", member_ids=["desk"])
        self.draft = {"name": "Evening Wave", "layers": [{"generator": "wave"}]}

    async def test_detached_results_catalog_and_events(self):
        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            change = await self.engine.save_preset(self.draft)
            saved = change["preset"]
            self.assertEqual(saved["id"], "evening_wave")
            self.draft["layers"].clear()
            change["presets"][0]["layers"].clear()
            catalog = await self.engine.preset_catalog()
            self.assertEqual(catalog["presets"], [saved])
            self.assertTrue(saved["layers"])
            self.assertEqual(await anext(events), {"type": "presets_update", **catalog})
            self.assertIn(saved["name"], catalog["music_visualizers"])
            self.assertIn(saved["name"], catalog["stream_effects"])
            self.assertIn(saved["name"], (await anext(events))["device"]["effects"])
            self.assertIn(saved["name"], (await anext(events))["groups"][0]["music_visualizers"])
            catalog["presets"][0]["layers"].clear()
        await self.engine.stop()
        async with EngineRuntime(self.config) as restored:
            self.assertEqual(await restored.list_presets(), [saved])
            change = await restored.delete_preset(saved["id"])
            self.assertEqual(change, {"preset": saved, "presets": []})
            with self.assertRaises(KeyError):
                await restored.delete_preset(saved["id"])
        async with EngineRuntime(self.config) as third:
            self.assertEqual(await third.list_presets(), [])

    async def test_reset_only_selections_that_disappear(self):
        for target in (self.desk, self.room):
            with self.subTest(target=target.id):
                preset = (await self.engine.save_preset(self.draft))["preset"]
                name = preset["name"]
                await target.command({"effect": name, "music_visualizer": name})
                await self.engine.save_preset({**preset, "category": "stream"})
                state = await target.snapshot()
                self.assertEqual(state["effect"], name)
                self.assertNotEqual(state["music_visualizer"], name)
                await self.engine.save_preset({**preset, "name": "Renamed"})
                self.assertNotEqual((await target.snapshot())["effect"], name)
                await target.command({"effect": "Renamed", "music_visualizer": "Renamed"})
                await self.engine.delete_preset(preset["id"])
                state = await target.snapshot()
                self.assertNotEqual(state["mode"], "stream")
                self.assertNotEqual(state["music_visualizer"], "Renamed")

    async def test_invalid_input_and_storage_failure_leave_catalog_and_selection_intact(self):
        for bad in (None, [], {"name": 23}, {"id": []}, {"layers": [{"opacity": {}}]},
                    {"layers": [{"color_offset": "nan"}]}, {"layers": []}, {"name": "Off"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await self.engine.save_preset({**self.draft, **bad} if isinstance(bad, dict) else bad)
        saved = (await self.engine.save_preset(self.draft))["preset"]
        await self.desk.command({"music_visualizer": saved["name"]})
        with (patch("govee_h6870.engine.presets.atomic_write_json", side_effect=OSError("full")),
              patch.object(self.engine.manager, "broadcast") as publish):
            with self.assertRaises(OSError):
                await self.engine.save_preset({**saved, "name": "Other"})
            with self.assertRaises(OSError):
                await self.engine.delete_preset(saved["id"])
            publish.assert_not_called()
        self.assertEqual(await self.engine.list_presets(), [saved])
        self.assertEqual((await self.desk.snapshot())["music_visualizer"], saved["name"])

    async def test_reusing_a_name_waits_for_cleanup_without_blocking_reads(self):
        saved = (await self.engine.save_preset(self.draft))["preset"]
        await self.desk.command({"music_visualizer": saved["name"]})
        manager = self.engine.manager
        cleanup = manager.on_preset_deleted
        entered, release = threading.Event(), threading.Event()

        def delayed_cleanup(name):
            entered.set()
            if not release.wait(4):
                raise TimeoutError("cleanup is blocked")
            cleanup(name)

        with patch.object(manager, "on_preset_deleted", delayed_cleanup):
            deleting = asyncio.create_task(self.engine.delete_preset(saved["id"]))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                saving = asyncio.create_task(self.engine.save_preset(self.draft))
                self.assertEqual(await asyncio.wait_for(self.engine.list_presets(), 1), [])
                self.assertFalse(saving.done())
            finally:
                release.set()
            self.assertEqual((await deleting)["presets"], [])
            self.assertEqual((await saving)["presets"], [saved])
        self.assertNotEqual((await self.desk.snapshot())["music_visualizer"], saved["name"])

    async def test_cancelled_save_is_drained_before_shutdown(self):
        entered, release = threading.Event(), threading.Event()

        def delayed_write(path, data):
            entered.set()
            if not release.wait(4):
                raise TimeoutError("write is blocked")
            atomic_write_json(path, data)

        with patch("govee_h6870.engine.presets.atomic_write_json", delayed_write):
            saving = asyncio.create_task(self.engine.save_preset(self.draft))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                self.draft["name"] = "Changed"
                saving.cancel()
                stop = asyncio.create_task(self.engine.stop())
                await asyncio.sleep(0)
                self.assertFalse(stop.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await saving
            await stop
        async with EngineRuntime(self.config) as restored:
            self.assertEqual((await restored.list_presets())[0]["name"], "Evening Wave")
        for op in (self.engine.list_presets(), self.engine.preset_catalog(),
                   self.engine.save_preset(None), self.engine.delete_preset(None)):
            with self.assertRaises(RuntimeError):
                await op
