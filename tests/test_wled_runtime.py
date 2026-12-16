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

from wavefront.bridges import BridgeServices, WledBridge
from wavefront.devices import DeviceCapabilities
from wavefront.engine import AudioState, DriverRegistry, EngineConfig, EngineRuntime, LayoutConflictError, RuntimeTarget
from wavefront.outputs import VirtualDriver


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
        self.enterContext(patch("wavefront.bridges.wled.primary_lan_ip", return_value="127.0.0.1"))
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
        mac = (await self.get("/json/info"))["mac"]
        await self.engine.reorder_devices(["bar", "desk"])
        self.assertEqual((await self.get("/json/si"))["info"]["mac"], mac)
        await self.desk.remove()
        await self.bar.remove()
        full = await self.get("/json")
        self.assertEqual(full["info"]["mac"], mac)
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
            async with client.post("/json/state", json={"seg": {"id": 1, "col": [[10, 20, 30]]}}) as reply:
                self.assertEqual(reply.status, 200)
                self.assertEqual(self.panel.last_frame, ((10, 20, 30),) * 5)
            await self.desk.remove()
            await self.bar.remove()
            async with client.post("/json/state", json={"v": True}) as reply:
                self.assertFalse((await reply.json())["on"])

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

    async def test_poll_and_unrelated_pixels_proceed_while_a_driver_is_blocked(self):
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
                    async with asyncio.timeout(2):
                        pending = await self.get("/json/state")
                        self.assertEqual(pending["seg"][1]["bri"], 255)
                        await asyncio.to_thread(pixels.push_from_thread, desk, [(56, 40, 12)] * 7)
                        self.assertEqual(await self.desk.virtual_frame(), ((56, 40, 12),) * 7)
                finally:
                    resume.set()
                await change
                self.assertEqual((await self.get("/json/state"))["seg"][1]["bri"], 128)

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

    async def test_wled_reads_the_live_style_and_cannot_stop_a_replacement(self):
        await self.desk.command({"speed": 7, "palette": "Winter Ice"})
        revision = (await self.engine.display_catalog())["revision"]
        await self.engine.start_display("device:desk", revision=revision, effect="3D: Rings",
                                        style={"speed": 81, "palette": "Christmas Classic"})
        async with asyncio.timeout(3):
            while (await self.desk.snapshot())["mode"] != "stream":
                await asyncio.sleep(.01)
        palettes = await self.get("/json/pal")
        for state in (await self.get("/json/state"), await self.post({"v": True})):
            seg = state["seg"][0]
            self.assertEqual((seg["sx"], palettes[seg["pal"]]), (207, "Christmas Classic"))
        snapshot = await self.engine.control_snapshot()
        await self.desk.command({"stop_effect": True})
        await self.desk.command({"effect": "3D: Spin"})
        with patch.object(self.engine, "control_snapshot", return_value=snapshot):
            await self.post({"seg": {"id": 0, "fx": 0}}, status=409)
        self.assertEqual((await self.desk.snapshot())["effect"], "3D: Spin")
        await self.desk.command({"on": False})
        await self.post({"seg": {"id": 0, "fx": 0, "on": True}})
        self.assertFalse((await self.desk.snapshot())["on"])

    async def test_wled_color_replaces_the_parent_display_once(self):
        assembly = await self.engine.assemble_display(name="Tree", member_ids=["desk", "bar"])
        await assembly.command({"rgb": [0, 40, 90]})
        await assembly.command({"effect": "3D: Spin"})
        async with asyncio.timeout(3):
            while (await self.bar.snapshot())["mode"] != "stream":
                await asyncio.sleep(.01)
        with patch.object(self.panel, "set_rgb", wraps=self.panel.set_rgb) as restore:
            await self.post({"seg": {"id": 0, "fx": 0, "col": [[255, 0, 0]]}})
            restore.assert_called_once()
        self.assertEqual((await assembly.snapshot())["control"]["mode"], "idle")
        self.assertEqual(await self.desk.virtual_frame(), ((255, 0, 0),) * 7)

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

    async def test_solid_and_effect_cannot_reclaim_a_named_destination(self):
        leave = AsyncMock(return_value=False)
        async with self.engine.target_audio_input("device:desk") as channel:
            key = await channel.begin(leave=leave)
            await channel.push(AudioState(playing=True))
            async with asyncio.timeout(2):
                while channel.status()["state"] != "playing":
                    await asyncio.sleep(.01)
            legacy = WledBridge(self.engine.manager, ddp_port=0, audiosync_port=0)
            for segment in ({"fx": 0}, {"fx": 1}, {"fx": 0, "col": [[50, 0, 10]]}):
                body = {"seg": {"id": 0, **segment}}
                await self.post(body, status=409)
                with self.assertRaises(LayoutConflictError):
                    await asyncio.to_thread(legacy.apply_wled_state, body)
            before = await self.bar.snapshot()
            await self.post({"seg": [{"id": 1, "bri": 1}, {"id": 0, "fx": 0}]}, status=409)
            self.assertEqual((await self.bar.snapshot())["brightness"], before["brightness"])
            await self.post({"seg": {"id": 0, "on": True, "bri": 85}})
            self.assertEqual(channel.status()["session_id"], key)
        leave.assert_not_called()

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
            with self.assertLogs("wavefront.bridges.wled", level="WARNING") as log:
                self.assertIn("error", await self.post({"bri": 128}, 502))
            self.assertIn("failed write", log.output[0])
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

    async def test_invalid_encoding_depth_numbers_and_stopped_precedence(self):
        for raw, charset in ((b"{}", "bogus"), (b"[" * 5000 + b"]" * 5000, "utf-8"),
                             (b'{"bri":1e309}', "utf-8"), (b'{"bri":NaN}', "utf-8")):
            async with self.client.post("/json", data=raw, headers={
                "Content-Type": "application/json; charset=" + charset
            }) as response:
                self.assertEqual(response.status, 400)
                self.assertIn("error", await response.json())
        await self.post({"bri": 10**400}, 400)
        await self.engine.stop()
        async with self.client.post("/json/state", data=b"{") as response:
            self.assertEqual(response.status, 503)
            self.assertIn("error", await response.json())

    async def test_booleans_are_not_numeric_fields(self):
        for key in ("bri", "lor"):
            await self.post({key: False}, 400)
        for key in ("id", "bri", "sx", "pal", "fx", "cct", "col"):
            with self.subTest(key=key):
                value = [[100, True, 40]] if key == "col" else True
                await self.post({"seg": [{"on": True}, {key: value}]}, 400)
        self.assertFalse((await self.desk.snapshot())["on"])
        self.assertFalse((await self.bar.snapshot())["on"])

    async def test_implicit_indices_and_duplicate_overrides(self):
        state = await self.post({"on": True, "bri": 255, "v": True, "seg": [
            {"bri": 51}, {"bri": 102}, {"id": 0, "col": [[100, 50, 10]]}, {"id": 1, "sx": 204},
        ]})
        self.assertEqual([s["bri"] for s in state["seg"]], [51, 102])
        self.assertEqual(state["seg"][1]["sx"], 204)
        self.assertEqual(await self.desk.virtual_frame(), ((20, 10, 2),) * 7)

    async def test_empty_inventory_validates_and_returns_verbose_placeholder(self):
        await self.desk.remove()
        await self.bar.remove()
        await self.post({"bri": "bad"}, 400)
        await self.post({"seg": {"bri": True}}, 400)
        self.assertEqual(await self.post({"v": True}), await self.get("/json/state"))

    async def test_kelvin_scene_and_custom_preset_dispatch(self):
        await self.desk.remove()
        await self.bar.remove()
        self.lamp.read_status.return_value = {"on": True, "kelvin": 6500}
        lamp = await self.engine.add_device(dict(driver="lamp", device_id="lamp"))
        await self.post({"seg": {"col": ["ignored"], "cct": 255}})
        self.lamp.set_white.assert_called_once_with(6500)
        await self.engine.save_preset({"name": "Desk glow", "category": "stream", "layers": [{"generator": "gradient"}]})
        choices = await self.get("/json/eff")
        scene = (await self.engine.scene_catalog())["favorite_scenes"][0]
        await self.post({"seg": {"fx": choices.index(scene)}})
        self.assertEqual(self.lamp.play_scene.call_args.args[0]["label"], scene)
        await self.post({"seg": {"fx": choices.index("Desk glow")}})
        self.assertEqual((await lamp.snapshot())["effect"], "Desk glow")

    async def test_removal_after_first_command_stops_batch(self):
        command = RuntimeTarget.command

        async def remove_after_write(target, payload):
            result = await command(target, payload)
            await self.bar.remove()
            return result

        with patch.object(RuntimeTarget, "command", remove_after_write):
            await self.post({"on": True}, 404)
        self.assertTrue((await self.desk.snapshot())["on"])

    async def test_shutdown_before_verbose_refresh_reports_unavailable(self):
        command = RuntimeTarget.command

        async def stop_after_write(target, payload):
            result = await command(target, payload)
            await self.engine.stop()
            return result

        with patch.object(RuntimeTarget, "command", stop_after_write):
            await self.post({"v": True, "seg": {"id": 1, "on": True}}, 503)

    async def test_post_and_subsequent_get_do_not_reuse_a_pending_older_poll(self):
        started, resume = asyncio.Event(), asyncio.Event()
        snapshot = self.engine.control_snapshot

        async def delay_first_read():
            captured = await snapshot()
            if not started.is_set():
                started.set()
                await resume.wait()
            return captured

        with patch.object(self.engine, "control_snapshot", side_effect=delay_first_read):
            first = asyncio.create_task(self.get("/json/state"))
            try:
                async with asyncio.timeout(2):
                    await started.wait()
                    self.assertTrue((await self.post({"on": True, "v": True}))["on"])
                    self.assertTrue((await self.get("/json/state"))["on"])
            finally:
                resume.set()
            self.assertFalse((await first)["on"])
