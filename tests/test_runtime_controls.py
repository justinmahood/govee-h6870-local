"""Control surfaces can read ordered values with registration-bound handles."""

import asyncio
from dataclasses import FrozenInstanceError
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import ControlSnapshot, DeviceControl, EngineConfig, EngineRuntime


class TestControlSnapshot(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = EngineConfig(data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())), auto_discover=False)
        self.entry = dict(driver="virtual", device_id="desk", pixel_count=7)

    async def test_order_detachment_and_registration_identity(self):
        async with EngineRuntime(self.cfg) as engine:
            desk = await engine.add_device(self.entry)
            bar = await engine.add_device(dict(driver="virtual", device_id="bar", pixel_count=5))
            await desk.command({"rgb": [1, 2, 3], "brightness": 50})
            with patch.object(engine.manager, "ordered_devices", wraps=engine.manager.ordered_devices) as ordered:
                snapshot = await engine.control_snapshot()
                ordered.assert_called_once_with()
            self.assertIsInstance(snapshot, ControlSnapshot)
            first, second = snapshot.devices
            self.assertIsInstance(first, DeviceControl)
            self.assertEqual((first.id, first.capabilities.pixel_count, second.id), ("desk", 7, "bar"))
            with self.assertRaises(FrozenInstanceError):
                first.on = False
            await engine.reorder_devices(["bar", "desk"])
            await first.target.command({"rgb": [4, 5, 6], "brightness": 100})
            self.assertEqual((first.rgb, first.brightness), ((1, 2, 3), 50))
            self.assertEqual(await desk.virtual_frame(), ((4, 5, 6),) * 7)
            self.assertFalse((await bar.snapshot())["on"])
            self.assertEqual([d.id for d in (await engine.control_snapshot()).devices], ["bar", "desk"])
            await desk.remove()
            replacement = await engine.add_device(self.entry)
            with self.assertRaises(KeyError):
                await first.target.command({"on": True})
            self.assertFalse((await replacement.snapshot())["on"])

    async def test_catalog_and_lifetime(self):
        engine = EngineRuntime(self.cfg)
        with self.assertRaises(RuntimeError):
            await engine.control_snapshot()
        async with engine:
            empty = await engine.control_snapshot()
            self.assertEqual(empty.devices, ())
            self.assertEqual(empty.favorite_scenes, tuple((await engine.scene_catalog())["favorite_scenes"]))
            for category in ("both", "stream", "music"):
                await engine.save_preset(dict(name="Test " + category, category=category,
                                              layers=[{"generator": "gradient"}]))
            snapshot = await engine.control_snapshot()
            self.assertEqual(snapshot.stream_effects, tuple((await engine.preset_catalog())["stream_effects"]))
            self.assertEqual(snapshot.stream_effects[-2:], ("Test both", "Test stream"))
            self.assertNotIn("Test both", empty.stream_effects)
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, engine.control_snapshot())
        with self.assertRaises(RuntimeError):
            await engine.control_snapshot()
