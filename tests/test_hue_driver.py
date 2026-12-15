"""Drive the server and engine with synthetic Hue resources and a recording transport."""

import asyncio
from dataclasses import replace
from functools import partial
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
from govee_h6870.engine import AudioState, DisplayLayout, DriverRegistry, EngineConfig
from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.hue import _HueDriver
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


def synthetic_output(bridge, area, reverse=False):
    """Exercise multi-output calibration and group behavior with a recording transport."""
    members = [ch.members for ch in area.channels]
    stable = all(members) and len(set(members)) == len(members)
    points = tuple((x, y, (z + 1) / 2) for x, y, z in (ch.position for ch in area.channels))
    layout = DisplayLayout("area", points, output_ids=tuple(map(str, members)) if stable else (),
                           labels=bridge.channel_labels(area) if stable else ())
    return _HueDriver(hue_control.HueStream(bridge, area), partial(bridge.set_lights, area), layout, reverse)


def register_panel(registry, bridge):
    def validate(config):
        if config.device_id != DEVICE_ID:
            raise ValueError("Unknown test panel")

    registry.register("test_panel", lambda c: synthetic_output(bridge, bridge.area(AREA.id), c.reverse),
                      discover=lambda _: [{"device_id": DEVICE_ID, "name": "Studio"}], validate=validate, options=())


@unittest.skipUnless(find_spec("hue_entertainment"), "optional streaming extra")
class TestHueHost(unittest.IsolatedAsyncioTestCase):
    async def test_hue_only_startup_to_huestream_and_back(self):
        """Run the documented command with only bridge I/O replaced."""
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        keyfile = data / "private/hue-pairing.json"
        KEY.save(keyfile)
        renderer = str(UUID(int=3))
        owner = {"rtype": "device", "rid": str(UUID(int=4))}
        light = {"id": AREA.light_ids[0], "owner": owner, "metadata": {"name": "Shelf"},
                 "on": {"on": False}, "color": {"xy": {"x": .4, "y": .3}},
                 "dimming": {"brightness": 47.83}, "mode": "normal"}
        service = {"id": renderer, "renderer": True, "owner": owner, "segments": {"max_segments": 1},
                   "renderer_reference": {"rtype": "light", "rid": light["id"]}}
        resource = {
            "id": AREA.id, "metadata": {"name": "Studio"}, "status": "inactive",
            "channels": [{"channel_id": 9, "position": {"x": 0, "y": 0, "z": 0},
                          "members": [{"index": 0, "service": {"rtype": "entertainment", "rid": renderer}}]}],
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
                else:
                    light.update(body)
            result = light if "/resource/light" in path else service if path.endswith("/entertainment") else resource
            return {"errors": [], "data": [result]}, KEY.fingerprint, None

        self.enterContext(patch.object(hue_control.bridge, "_request", side_effect=request))
        if hue_control.stream.version("hue-entertainment") == "0.7.0":
            from govee_h6870.hue_control import _dtls

            transport = self.enterContext(patch.object(_dtls, "_Connection"))
        else:
            transport = self.enterContext(patch("hue_entertainment.dtls._DtlsConnection"))
        encoded = asyncio.Event()
        loop = asyncio.get_running_loop()
        transport.return_value.send.side_effect = lambda _: loop.call_soon_threadsafe(encoded.set)
        env = {"H6870_HUE_PAIRING_FILE": str(keyfile)}
        with patch.dict(os.environ, env, clear=True), patch("aiohttp.web.run_app") as run:
            main(["--config", str(data / "options.json"), "--host", "127.0.0.1", "--data-dir", str(data),
                  "--builtin-drivers", "none", "--no-sendspin", "--no-wled", "--ddp-port", "0", "--artnet-port", "0"])
        app, = run.call_args.args
        async with TestClient(TestServer(app)) as client:
            self.assertFalse(app[KEY_RUNTIME].devices)
            response = await client.get("/api/drivers/hue_light/candidates")
            candidate, = (await response.json())["candidates"]
            self.assertEqual(candidate["name"], "Shelf")
            added = await client.post("/api/devices", json={"driver": "hue_light", **candidate})
            self.assertEqual(added.status, 200)
            self.assertEqual(actions, [])
            path = f"/api/devices/{candidate['device_id']}/command"
            self.assertEqual((await client.post(path, json={"rgb": [255, 0, 0]})).status, 200)
            self.assertIn("xy", actions[-1]["color"])
            self.assertEqual((await client.post(path, json={"effect": "3D: Double Helix"})).status, 200)
            await asyncio.wait_for(encoded.wait(), 3)
            packet = transport.return_value.send.call_args.args[0]
            self.assertEqual((packet[16:52], packet[52], len(packet)), (AREA.id.encode(), 9, 59))
            self.assertEqual((await client.post(path, json={"stop_effect": True})).status, 200)
            self.assertEqual(actions[1:3], [{"action": "start"}, {"action": "stop"}])
            self.assertEqual(actions[3]["dynamics"], {"duration": 0})
            self.assertNotEqual(actions[3]["color"], actions[0]["color"])
            self.assertEqual(actions[-1], actions[0])


class TestHueDriver(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.data / "private/hue-pairing.json"
        KEY.save(self.path)
        self.env = {"H6870_HUE_PAIRING_FILE": str(self.path)}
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
        with self.assertRaisesRegex(ValueError, "PAIRING_FILE"):
            _host_drivers({"H6870_HUE_LIGHT_IDS": AREA.id})
        self.assertIn("hue_light", _host_drivers(self.env))
        with patch.dict(sys.modules, {"hue_entertainment": None}):
            with self.assertRaisesRegex(ValueError, "extras"):
                _host_drivers(self.env)
        with self.assertRaisesRegex(ValueError, "UUID"):
            _host_drivers(dict(self.env, H6870_HUE_LIGHT_IDS="../light"))
        self.sdk.HueDtlsStreamer.assert_not_called()

    def test_static_and_stream_lifecycle(self):
        output = synthetic_output(self.bridge, AREA, reverse=True)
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
        output = synthetic_output(self.bridge, AREA)
        output.set_rgb((255, 255, 255), brightness=100)
        self.bridge.set_lights.assert_called_with(AREA, on=True, brightness=100.0, xy=(0.3127, 0.329))
        output.set_brightness(100)
        self.bridge.set_lights.assert_called_with(AREA, brightness=100.0)

    def _make_managed_hue_device(self):
        drivers = DriverRegistry()
        register_panel(drivers, self.bridge)
        manager = DeviceManager({"builtin_drivers": []}, self.data, drivers=drivers)
        self.addCleanup(manager.close_all)
        dev = manager.add_device({"driver": "test_panel", "device_id": DEVICE_ID})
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
        registry = DriverRegistry()
        register_panel(registry, self.bridge)
        app = create_app(self.config, drivers=registry)
        self.bridge.area.assert_not_called()
        async with TestClient(TestServer(app)) as client:
            response = await client.post("/api/discover", json={"driver": "test_panel"})
            self.assertEqual(response.status, 200)
            device, = (await response.json())["devices"]
            self.assertEqual((device["id"], device["name"], device["driver"]), (DEVICE_ID, "Studio", "test_panel"))
            self.assertEqual(device["display_type"], "area")
            self.assertEqual(device["capabilities"]["pixel_count"], 2)
            self.assertFalse(device["capabilities"]["status_readback"])
            layout = await (await client.get(f"/api/devices/{DEVICE_ID}/map")).json()
            self.assertEqual(layout["source"], "driver")
            self.assertEqual([row["z"] for row in layout["leds"]], [0, 0.75])
            for bad in ({"device_id": "another_area"}, {"device_id": DEVICE_ID, "options": {"key": "unsafe"}}):
                result = await client.post("/api/devices", json={"driver": "test_panel", **bad})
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
        register_panel(drivers, self.bridge)
        base = f"/api/devices/{DEVICE_ID}"
        async with TestClient(TestServer(create_app(self.config, drivers=drivers))) as client:
            await client.post("/api/discover", json={"driver": "test_panel"})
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
        register_panel(drivers, self.bridge)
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
                               {"driver": "test_panel", "device_id": DEVICE_ID, "reverse": True}]
        drivers = DriverRegistry()
        register_panel(drivers, self.bridge)
        lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient")).return_value
        lan.get_status.return_value = {"onOff": 0, "brightness": 100}
        return create_app(self.config, drivers=drivers), lan

    def scan_app(self):
        channels = tuple(hue_control.Channel(i, (0, 0, 0), ((AREA.light_ids[0], i),)) for i in range(10))
        self.bridge.area.return_value = replace(AREA, channels=channels)
        self.bridge.channel_labels.return_value = tuple(f"Light {i}" for i in range(10))
        return self.mixed_app()

    async def test_joint_survey_shares_one_clock_and_respects_paired_outputs_and_reversal(self):
        from test_reconstruction import FIXTURES
        app, lan = self.scan_app()
        async with TestClient(TestServer(app)) as client:
            engine = app[KEY_RUNTIME]
            hue = engine.devices[DEVICE_ID]
            revision = (await hue.map_info())["placement"]["revision"]
            await hue.set_layout([[x, y, z / 2] for x, y, z in FIXTURES], revision=revision)
            tree = "device:tree"
            row = await engine.save_space({"display_ids": [tree, "device:" + DEVICE_ID], "name": "Test"},
                                          revision=(await engine.space_catalog())["revision"])
            async with client.ws_connect("/ws/mapper") as ws:
                await ws.send_json(dict(type="start_space_scan", space_id=row["space_id"],
                                        revision=row["revision"], reference=tree, height_m=2.1))
                opening = await ws.receive_json()
                self.assertEqual(opening["calibration_counts"], [243, 10])
                codes = opening["codebook"]["codewords"]
                self.assertEqual(len(codes), 253)
                async with asyncio.timeout(5):
                    while (event := await ws.receive_json())["type"] != "slot" or event["slot"] != 1:
                        self.assertNotEqual(event["type"], "error", event)
                    sent = self.sender.send_colors.call_args.args[0]
                    self.assertEqual([int(b > r) for _, r, _, b in sent], [int(w[0]) for w in codes[243:][::-1]])
                    tree_frame = lan.razer_colors.call_args.args[0]
                    self.assertEqual([int(b > r) for r, _, b in tree_frame], [int(w[0]) for w in codes[:243]])
                    await ws.send_json({"type": "cancel"})
                    while (await ws.receive_json())["type"] != "cancelled":
                        pass
            self.bridge.stop.assert_called_once()
            lan.razer_arm.assert_called_with(False)
            self.assertEqual((await engine.space_catalog())["revision"], row["revision"])

    async def test_scanned_area_is_a_draft_with_replay_and_revision_checked_save(self):
        from test_reconstruction import camera_walk
        from scripts.replay_mapper import replay

        app, lan = self.scan_app()
        url = "/api/devices/" + DEVICE_ID
        async with TestClient(TestServer(app)) as client, client.ws_connect("/ws/mapper") as ws:
            original = await (await client.get(url + "/map")).json()
            revision = original["placement"]["revision"]
            start = dict(type="start_fixtures", device_id=DEVICE_ID, revision=revision)
            await ws.send_json({**start, "revision": "wrong"})
            self.assertEqual((await ws.receive_json())["type"], "error")
            self.bridge.start.assert_not_called()
            await ws.send_json(start)
            opened = await ws.receive_json()
            self.assertEqual(opened["codebook"]["count"], 10)
            async with asyncio.timeout(4):
                while (event := await ws.receive_json())["type"] != "slot" or event["slot"] != 1:
                    self.assertNotEqual(event["type"], "error", event)
                codes = opened["codebook"]["codewords"]
                sent = self.sender.send_colors.call_args.args[0]
                self.assertEqual([int(b > r) for _, r, _, b in sent], [int(word[0]) for word in codes[::-1]])
                for frame in camera_walk():
                    await ws.send_json({"type": "keyframe", **frame})
                await ws.send_json({"type": "finish"})
                while (event := await ws.receive_json())["type"] != "draft":
                    self.assertNotEqual(event["type"], "error", event)
            draft = event["map"]
            self.assertEqual(draft["revision"], revision)
            self.assertEqual(draft["stats"]["measured"], 10)
            self.bridge.start.assert_called_once()
            self.bridge.stop.assert_called_once()
            lan.razer_colors.assert_not_called()
            self.assertEqual(await (await client.get(url + "/map")).json(), original)
            exported = await (await client.get(url + "/map/replay")).json()
            self.assertNotIn("outputs", exported)
            self.assertEqual(replay(exported)["channels"], draft["channels"])
            body = dict(revision=revision, points=[r["point"] for r in draft["channels"]])
            self.assertEqual((await client.put(url + "/layout", json=body)).status, 200)
            self.assertEqual((await client.put(url + "/layout", json=body)).status, 409)

    async def test_rejected_scan_keeps_observations_and_disconnect_stops_beacons(self):
        from test_reconstruction import camera_walk
        app, _ = self.scan_app()
        async with TestClient(TestServer(app)) as client:
            target = app[KEY_RUNTIME].devices[DEVICE_ID]
            original = await target.map_info()
            revision = original["placement"]["revision"]
            self.assertTrue(original["placement"]["fixture_scan"])
            async with target.fixture_scan(revision=revision) as scan:
                for frame in camera_walk(angles=[0, 0, 0, 0]):
                    scan.submit_keyframe(**frame)
                with self.assertRaises(ValueError):
                    await scan.finish()
            self.assertEqual((await target.calibration_replay())["outcome"], "rejected")
            async with client.ws_connect("/ws/mapper") as ws:
                await ws.send_json(dict(type="start_fixtures", device_id=DEVICE_ID, revision=revision))
                self.assertEqual((await ws.receive_json())["type"], "started")
                self.assertEqual((await ws.receive_json())["type"], "slot")
            async with asyncio.timeout(3):
                while (await target.snapshot())["mode"] == "mapper":
                    await asyncio.sleep(.01)
            self.assertFalse((await target.snapshot())["on"])
            self.assertEqual(await target.map_info(), original)
            self.assertEqual((await target.calibration_replay())["outcome"], "rejected")
            await target.update_config({"reverse": False})
            with self.assertRaises(ValueError):
                await target.calibration_replay()

    async def test_fixture_beacons_yield_on_takeover_and_reject_a_stale_revision(self):
        app, _ = self.scan_app()
        async with TestClient(TestServer(app)):
            target = app[KEY_RUNTIME].devices[DEVICE_ID]
            revision = (await target.map_info())["placement"]["revision"]
            async with asyncio.timeout(4), target.fixture_scan(revision=revision) as scan:
                self.assertEqual((await anext(scan.events()))["type"], "slot")
                await target.command({"rgb": [77, 98, 90]})
                events = [event async for event in scan.events()]
                self.assertEqual(events[-1]["type"], "error")
            self.assertEqual((await target.snapshot())["rgb"], [77, 98, 90])
            async with target.fixture_scan(revision=revision) as scan:
                await anext(scan.events())
                await target.set_layout(None, revision=revision)
                with self.assertRaisesRegex(ValueError, "changed"):
                    await scan.finish()
            self.assertEqual(self.bridge.stop.call_count, 2)

    async def test_identify_validates_revision_highlights_reversed_output_and_releases(self):
        channels = tuple(replace(ch, members=((AREA.light_ids[0], i),)) for i, ch in enumerate(AREA.channels))
        self.bridge.area.return_value = area = replace(AREA, channels=channels)
        self.bridge.channel_labels.return_value = ("Desk", "Shelf")
        app, lan = self.mixed_app()
        url = "/api/devices/" + DEVICE_ID
        async with TestClient(TestServer(app)) as client:
            await app[KEY_RUNTIME].devices[DEVICE_ID].command({"brightness": 100})
            revision = (await (await client.get(url + "/map")).json())["placement"]["revision"]
            for bad in (True, -1, 2, 0.0):
                response = await client.post(url + "/identify", json=dict(revision=revision, index=bad))
                self.assertEqual(response.status, 400)
            self.assertEqual((await client.post(url + "/identify", json={})).status, 400)
            stale = await client.post(url + "/identify", json=dict(revision="old", index=0))
            self.assertEqual(stale.status, 409)
            self.bridge.start.assert_not_called()
            response = await client.post(url + "/identify", json=dict(revision=revision, index=0))
            self.assertEqual(await response.json(), {"ok": True})
            self.assertEqual(self.sender.send_colors.call_args.args[0], [
                (2, 0, 0, 0), (9, 180 * 257, 180 * 257, 180 * 257),
            ])
            self.bridge.stop.assert_called_once_with(area, "our-app")
            self.bridge.set_lights.assert_called_with(area, on=False)
            lan.razer_colors.assert_not_called()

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
        register_panel(drivers, self.bridge)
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
        register_panel(drivers, self.bridge)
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
        register_panel(drivers, self.bridge)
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


if __name__ == "__main__":
    unittest.main()
