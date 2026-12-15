"""Drive the server and engine with synthetic Hue resources and a recording transport."""

import asyncio
from dataclasses import replace
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

from aiohttp.test_utils import TestClient, TestServer

from govee_h6870 import hue_control
from govee_h6870.engine import AudioState, DriverRegistry, EngineConfig
from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.hue import HueAreaDriver, register_hue_area
from govee_h6870.protocol import map_250_to_243
from govee_h6870.server import KEY_OPTIONS, KEY_RUNTIME, KEY_SENDSPIN, create_app, main
from govee_h6870.server.app import _host_drivers


KEY = hue_control.Pairing("192.0.2.4", "0" * 64, "private-user", "ab" * 16)
AREA = hue_control.Area(
    str(UUID(int=1)), "Studio",
    (hue_control.Channel(2, (-0.3, 1, -1)), hue_control.Channel(9, (0.7, 0, 0.5))),
    (str(UUID(int=2)),), False, None,
)
DEVICE_ID = "hue_" + UUID(AREA.id).hex


@unittest.skipUnless(find_spec("hue_entertainment"), "optional streaming extra")
class TestHueHost(unittest.IsolatedAsyncioTestCase):
    async def test_hue_only_startup_to_huestream_and_back(self):
        """Run the documented command with only bridge I/O replaced."""
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        keyfile = data / "private/hue-pairing.json"
        KEY.save(keyfile)
        resource = {
            "id": AREA.id, "metadata": {"name": "Studio"}, "status": "inactive",
            "channels": [{"channel_id": ch.id, "position": dict(zip("xyz", ch.position))}
                         for ch in AREA.channels],
            "light_services": [{"rid": AREA.light_ids[0], "rtype": "light"}],
        }
        actions = []

        def request(host, method, path, body=None, pairing=None):
            self.assertEqual((host, pairing), (KEY.host, KEY))
            if path == "/auth/v1":
                return None, KEY.fingerprint, "controller"
            if method == "PUT":
                actions.append(body)
                if "action" in body:
                    resource["status"] = "active" if body["action"] == "start" else "inactive"
                    resource["active_streamer"] = {"rid": "controller"}
            return {"errors": [], "data": [resource]}, KEY.fingerprint, None

        self.enterContext(patch.object(hue_control.bridge, "_request", side_effect=request))
        if hue_control.stream.version("hue-entertainment") == "0.7.0":
            from govee_h6870.hue_control import _dtls

            transport = self.enterContext(patch.object(_dtls, "_Connection"))
        else:
            transport = self.enterContext(patch("hue_entertainment.dtls._DtlsConnection"))
        encoded = asyncio.Event()
        loop = asyncio.get_running_loop()
        transport.return_value.send.side_effect = lambda _: loop.call_soon_threadsafe(encoded.set)
        env = {"H6870_HUE_PAIRING_FILE": str(keyfile), "H6870_HUE_AREA_ID": AREA.id}
        with patch.dict(os.environ, env, clear=True), patch("aiohttp.web.run_app") as run:
            main(["--config", str(data / "options.json"), "--host", "127.0.0.1", "--data-dir", str(data),
                  "--builtin-drivers", "none", "--no-sendspin", "--no-wled", "--ddp-port", "0", "--artnet-port", "0"])
        app, = run.call_args.args
        async with TestClient(TestServer(app)) as client:
            self.assertEqual(list(app[KEY_RUNTIME].devices), [DEVICE_ID])
            self.assertEqual(actions, [])
            path = f"/api/devices/{DEVICE_ID}/command"
            self.assertEqual((await client.post(path, json={"rgb": [255, 0, 0]})).status, 200)
            self.assertIn("xy", actions[-1]["color"])
            self.assertEqual((await client.post(path, json={"effect": "3D: Double Helix"})).status, 200)
            await asyncio.wait_for(encoded.wait(), 3)
            packet = transport.return_value.send.call_args.args[0]
            self.assertEqual((packet[16:52], packet[52], packet[59]), (AREA.id.encode(), 2, 9))
            self.assertEqual((await client.post(path, json={"stop_effect": True})).status, 200)
            self.assertEqual(actions[1:3], [{"action": "start"}, {"action": "stop"}])
            self.assertEqual(actions[-1], actions[0])


class TestHueDriver(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.data / "private/hue-pairing.json"
        KEY.save(self.path)
        self.env = {"H6870_HUE_PAIRING_FILE": str(self.path), "H6870_HUE_AREA_ID": AREA.id}
        self.config = EngineConfig(
            data_dir=self.data, builtin_drivers=["virtual"], auto_discover=False,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
        )
        self.bridge = Mock(spec=hue_control.HueBridge, pairing=KEY)
        self.bridge.area.return_value = AREA
        self.bridge.start.return_value = "our-app"
        self.sdk = Mock()
        self.sdk.LightColorCommand = lambda *args: args
        self.enterContext(patch.object(hue_control.stream, "_sender_type", return_value=self.sdk.HueDtlsStreamer))
        self.sender = self.sdk.HueDtlsStreamer.return_value
        self.sender.is_connected = True
        self.color = Mock()
        self.color.rgb_to_xy.side_effect = lambda r, g, b: (0.2, 0.3, max(r, g, b))
        self.enterContext(patch.dict(sys.modules, {
            "hue_entertainment": self.sdk, "hue_entertainment.color": self.color,
        }))

    def test_enable_only_with_host_configuration_and_dependency(self):
        self.assertIsNone(_host_drivers({}))
        for key, value in self.env.items():
            with self.assertRaisesRegex(ValueError, "Set both"):
                _host_drivers({key: value})
        with patch.dict(sys.modules, {"hue_entertainment": None}):
            with self.assertRaisesRegex(ValueError, "extras"):
                _host_drivers(self.env)
        with self.assertRaisesRegex(ValueError, "UUID"):
            _host_drivers(dict(self.env, H6870_HUE_AREA_ID="../light"))
        self.sdk.HueDtlsStreamer.assert_not_called()

    def test_static_and_stream_lifecycle(self):
        output = HueAreaDriver(self.bridge, AREA, reverse=True)
        self.bridge.set_lights.assert_not_called()
        output.ensure_stream(50)
        output.ensure_stream(50)
        self.bridge.start.assert_called_once_with(AREA)
        frame = [(255, 0, 0), (0, 255, 0)]
        output.write_frame(frame)
        self.sender.send_colors.assert_called_with([(2, 0, 32768, 0), (9, 32768, 0, 0)])
        output.set_brightness(100)
        output.write_frame(frame)
        self.sender.send_colors.assert_called_with([(2, 0, 65535, 0), (9, 65535, 0, 0)])
        self.bridge.set_lights.assert_not_called()
        output.set_rgb((255, 0, 0), brightness=20)
        self.bridge.stop.assert_called_once_with(AREA, "our-app")
        self.bridge.set_lights.assert_called_with(AREA, on=True, brightness=20, xy=(0.2, 0.3))
        output.set_rgb((0, 0, 0))
        self.bridge.set_lights.assert_called_with(AREA, on=False)
        output.ensure_stream(80)
        output.close()
        output.close()
        self.assertEqual(self.sender.disconnect.call_count, 2)
        self.assertEqual(self.bridge.stop.call_count, 2)
        with self.assertRaisesRegex(OSError, "closed"):
            output.ensure_stream(80)

    def test_brightness_clamped_when_rgb_to_xy_exceeds_one(self):
        self.color.rgb_to_xy.side_effect = lambda r, g, b: (0.3127, 0.329, 1.0001)
        output = HueAreaDriver(self.bridge, AREA)
        output.set_rgb((255, 255, 255), brightness=100)
        self.bridge.set_lights.assert_called_with(AREA, on=True, brightness=100.0, xy=(0.3127, 0.329))
        output.set_brightness(100)
        self.bridge.set_lights.assert_called_with(AREA, brightness=100.0)

    def _make_managed_hue_device(self):
        drivers = DriverRegistry()
        register_hue_area(drivers, self.bridge, AREA.id)
        manager = DeviceManager({"builtin_drivers": []}, self.data, drivers=drivers)
        self.addCleanup(manager.close_all)
        dev = manager.add_device({"driver": "hue_area", "device_id": DEVICE_ID})
        return dev

    def test_slow_ensure_stream_interrupted_by_stop_effect_releases_stream(self):
        dev = self._make_managed_hue_device()
        entered = threading.Event()
        release = threading.Event()

        def slow_connect(*_args):
            entered.set()
            self.assertTrue(release.wait(5))

        self.sender.connect.side_effect = slow_connect
        dev.apply_command({"effect": "3D: Double Helix"})
        self.assertTrue(entered.wait(2))
        worker = dev._stream_thread
        try:
            with self.assertRaises(TimeoutError):
                dev.apply_command({"stop_effect": True})
            self.assertEqual((dev.mode, dev.effect), ("color", ""))
        finally:
            release.set()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.bridge.stop.assert_called_once_with(AREA, "our-app")
        self.sender.disconnect.assert_called_once()
        self.sender.send_colors.assert_not_called()
        self.assertFalse(dev._output._stream.connected)
        dev.apply_command({"brightness": 55})
        self.bridge.set_lights.assert_called_with(AREA, brightness=55.0)

    def test_slow_ensure_stream_interrupted_by_close_completes_cleanly(self):
        dev = self._make_managed_hue_device()
        entered = threading.Event()
        release = threading.Event()

        def slow_connect(*_args):
            entered.set()
            self.assertTrue(release.wait(5))

        self.sender.connect.side_effect = slow_connect
        dev.apply_command({"effect": "3D: Double Helix"})
        self.assertTrue(entered.wait(2))
        worker = dev._stream_thread
        real_stop = dev._stop_stream
        timed_out = False

        def stop_and_unblock():
            nonlocal timed_out
            try:
                real_stop()
            except TimeoutError:
                timed_out = True
                threading.Timer(0.05, release.set).start()
                raise

        try:
            with patch.object(dev, "_stop_stream", side_effect=stop_and_unblock):
                dev.close()
        finally:
            release.set()
        self.assertTrue(timed_out)
        self.assertFalse(worker.is_alive())
        self.assertTrue(dev._output._closed)
        self.assertFalse(dev._output._stream.connected)
        self.bridge.stop.assert_called_once_with(AREA, "our-app")
        self.sender.disconnect.assert_called_once()
        self.sender.send_colors.assert_not_called()

    async def test_server_configuration_discovery_and_inventory_privacy(self):
        with patch.object(hue_control, "HueBridge", return_value=self.bridge) as factory:
            registry = _host_drivers(self.env)
            factory.assert_called_once_with(KEY)
        app = create_app(self.config, drivers=registry)
        self.bridge.area.assert_not_called()
        async with TestClient(TestServer(app)) as client:
            response = await client.post("/api/discover", json={"driver": "hue_area"})
            self.assertEqual(response.status, 200)
            device, = (await response.json())["devices"]
            self.assertEqual((device["id"], device["name"], device["driver"]), (DEVICE_ID, "Studio", "hue_area"))
            self.assertEqual(device["display_type"], "area")
            self.assertEqual(device["capabilities"]["pixel_count"], 2)
            self.assertFalse(device["capabilities"]["status_readback"])
            layout = await (await client.get(f"/api/devices/{DEVICE_ID}/map")).json()
            self.assertEqual(layout["source"], "driver")
            self.assertEqual([row["z"] for row in layout["leds"]], [0, 0.75])
            for bad in ({"device_id": "another_area"}, {"device_id": DEVICE_ID, "options": {"key": "unsafe"}}):
                result = await client.post("/api/devices", json={"driver": "hue_area", **bad})
                self.assertEqual(result.status, 400)
            self.bridge.set_lights.assert_not_called()
            self.bridge.start.assert_not_called()
            public = (await (await client.get("/api/info")).text()) + str(app[KEY_OPTIONS])
            public += (self.data / "devices.json").read_text()
            for secret in (KEY.host, KEY.username, KEY.clientkey, KEY.fingerprint, str(self.path)):
                self.assertNotIn(secret, public)
            response = await client.post(f"/api/devices/{DEVICE_ID}/command", json={"rgb": [255, 0, 0]})
            self.assertEqual(response.status, 200)
            self.bridge.set_lights.assert_called_with(AREA, on=True, brightness=100, xy=(0.2, 0.3))
        saved, = json.loads((self.data / "devices.json").read_text())
        self.assertEqual(saved["options"], {})
        async with TestClient(TestServer(create_app(self.config, drivers=registry))) as client:
            info = await (await client.get("/api/info")).json()
            self.assertEqual([row["id"] for row in info["devices"]], [DEVICE_ID])
        for call in self.bridge.area.call_args_list:
            self.assertEqual(call.args, (AREA.id,))
        self.bridge.stop.assert_not_called()

    async def test_layout_is_local_and_survives_hue_channel_renumbering(self):
        channels = tuple(replace(ch, position=(0, 0, 0), members=((AREA.light_ids[0], i),))
                         for i, ch in enumerate(AREA.channels))
        self.bridge.area.return_value = replace(AREA, channels=channels)
        self.bridge.channel_labels.return_value = ("Desk", "Shelf")
        drivers = DriverRegistry()
        register_hue_area(drivers, self.bridge, AREA.id)
        base = f"/api/devices/{DEVICE_ID}"
        async with TestClient(TestServer(create_app(self.config, drivers=drivers))) as client:
            await client.post("/api/discover", json={"driver": "hue_area"})
            info = await (await client.get(base + "/map")).json()
            self.assertEqual(info["placement"]["labels"], ["Desk", "Shelf"])
            self.assertNotIn(AREA.light_ids[0], json.dumps(info))
            body = {"points": [[-0.9, 0, 1], [0.7, 0, 0.4]], "revision": info["placement"]["revision"]}
            for invalid in ({}, {"revision": body["revision"]}, {**body, "points": [1, 2]}):
                self.assertEqual((await client.put(base + "/layout", json=invalid)).status, 400)
            with patch("govee_h6870.engine.placement.atomic_write_json", side_effect=OSError):
                self.assertEqual((await client.put(base + "/layout", json=body)).status, 500)
            self.assertEqual(await (await client.get(base + "/map")).json(), info)
            saved = await (await client.put(base + "/layout", json=body)).json()
            self.assertEqual(saved["source"], "engine")
            self.assertEqual((await client.put(base + "/layout", json=body)).status, 409)
        self.bridge.area.return_value = replace(AREA, channels=(
            replace(channels[1], id=1), replace(channels[0], id=3)))
        self.bridge.channel_labels.return_value = ("Shelf", "Desk")
        async with TestClient(TestServer(create_app(self.config, drivers=drivers))) as client:
            info = await (await client.get(base + "/map")).json()
            self.assertEqual([p["x"] for p in info["leds"]], [0.7, -0.9])
            reset = {"points": None, "revision": info["placement"]["revision"]}
            restored = await (await client.put(base + "/layout", json=reset)).json()
            self.assertEqual(restored["source"], "driver")
            self.assertEqual([p["x"] for p in restored["leds"]], [0, 0])
        self.bridge.set_lights.assert_not_called()
        self.bridge.start.assert_not_called()
        self.bridge.stop.assert_not_called()

    async def test_named_fixture_follows_renumbering_and_flags_replacement(self):
        channels = tuple(replace(ch, members=((AREA.light_ids[0], i),)) for i, ch in enumerate(AREA.channels))
        self.bridge.area.return_value = replace(AREA, channels=channels)
        self.bridge.channel_labels.return_value = ("Desk", "Shelf")
        drivers = DriverRegistry()
        register_hue_area(drivers, self.bridge, AREA.id)
        self.config.auto_discover = True
        async with TestClient(TestServer(create_app(self.config, drivers=drivers))) as client:
            catalog = await (await client.get("/api/displays")).json()
            room, = catalog["devices"]
            self.assertEqual(room["labels"], ["Desk", "Shelf"])
            self.assertNotIn(AREA.light_ids[0], json.dumps(catalog))
            response = await client.post("/api/displays", json={
                "revision": catalog["revision"], "name": "Desk", "kind": "point",
                "outputs": room["outputs"][:1], "points": [[0.1, 0.2, 0.3]],
            })
            self.assertEqual(response.status, 201)
            key = (await response.json())["display_id"]
        self.bridge.area.return_value = replace(AREA, channels=(replace(channels[1], id=1), replace(channels[0], id=5)))
        self.bridge.channel_labels.return_value = ("Books", "Renamed")
        app = create_app(self.config, drivers=drivers)
        async with TestClient(TestServer(app)):
            plan = await app[KEY_RUNTIME].compile_displays([key])
            self.assertEqual(plan.points, ((0.1, 0.2, 0.3),))
            self.assertEqual(plan.routes, ((DEVICE_ID, 2, ((0, 1),)),))
        self.bridge.area.return_value = replace(AREA, channels=(
            replace(channels[0], members=((str(UUID(int=77)), 0),)), channels[1]))
        async with TestClient(TestServer(create_app(self.config, drivers=drivers))) as client:
            catalog = await (await client.get("/api/displays")).json()
            self.assertEqual(catalog["displays"][0]["missing"], [0])
        self.bridge.set_lights.assert_not_called()
        self.bridge.start.assert_not_called()
        self.bridge.stop.assert_not_called()

    def mixed_app(self):
        self.config.builtin_drivers = ["h6870"]
        self.config.devices = [{"device_id": "tree", "ip": "192.0.2.9", "reverse": True},
                               {"driver": "hue_area", "device_id": DEVICE_ID, "reverse": True}]
        drivers = DriverRegistry()
        register_hue_area(drivers, self.bridge, AREA.id)
        lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient")).return_value
        lan.get_status.return_value = {"onOff": 0, "brightness": 100}
        return create_app(self.config, drivers=drivers), lan

    async def test_sendspin_beat_through_bridge_clock_and_both_output_drivers(self):
        self.config.sendspin_enabled = True
        app, lan = self.mixed_app()
        primary = app[KEY_SENDSPIN]
        primary._connection_loop = AsyncMock()  # Keep the real render loop and timed packet queue.
        player = Mock(disconnect=AsyncMock())
        player.is_time_synchronized.return_value = True
        player.compute_play_time.return_value = player.now_us.return_value = 1_000_000
        primary.latency_ms = 0
        url = "/api/spaces/playback"
        async with TestClient(TestServer(app)) as client:
            async def until(state):
                async with asyncio.timeout(4):
                    while (status := await (await client.get(url)).json())["state"] != state:
                        await asyncio.sleep(0.01)
                    return status

            primary._client = player
            primary._on_color(SimpleNamespace(color=SimpleNamespace(primary=(255, 0, 0))))
            await app[KEY_RUNTIME].devices[DEVICE_ID].command({"brightness": 100})
            catalog = await (await client.get("/api/spaces")).json()
            self.assertEqual(catalog["audio_sources"], ["sendspin"])
            area = "device:" + DEVICE_ID
            body = dict(revision=catalog["revision"], display_ids=["device:tree", area],
                        effect="Bass Pulse", audio_source="sendspin", origin_id="device:tree", speed_mps=2,
                        placements={"device:tree": {"position": [0, 0, 0]}, area: {"position": [1.5, -0.5, 0]}})
            for invalid in (dict(body, origin_id=42), dict(body, origin_id="gone"), dict(body, audio_source=None),
                            dict(body, audio_source="unknown"), dict(body, effect="3D: Spin")):
                self.assertEqual((await client.post(url, json=invalid)).status, 400)
            with (patch("govee_h6870.engine.playback.time") as clock,
                  patch("govee_h6870.engine.inputs.time") as inputs):
                clock.monotonic.return_value = 10.5
                inputs.monotonic.return_value = 10.0
                response = await client.post(url, json=body)
                self.assertEqual(response.status, 202)
                armed = await response.json()
                self.assertEqual(armed["state"], "waiting")
                lan.razer_arm.assert_not_called()
                self.bridge.start.assert_not_called()
                beat = SimpleNamespace(timestamp_us=1_000_000, loudness=None, spectrum=None,
                                       peak_strength=None, is_downbeat=True)
                primary._on_visualizer_frames([beat])
                result = await until("playing")
                self.assertEqual(result["session_id"], armed["session_id"])
                self.assertEqual(result["origin_id"], "device:tree")
                self.assertEqual(result["audio_source"], "sendspin")
                player.compute_play_time.assert_called_once_with(beat.timestamp_us)
                self.assertEqual(self.sender.send_colors.call_args.args[0][0], (2, 65535, 0, 0))
                pixels = lan.razer_colors.call_args.args[0]
                self.assertEqual(len(pixels), 243)
                self.assertGreater(max(p[0] for p in pixels), 100)
                self.assertTrue(all(g == b == 0 for _, g, b in pixels))
                primary._on_group_update(SimpleNamespace(playback_state="paused"))
                await until("waiting")
                self.bridge.stop.assert_called_once_with(AREA, "our-app")
                lan.razer_arm.assert_called_with(False)
                beat.is_downbeat = None
                primary._on_visualizer_frames([beat])
                await until("playing")
                self.assertLess(self.sender.send_colors.call_args.args[0][0][1], 5000)
                primary._on_stream_end(None)
                await until("waiting")
                stopped = await client.delete(url, json={"session_id": result["session_id"]})
                self.assertEqual((await stopped.json())["state"], "stopped")

    async def test_live_space_delivers_the_preview_to_h6870_and_hue(self):
        app, lan = self.mixed_app()
        url = "/api/spaces/playback"
        async with TestClient(TestServer(app)) as client:
            catalog = await (await client.get("/api/spaces")).json()
            target = "device:" + DEVICE_ID
            body = dict(revision=catalog["revision"], display_ids=[target, "device:tree"],
                        effect=catalog["wave_effect"], speed_mps=2,
                        placements={target: {"position": [1, 0, 0]}, "device:tree": {"position": [-1, 0, 0]}})
            await app[KEY_RUNTIME].devices[DEVICE_ID].command({"brightness": 100})
            clip = await (await client.post("/api/spaces/preview", json=body)).read()
            self.assertEqual(len(clip), 252 * 3 * 4 * catalog["preview_fps"])
            self.bridge.start.assert_not_called()
            lan.razer_colors.assert_not_called()
            # Freeze only the timeline, leaving both driver schedules and handshakes intact.
            with patch("govee_h6870.engine.playback.time") as clock:
                clock.monotonic.return_value = 42.0
                response = await client.post(url, json=body)
                self.assertEqual(response.status, 202)
                session = await response.json()
                async with asyncio.timeout(4):
                    while (await (await client.get(url)).json())["state"] != "playing":
                        await asyncio.sleep(0.01)
                rgb = [tuple(clip[i:i + 3]) for i in range(0, 252 * 3, 3)]
                self.assertNotEqual(rgb[0], rgb[1])
                self.assertEqual(lan.razer_colors.call_args.args[0], map_250_to_243(rgb[2:][::-1]))
                self.assertEqual(self.sender.send_colors.call_args.args[0], [
                    (ch.id, *(v * 257 for v in color)) for ch, color in zip(AREA.channels, rgb[1::-1])
                ])
                result = await client.delete(url, json={"session_id": session["session_id"]})
                self.assertEqual((await result.json())["state"], "stopped")
            self.bridge.stop.assert_called_once_with(AREA, "our-app")
            lan.razer_arm.assert_called_with(False)

    async def test_named_space_keeps_tree_running_through_hue_sender_loss(self):
        app, _ = self.mixed_app()
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            await engine.devices[DEVICE_ID].command({"sync_source": "sendspin_targets"})
            result = await engine.save_space(dict(name="Test", display_ids=["device:tree", "device:" + DEVICE_ID]),
                                             revision=(await engine.space_catalog())["revision"])
            async with engine.target_audio_input("space:" + result["space_id"]) as channel:
                await channel.push(AudioState(playing=True, bass=1))
                async with asyncio.timeout(3):
                    while channel.status()["state"] == "starting":
                        await asyncio.sleep(.01)
                before = channel.status()
                self.assertEqual(before["state"], "playing", before)
                # Simulate the SDK sender exiting, then transient packet errors
                # on the replacement transport. Only the area should reconnect.
                replacement = Mock(is_connected=True)

                def intermittent(_commands):
                    if replacement.send_colors.call_count <= 3:
                        raise OSError("private")

                replacement.send_colors.side_effect = intermittent
                self.sdk.HueDtlsStreamer.return_value = replacement
                self.sender.is_connected = False
                async with asyncio.timeout(2):
                    while (replacement.send_colors.call_count < 4
                           or channel.status()["frames"][DEVICE_ID] <= before["frames"][DEVICE_ID]):
                        await asyncio.sleep(.01)
                after = channel.status()
                self.assertEqual(after["session_id"], before["session_id"])
                self.assertEqual(after["state"], "playing")
                self.assertEqual(after["delivery_errors"], {"tree": 0, DEVICE_ID: 3})
                self.assertGreater(after["frames"]["tree"], before["frames"]["tree"] + 1)
                self.assertGreater(after["frames"][DEVICE_ID], before["frames"][DEVICE_ID])
                self.assertEqual(self.bridge.start.call_count, 2)
                self.sender.disconnect.assert_called_once()
                replacement.connect.assert_called_once()
                self.assertNotIn("private", str(after))
            replacement.disconnect.assert_called_once()

    async def test_refused_area_does_not_receive_any_restore_commands(self):
        self.config.auto_discover = True
        drivers = DriverRegistry()
        register_hue_area(drivers, self.bridge, AREA.id)
        self.bridge.start.side_effect = OSError("another controller is active")
        app = create_app(self.config, drivers=drivers)
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            revision = (await engine.space_catalog())["revision"]
            await engine.start_space({"display_ids": ["device:" + DEVICE_ID]}, revision=revision)
            async with asyncio.timeout(3):
                while (await engine.space_playback())["state"] != "failed":
                    await asyncio.sleep(0.01)
        self.bridge.start.assert_called_once_with(AREA)
        self.bridge.set_lights.assert_not_called()
        self.bridge.stop.assert_not_called()
        self.sender.send_colors.assert_not_called()

    async def test_mixed_startup_rollback_restores_fast_device_without_touching_refused_hue(self):
        self.config.auto_discover = True
        self.config.devices = [{"driver": "virtual", "device_id": "tree", "pixel_count": 2}]
        drivers = DriverRegistry()
        register_hue_area(drivers, self.bridge, AREA.id)
        waiting, fail = threading.Event(), threading.Event()

        def refuse_area(_area):
            waiting.set()
            if not fail.wait(3):
                raise TimeoutError()
            raise OSError("another controller is active")

        self.bridge.start.side_effect = refuse_area
        app = create_app(self.config, drivers=drivers)
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            tree = engine.devices["tree"]
            await tree.command({"rgb": [10, 20, 30], "brightness": 100})
            before = await tree.virtual_frame()
            revision = (await engine.space_catalog())["revision"]
            started = await engine.start_space(
                {"display_ids": ["device:tree", "device:" + DEVICE_ID]}, revision=revision,
            )
            try:
                async with asyncio.timeout(3):
                    while not (waiting.is_set() and (await engine.space_playback())["frames"]["tree"] >= 1):
                        await asyncio.sleep(0.01)
            finally:
                fail.set()
            async with asyncio.timeout(3):
                while (status := await engine.space_playback())["state"] != "failed":
                    await asyncio.sleep(0.01)
            self.assertEqual(status["session_id"], started["session_id"])
            self.assertEqual(await tree.virtual_frame(), before)
            self.assertFalse(any(d.has_lease(started["session_id"]) for d in engine.manager.ordered_devices()))
        self.bridge.start.assert_called_once_with(AREA)
        self.bridge.set_lights.assert_not_called()
        self.bridge.stop.assert_not_called()
        self.sender.send_colors.assert_not_called()

    async def test_engine_uses_channel_count_and_restores_solid_after_live_input(self):
        self.config.auto_discover = True
        self.config.devices = [{"driver": "virtual", "device_id": "tree", "pixel_count": 37}]
        drivers = DriverRegistry()
        register_hue_area(drivers, self.bridge, AREA.id)
        app = create_app(self.config, drivers=drivers)
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            group = await engine.create_group(name="Mixed", member_ids=["tree", DEVICE_ID])
            self.assertEqual((await group.snapshot())["led_count"], 39)
            target = engine.devices[DEVICE_ID]
            await target.command({"rgb": [0, 255, 0], "brightness": 40})
            async with engine.pixel_input() as pixels:
                room = next(t for t in pixels.targets() if t.id == DEVICE_ID)
                self.assertEqual(room.pixel_count, 2)
                await pixels.push(room, [(255, 0, 0), (0, 0, 255)])
                self.sender.send_colors.assert_called_once_with([(2, 26214, 0, 0), (9, 0, 0, 26214)])
                self.assertEqual((await target.snapshot())["mode"], "ddp")
            self.bridge.stop.assert_called_once_with(AREA, "our-app")
            self.assertEqual((await target.snapshot())["mode"], "color")
            self.bridge.set_lights.assert_called_with(AREA, on=True, brightness=40, xy=(0.2, 0.3))
