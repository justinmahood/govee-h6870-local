"""WLED compatibility routes hosted by an embedded runtime."""

import asyncio
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.bridges import BridgeServices, WledBridge
from govee_h6870.devices import DeviceCapabilities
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
        self.lamp = VirtualDriver(9)
        self.lamp._capabilities = DeviceCapabilities(9, kelvin_range=(2700, 6500), onboard_scenes=True,
                                                     status_readback=True)
        self.lamp.read_status = Mock(return_value={"on": True, "brightness": 60, "kelvin": 4600})
        self.lamp.set_white = Mock()
        self.lamp.play_scene = Mock()
        drivers.register("lamp", lambda config: self.lamp)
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
        for path in ("/json", "/json/info", "/json/state", "/json/si", "/json/cfg", "/json/eff",
                     "/json/effects", "/json/fxdata", "/"):
            self.assertIn("error", await self.get(path, 503))
        for path in ("/json/pal", "/json/palettes", "/presets.json"):
            await self.get(path)

    async def test_mixed_capabilities_and_live_fps_do_not_poll_hardware(self):
        lamp = await self.engine.add_device(dict(driver="lamp", device_id="lamp", name="Lamp"))
        self.lamp.read_status.assert_called_once()
        self.lamp.read_status.reset_mock()
        full = await self.get("/json")
        self.assertEqual(full["info"]["leds"]["seglc"], [1, 1, 5])
        self.assertFalse(full["info"]["leds"]["cct"])
        self.assertFalse(full["info"]["live"])
        self.assertEqual(full["state"]["seg"][2]["cct"], 128)
        await self.desk.remove()
        await self.bar.remove()
        snapshot = await self.engine.control_snapshot()
        control, = snapshot.devices
        self.assertEqual(control.target, lamp)
        self.assertEqual(control.capabilities, self.lamp.capabilities)
        state = await lamp.snapshot()
        for key in ("name", "on", "brightness", "mode", "kelvin", "effect", "speed", "palette",
                    "reverse", "stream_fps", "ddp_enabled", "ddp_fps"):
            self.assertEqual(getattr(control, key), state[key], key)
        self.assertEqual(control.rgb, tuple(state["rgb"]))
        full = await self.get("/json")
        self.assertTrue(full["info"]["leds"]["cct"])
        self.assertEqual(full["info"]["leds"]["fps"], control.stream_fps)
        self.assertTrue(set(snapshot.favorite_scenes) <= set(full["effects"]))
        self.lamp.read_status.assert_not_called()
        async with self.engine.pixel_input() as pixels:
            target, = pixels.targets()
            await pixels.push(target, [(1, 2, 3)] * 9)
            await asyncio.sleep(.04)
            await pixels.push(target, [(4, 5, 6)] * 9)
            info = await self.get("/json/info")
            self.assertTrue(info["live"])
            self.assertEqual(info["leds"]["fps"], round((await self.engine.control_snapshot()).devices[0].ddp_fps))
            self.lamp.read_status.assert_not_called()

    async def test_standalone_http(self):
        app = web.Application()
        WledBridge(self.engine.manager).attach_routes(app)
        async with TestClient(TestServer(app)) as client:
            async with client.get("/json") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())["info"]["leds"]["count"], 12)

    async def test_runtime_mdns_reads_one_snapshot(self):
        azc, service = AsyncMock(), Mock()
        modules = {"zeroconf": Mock(ServiceInfo=service), "zeroconf.asyncio": Mock(AsyncZeroconf=Mock(return_value=azc))}
        with patch.dict(sys.modules, modules), patch.object(
            self.engine, "control_snapshot", wraps=self.engine.control_snapshot
        ) as read:
            await self.wled._start_mdns()
            read.assert_awaited_once_with()
            azc.async_register_service.assert_awaited_once()
            self.assertEqual(service.call_args.kwargs["properties"]["name"], "Desk")

    async def test_overlapping_gets_share_only_the_pending_read(self):
        snapshot = self.engine.control_snapshot
        started, resume = asyncio.Event(), asyncio.Event()

        async def blocked():
            started.set()
            await resume.wait()
            return await snapshot()

        with patch.object(self.engine, "control_snapshot", side_effect=blocked) as read:
            with patch.object(self.wled, "_poll_view", wraps=self.wled._poll_view) as poll:
                requests = [asyncio.create_task(self.get(path)) for path in ("/json", "/json/si", "/json/state")]
                try:
                    async with asyncio.timeout(2):
                        await started.wait()
                        while poll.await_count < len(requests):
                            await asyncio.sleep(0)
                    read.assert_awaited_once_with()
                finally:
                    resume.set()
                full, si, state = await asyncio.gather(*requests)
                self.assertEqual(full["state"], state)
                self.assertEqual(si["state"], state)
            await self.desk.command({"on": True})
            self.assertTrue((await self.get("/json/state"))["on"])
            self.assertEqual(read.await_count, 2)


    async def test_cancelled_poll_does_not_cancel_another_reader(self):
        started, resume = asyncio.Event(), asyncio.Event()
        original = self.engine.control_snapshot

        async def blocked():
            started.set()
            await resume.wait()
            return await original()

        with patch.object(self.engine, "control_snapshot", side_effect=blocked) as read:
            first = asyncio.create_task(self.wled._poll_view())
            try:
                await asyncio.wait_for(started.wait(), 2)
                second = asyncio.create_task(self.wled._poll_view())
                await asyncio.sleep(0)
                first.cancel()
                await asyncio.sleep(0)
                self.assertFalse(second.done())
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
            self.assertEqual(len((await second).devices), 2)
            read.assert_awaited_once_with()
            self.assertIsNone(self.wled._pending_poll)

    async def test_poll_waiting_on_one_strand_does_not_block_pixels_on_another(self):
        entered, resume = threading.Event(), threading.Event()
        original = self.panel.set_brightness
        bar = self.engine.manager.devices["bar"]
        lock = bar._state_lock
        waiting = threading.Event()

        class ObservedLock:
            def __enter__(self):
                waiting.set()
                lock.acquire()

            def __exit__(self, *args):
                lock.release()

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
                    with patch.object(bar, "_state_lock", ObservedLock()):
                        poll = asyncio.create_task(self.get("/json/state"))
                        async with asyncio.timeout(2):
                            self.assertTrue(await asyncio.to_thread(waiting.wait, 1))
                            await asyncio.to_thread(pixels.push_from_thread, desk, [(56, 40, 12)] * 7)
                            self.assertEqual(await self.desk.virtual_frame(), ((56, 40, 12),) * 7)
                            self.assertFalse(poll.done())
                finally:
                    resume.set()
                await change
                self.assertEqual((await poll)["seg"][1]["bri"], 128)

    async def post(self, body, status=200, path="/json/state"):
        async with self.client.post(path, json=body) as response:
            self.assertEqual(response.status, status, await response.text())
            return await response.json()

    async def test_commands_use_bound_handles_and_refresh_verbose_response(self):
        with patch.object(self.wled, "apply_wled_state", side_effect=AssertionError("raw command")):
            with patch.object(self.engine, "control_snapshot", wraps=self.engine.control_snapshot) as read:
                state = await self.post({"on": True, "bri": 255, "v": True, "seg": [
                    {"id": 1, "bri": 128, "col": [[60, 40, 20]], "sx": 204, "pal": 1},
                    {"id": 18, "on": False},
                ]}, path="/json")
                self.assertEqual(read.await_count, 2)
            self.assertEqual([s["bri"] for s in state["seg"]], [255, 128])
            self.assertEqual((state["seg"][1]["sx"], state["seg"][1]["pal"]), (204, 1))
            self.assertEqual(self.panel.last_frame, ((30, 20, 10),) * 5)
            self.assertTrue((await self.desk.snapshot())["on"])
            self.assertEqual(await self.post({"seg": {"id": 0, "fx": 1}}), {"success": True})
            self.assertEqual((await self.desk.snapshot())["effect"], (await self.get("/json/eff"))[1])
            await self.post({"seg": {"id": 0, "fx": 0, "col": [[1, 2, 3]]}})
            self.assertEqual(await self.desk.virtual_frame(), ((1, 2, 3),) * 7)
            # The legacy DDP toggle only disables the dedicated WLED policy.
            await self.post({"lor": 2})
            self.assertEqual((await self.desk.snapshot())["sync_source"], "sendspin")
            await self.post({"lor": 0})
            self.assertEqual((await self.desk.snapshot())["sync_source"], "wled_ddp")
            await self.post({"lor": 2})
            self.assertEqual((await self.get("/json/state"))["lor"], 2)

    async def test_reorder_after_snapshot_does_not_redirect_command(self):
        snapshot = self.engine.control_snapshot

        async def reorder():
            captured = await snapshot()
            await self.engine.reorder_devices(["bar", "desk"])
            return captured

        with patch.object(self.engine, "control_snapshot", side_effect=reorder) as read:
            await self.post({"seg": {"id": 0, "col": [[44, 33, 22]]}})
            read.assert_awaited_once_with()
        self.assertEqual(await self.desk.virtual_frame(), ((44, 33, 22),) * 7)
        self.assertFalse((await self.bar.snapshot())["on"])

    async def test_same_id_replacement_and_stopped_runtime_reject_commands(self):
        snapshot = self.engine.control_snapshot

        async def replace():
            captured = await snapshot()
            await self.desk.remove()
            await self.engine.add_device(self.desk_entry)
            return captured

        with patch.object(self.engine, "control_snapshot", side_effect=replace):
            self.assertIn("error", await self.post({"on": True}, 404))
        self.assertFalse((await self.engine.devices["desk"].snapshot())["on"])
        self.assertFalse((await self.bar.snapshot())["on"])
        await self.engine.stop()
        self.assertIn("error", await self.post({"on": True}, 503))

    async def test_bad_later_segment_never_applies_an_earlier_write(self):
        for body in ([], {"bri": None}, {"seg": [{"on": True}, {"id": 1, "cct": 80}]},
                     {"seg": [{"on": True}, {"id": 1, "sx": "bad"}]}):
            self.assertIn("error", await self.post(body, 400))
        async with self.client.post("/json", data="{") as response:
            self.assertEqual(response.status, 400)
        self.assertFalse((await self.desk.snapshot())["on"])
        self.assertFalse((await self.bar.snapshot())["on"])

    async def test_driver_failure_reports_error_without_replaying_completed_targets(self):
        with patch.object(self.panel, "set_brightness", side_effect=OSError("failed write")) as send:
            self.assertIn("error", await self.post({"bri": 128}, 502))
            send.assert_called_once_with(50)
        self.assertEqual((await self.desk.snapshot())["brightness"], 50)

    async def test_brightness_during_ddp_keeps_owner_and_updates_restore_level(self):
        await self.desk.command({"rgb": [10, 20, 30]})
        async with self.engine.pixel_input() as pixels:
            desk, _ = pixels.targets()
            await pixels.push(desk, [(40, 50, 60)] * 7)
            with patch.object(self.engine, "control_snapshot", wraps=self.engine.control_snapshot) as read:
                await self.post({"seg": {"id": 0, "bri": 128}})
                self.assertEqual((await self.desk.snapshot())["mode"], "ddp")
                self.assertEqual(await self.desk.virtual_frame(), ((20, 25, 30),) * 7)
                await asyncio.sleep(.04)
                await asyncio.to_thread(pixels.push_from_thread, desk, [(80, 90, 100)] * 7)
                self.assertEqual(await self.desk.virtual_frame(), ((40, 45, 50),) * 7)
                read.assert_awaited_once_with()
        self.assertEqual(await self.desk.virtual_frame(), ((5, 10, 15),) * 7)
