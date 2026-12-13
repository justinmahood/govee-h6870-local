"""WLED compatibility routes hosted by an embedded runtime."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.bridges import BridgeServices, WledBridge
from govee_h6870.engine import DriverRegistry, EngineConfig, EngineRuntime
from govee_h6870.outputs import VirtualDriver


class TestWledRuntime(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = EngineConfig(
            data_dir=self.root, auto_discover=False, ddp_port=0, artnet_port=0, wled_port=0,
            wled_mdns=False, wled_audiosync_port=0, sendspin_enabled=False,
        )
        drivers = DriverRegistry()
        self.panel = VirtualDriver(5)
        drivers.register("panel", lambda config: self.panel)
        self.engine = await self.enterAsyncContext(EngineRuntime(self.cfg, drivers=drivers))
        self.desk_entry = dict(driver="virtual", device_id="desk", name="Desk", pixel_count=7)
        self.desk = await self.engine.add_device(self.desk_entry)
        self.bar = await self.engine.add_device(dict(driver="panel", device_id="bar", name="Bar"))
        self.enterContext(patch("govee_h6870.bridges.wled.primary_lan_ip", return_value="127.0.0.1"))
        services = BridgeServices(self.engine, self.cfg)
        self.wled = services.wled
        await self.enterAsyncContext(services.running())
        app = web.Application()
        self.wled.attach_routes(app, include_root=True)
        self.client = await self.enterAsyncContext(TestClient(TestServer(app)))

    async def get(self, path, status=200):
        async with self.client.get(path) as response:
            self.assertEqual(response.status, status, await response.text())
            return await response.json()

    async def test_all_projections_use_runtime_and_keep_legacy_json(self):
        await self.desk.command({"rgb": [12, 34, 56], "brightness": 50})
        await self.engine.save_preset({"name": "Custom", "category": "stream", "layers": [{"generator": "gradient"}]})
        legacy = WledBridge(self.engine.manager, ddp_port=0, audiosync_port=0)
        with patch.object(self.wled, "_legacy_view", side_effect=AssertionError("raw inventory")):
            with patch.object(self.engine, "control_snapshot", wraps=self.engine.control_snapshot) as capture:
                full = await self.get("/json")
                capture.assert_awaited_once_with()
            self.assertEqual(full["state"], legacy.build_state())
            self.assertEqual(full["effects"], ["Solid", *(await self.engine.preset_catalog())["stream_effects"]])
            self.assertEqual(full["info"]["leds"]["count"], 12)
            self.assertEqual(full["info"]["leds"]["seglc"], [1, 1])
            self.assertEqual([s["start"] for s in full["state"]["seg"]], [0, 7])
            for path, key in (("state", "state"), ("eff", "effects"), ("effects", "effects"),
                              ("pal", "palettes"), ("palettes", "palettes")):
                self.assertEqual(await self.get("/json/" + path), full[key])
            self.assertEqual(await self.get("/json/fxdata"), [""] * len(full["effects"]))
            self.assertEqual(await self.get("/json/cfg"), legacy.build_cfg())
            for path in ("/json/si", "/"):
                si = await self.get(path)
                self.assertEqual(si["state"], full["state"])
                self.assertEqual(si["info"]["leds"], full["info"]["leds"])
            self.assertEqual((await self.get("/json/info"))["leds"], full["info"]["leds"])
            await self.engine.reorder_devices(["bar"])
            self.assertEqual([s["n"] for s in (await self.get("/json/state"))["seg"]], ["Bar", "Desk"])

    async def test_empty_inventory_and_stopped_runtime(self):
        await self.desk.remove()
        await self.bar.remove()
        full = await self.get("/json")
        self.assertEqual(full["state"]["seg"][0]["len"], 250)
        self.assertTrue(set((await self.engine.scene_catalog())["favorite_scenes"]) <= set(full["effects"]))
        await self.engine.stop()
        for path in ("/json", "/json/info", "/json/state", "/json/si", "/json/cfg", "/json/eff"):
            self.assertIn("error", await self.get(path, 503))

    async def test_poll_waiting_on_one_strand_does_not_block_pixels_on_another(self):
        entered, resume = threading.Event(), threading.Event()
        original = self.panel.set_brightness

        def blocked(level):
            entered.set()
            self.assertTrue(resume.wait(4))
            original(level)

        await self.desk.command({"on": True})
        async with self.engine.pixel_input() as pixels:
            desk, _ = pixels.targets()
            with patch.object(self.panel, "set_brightness", side_effect=blocked):
                change = asyncio.create_task(self.bar.command({"brightness": 50}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    with patch.object(self.engine, "control_snapshot", wraps=self.engine.control_snapshot) as read:
                        poll = asyncio.create_task(self.get("/json/state"))
                        async with asyncio.timeout(2):
                            while not read.await_count:
                                await asyncio.sleep(.001)
                            await asyncio.to_thread(pixels.push_from_thread, desk, [(56, 40, 12)] * 7)
                        self.assertFalse(poll.done())
                        self.assertEqual(await self.desk.virtual_frame(), ((56, 40, 12),) * 7)
                        read.assert_awaited_once_with()
                finally:
                    resume.set()
                await change
                self.assertEqual((await poll)["seg"][1]["bri"], 128)
