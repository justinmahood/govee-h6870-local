"""Drive the server and engine with synthetic Hue resources and a recording transport."""

import asyncio
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from aiohttp.test_utils import TestClient, TestServer

from govee_h6870 import hue_control
from govee_h6870.engine import DriverRegistry, EngineConfig
from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.hue import HueAreaDriver, register_hue_area
from govee_h6870.server import KEY_OPTIONS, KEY_RUNTIME, create_app, main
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
