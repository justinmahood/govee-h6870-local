"""Home Assistant compatibility and availability across engine snapshots."""

from importlib.util import find_spec
import json
from pathlib import Path
import unittest
from unittest.mock import patch


def display(row, kind="device"):
    prefix = "device:" if kind == "device" else "display:"
    return {**row, "local_id": row["id"], "id": prefix + row["id"], "kind": kind}


def device_info_field(entity, key):
    # Core represents device info as a dataclass in newer versions and a dict on older ones.
    info = entity.device_info
    return getattr(info, key) if hasattr(info, key) else info[key]


@unittest.skipUnless(find_spec("homeassistant"), "requires Home Assistant Core")
class TestHomeAssistantHealth(unittest.TestCase):
    def test_custom_driver_metadata_and_discovery_follow_reconnects(self):
        from homeassistant.core import HomeAssistant
        from custom_components.wavefront import coordinator
        from custom_components.wavefront.button import WavefrontDiscoverButton
        from custom_components.wavefront.light import WavefrontLight
        from custom_components.wavefront.sensor import WavefrontGeometryMapSensor

        with patch.object(coordinator, "async_get_clientsession"):
            client = coordinator.WavefrontClient(unittest.mock.Mock(spec=HomeAssistant), "http://localhost")
        button = WavefrontDiscoverButton(client)
        panel = {"name": "panel", "label": "RGB panel", "discoverable": True}
        wall = {"id": "wall", "driver": "panel", "sku": "panel", "capabilities": {"status_readback": False}}
        snapshot = {"type": "snapshot", "live_displays": [display(wall)], "drivers": [panel]}
        client._handle_ws_message(snapshot)
        light = WavefrontLight(client, "device:wall")
        geometry = WavefrontGeometryMapSensor(client, "device:wall")
        self.assertTrue(button.available)
        self.assertIsNone(device_info_field(light, "manufacturer"))
        self.assertEqual(device_info_field(light, "model"), "RGB panel")
        self.assertEqual(device_info_field(light, "name"), "RGB panel (wall)")
        self.assertEqual(geometry.native_value, "cone")
        client._handle_ws_message({"type": "live_display_update", "display": display({**wall, "display_type": "area"})})
        self.assertEqual(geometry.native_value, "driver")
        client._handle_ws_message({"type": "live_display_update", "display": display({**wall, "has_camera_map": True})})
        self.assertEqual(geometry.native_value, "camera")
        client._handle_ws_message({**snapshot, "drivers": [{**panel, "discoverable": False}]})
        self.assertFalse(button.available)
        for empty in ([], None):
            client._handle_ws_message({**snapshot, "all_scenes": ["Classic Christmas"]})
            self.assertEqual(client.all_scenes, ["Classic Christmas"])
            client._handle_ws_message({"type": "snapshot", "live_displays": [], "drivers": [], "all_scenes": empty})
            self.assertEqual(client.all_scenes, [])
        self.assertFalse(button.available)
        client._handle_ws_message({"type": "snapshot", "live_displays": [display({"id": "wall"})]})
        self.assertTrue(button.available)
        self.assertEqual(device_info_field(light, "manufacturer"), "Govee")
        self.assertEqual(device_info_field(light, "model"), "H6870")

    def test_light_tracks_snapshot_and_legacy_engine(self):
        from homeassistant.core import HomeAssistant
        from custom_components.wavefront import coordinator
        from custom_components.wavefront.light import WavefrontLight

        from custom_components.wavefront.select import WavefrontSyncSourceSelect

        with patch.object(coordinator, "async_get_clientsession"):
            client = coordinator.WavefrontClient(unittest.mock.Mock(spec=HomeAssistant), "http://localhost")
        legacy = {"id": "tree", "on": True, "brightness": 100, "mode": "white", "kelvin": 3000}
        client._handle_ws_message({"type": "snapshot", "live_displays": [display(legacy)]})
        light = WavefrontLight(client, "device:tree")
        self.assertTrue(light.available)
        self.assertTrue(light.is_on)
        self.assertEqual(light.color_temp_kelvin, 3000)

        current = {**legacy, "reachable": False, "reported_state": {"on": False}}
        client._handle_ws_message({"type": "live_display_update", "display": display(current)})
        self.assertFalse(light.available)
        priority = WavefrontSyncSourceSelect(client, "device:tree")
        self.assertTrue(priority.available)
        self.assertTrue(light.engine_available)
        self.assertFalse(light.is_on)
        self.assertIsNone(light.brightness)
        self.assertTrue(light.extra_state_attributes["engine_power"])

        client._handle_ws_message({"type": "snapshot", "live_displays": []})
        self.assertFalse(light.engine_available)
        self.assertFalse(priority.available)

    def test_virtual_light_and_changing_display_capabilities(self):
        from homeassistant.components.light import ColorMode
        from homeassistant.core import HomeAssistant
        from custom_components.wavefront import coordinator
        from custom_components.wavefront.light import WavefrontLight

        with patch.object(coordinator, "async_get_clientsession"):
            client = coordinator.WavefrontClient(unittest.mock.Mock(spec=HomeAssistant), "http://localhost")
        caps = {"pixel_count": 37, "kelvin_range": None, "onboard_scenes": False, "status_readback": False}
        strand = {
            "id": "short", "driver": "virtual", "sku": "Virtual RGB", "on": True, "brightness": 100,
            "rgb": [5, 6, 7], "reported_state": {}, "capabilities": caps,
        }
        assembled = {"id": "pair", "led_count": 287, "capabilities": {**caps, "pixel_count": 287}}
        client._handle_ws_message({"type": "snapshot", "live_displays": [display(strand), display(assembled, "assembly")]})
        light = WavefrontLight(client, "device:short")
        self.assertTrue(light.is_on)
        self.assertEqual(light.brightness, 255)
        self.assertEqual(light.rgb_color, (5, 6, 7))
        self.assertEqual(light.supported_color_modes, {ColorMode.RGB})
        self.assertIsNone(light.min_color_temp_kelvin)
        self.assertTrue(light.available)
        self.assertEqual(device_info_field(light, "manufacturer"), "Wavefront")
        self.assertEqual(device_info_field(light, "model"), "Virtual RGB")
        client.connected = False
        self.assertFalse(light.available)
        client.connected = True
        client._handle_ws_message({"type": "live_displays_update", "scope": "device", "live_displays": []})
        self.assertFalse(light.available)
        self.assertEqual(light.supported_color_modes, {ColorMode.RGB})
        self.assertIsNone(light.max_color_temp_kelvin)
        canvas = WavefrontLight(client, "display:pair")
        self.assertEqual(canvas.supported_color_modes, {ColorMode.RGB})
        self.assertEqual(canvas.extra_state_attributes["led_count"], 287)
        updated = {**assembled, "capabilities": {"kelvin_range": [2700, 6500]}, "mode": "white"}
        client._handle_ws_message({"type": "live_displays_update", "scope": "assembly",
                                   "live_displays": [display(updated, "assembly")]})
        self.assertEqual(canvas.supported_color_modes, {ColorMode.RGB, ColorMode.COLOR_TEMP})
        self.assertEqual(canvas.color_mode, ColorMode.COLOR_TEMP)
        self.assertEqual((canvas.min_color_temp_kelvin, canvas.max_color_temp_kelvin), (2700, 6500))
        client._handle_ws_message({"type": "live_displays_update", "scope": "assembly",
                                   "live_displays": [display({"id": "pair", "capabilities": None}, "assembly")]})
        self.assertEqual(device_info_field(canvas, "model"), "Unified Canvas")
        self.assertEqual(canvas.supported_color_modes, {ColorMode.RGB})

    def test_multi_strand_hub_and_per_strand_sync_sensor(self):
        from homeassistant.core import HomeAssistant
        from custom_components.wavefront import coordinator
        from custom_components.wavefront.button import WavefrontDiscoverButton
        from custom_components.wavefront.light import WavefrontLight
        from custom_components.wavefront.number import WavefrontMusicLatencyNumber
        from custom_components.wavefront.sensor import WavefrontMusicStatusSensor

        with patch.object(coordinator, "async_get_clientsession"):
            client = coordinator.WavefrontClient(
                unittest.mock.Mock(spec=HomeAssistant),
                "http://localhost",
                entry_id="entry_1",
            )

        s1 = {"id": "s1", "name": "Left", "on": True, "sync_source": "sendspin", "ddp_fps": 0.0}
        s2 = {"id": "s2", "name": "Right", "on": True, "sync_source": "off", "ddp_fps": 0.0}
        client._handle_ws_message(
            {
                "type": "snapshot",
                "live_displays": [display(s1), display(s2)],
                "sendspin": {"enabled": True, "connected": True, "paired": True, "streaming": True, "latency_ms": 150},
                "wled": {"enabled": True},
            }
        )

        # A hub's registry ID is distinct from its Wavefront identifier.
        client.hub_device_id = "hub_registry_id"
        discover = WavefrontDiscoverButton(client, "entry_1")
        latency = WavefrontMusicLatencyNumber(client, "entry_1")
        light1 = WavefrontLight(client, "device:s1")
        self.assertTrue(discover.available)
        self.assertEqual(device_info_field(discover, "name"), "Wavefront Engine")
        self.assertEqual(device_info_field(discover, "manufacturer"), "Wavefront")
        self.assertEqual(device_info_field(discover, "model"), "Engine")
        self.assertEqual(device_info_field(discover, "identifiers"), {client.hub_identifier})
        self.assertEqual(device_info_field(light1, "manufacturer"), "Govee")
        self.assertEqual(latency.native_value, 150.0)
        self.assertEqual(device_info_field(light1, "via_device_id"), client.hub_device_id)

        # Per-strand sync sensor respects sync_source
        sens1 = WavefrontMusicStatusSensor(client, "device:s1")
        sens2 = WavefrontMusicStatusSensor(client, "device:s2")
        self.assertEqual(sens1.native_value, "sendspin_streaming")
        self.assertEqual(sens2.native_value, "disabled")

        # Device inventory changes reorder and prune cleanly
        client._handle_ws_message({"type": "live_displays_update", "scope": "device", "live_displays": [display(s2)]})
        self.assertEqual(list(client.displays), ["device:s2"])
        self.assertTrue(discover.available)

        # The assembled light tracks live display updates and exposes 500-LED metadata
        pair = {
            "id": "twin_trees",
            "name": "Twin Trees",
            "member_ids": ["s1", "s2"],
            "member_names": ["Left", "Right"],
            "led_count": 500,
            "arrangement": "side_by_side",
            "reachable": True,
            "on": True,
            "brightness": 80,
            "mode": "stream",
            "effect": "3D: Rings",
            "effects": ["3D: Rings"],
        }
        client._handle_ws_message({"type": "live_displays_update", "scope": "assembly",
                                   "live_displays": [display(pair, "assembly")]})
        tree_light = WavefrontLight(client, "display:twin_trees")
        self.assertTrue(tree_light.available)
        self.assertTrue(tree_light.is_on)
        self.assertEqual(tree_light.effect, "3D: Rings")
        self.assertEqual(tree_light.extra_state_attributes["led_count"], 500)
        self.assertEqual(device_info_field(tree_light, "manufacturer"), "Wavefront")
        self.assertEqual(device_info_field(tree_light, "via_device_id"), client.hub_device_id)
        for name in ("", None):
            with self.subTest(name=name):
                client._handle_ws_message({"type": "live_displays_update", "scope": "assembly",
                                   "live_displays": [display({**pair, "name": name}, "assembly")]})
                self.assertEqual(device_info_field(tree_light, "name"), "Display (twin_trees)")
        client._handle_ws_message({"type": "live_displays_update", "scope": "assembly",
                                   "live_displays": [display(pair, "assembly")]})
        self.assertEqual(device_info_field(tree_light, "name"), "Twin Trees")

        # Synthetic display music labels must be treated as external effects so turn_on won't HTTP 400
        from custom_components.wavefront.light import _EXTERNAL_EFFECT_PREFIXES

        self.assertTrue("Music (Twin Trees): Spectrum".startswith(_EXTERNAL_EFFECT_PREFIXES))
        self.assertTrue("WLED Sync (Twin Trees): Bars".startswith(_EXTERNAL_EFFECT_PREFIXES))


@unittest.skipUnless(find_spec("homeassistant"), "requires Home Assistant Core")
class TestCoordinator(unittest.IsolatedAsyncioTestCase):
    def make_client(self, devices=(), assemblies=(), live_displays=None):
        from custom_components.wavefront import coordinator

        with patch.object(coordinator, "async_get_clientsession"):
            client = coordinator.WavefrontClient(unittest.mock.Mock(), "http://localhost")
        if live_displays is None:
            live_displays = [display(d) for d in devices] + [display(d, "assembly") for d in assemblies]
        client._handle_ws_message({"type": "snapshot", "live_displays": live_displays})
        return client

    async def test_configured_light_tracks_mixed_state_for_either_geometry_source(self):
        from custom_components.wavefront.light import WavefrontLight

        for source in ("devices", "outputs"):
            row = {"id": "tree", "geometry_source": source, "on": False, "brightness": 10,
                   "member_ids": ["a", "b"], "capabilities": {"kelvin_range": [2000, 6000]},
                   "light_state": {"on": True, "mixed_power": True, "brightness": 50,
                                   "mixed_brightness": True, "mixed_color": True, "kelvin": None, "rgb": None}}
            client = self.make_client(assemblies=[row])
            entity = WavefrontLight(client, "display:tree")
            self.assertTrue(entity.is_on)
            self.assertIn(entity.brightness, (127, 128))
            self.assertTrue(entity.extra_state_attributes["mixed_power"])
            self.assertIsNone(entity.rgb_color)
            row["light_state"] = {"on": True, "brightness": 100, "kelvin": 3400}
            client._handle_ws_message({"type": "live_display_update", "display": display(row, "assembly")})
            self.assertEqual(entity.color_temp_kelvin, 3400)
            self.assertEqual(entity.brightness, 255)
            self.assertEqual(entity.unique_id, "display:tree_light")

    async def test_virtual_tree_and_saved_lights_share_controls_over_http_and_websocket(self):
        import asyncio
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from aiohttp.test_utils import TestClient, TestServer
        from custom_components.wavefront import coordinator
        from custom_components.wavefront.light import WavefrontLight
        from wavefront.engine import EngineConfig
        from wavefront.server import KEY_RUNTIME, create_app

        config = EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": key, "pixel_count": count}
                     for key, count in (("top", 250), ("bottom", 250), ("lamp", 1), ("strip", 1))],
        )
        async with TestClient(TestServer(create_app(config))) as web:
            engine = web.app[KEY_RUNTIME]
            tree = await engine.assemble_display(name="Tree", member_ids=["bottom", "top"])
            catalog = await engine.display_catalog()
            outputs = [d["outputs"][0] for d in catalog["devices"] if d["device_id"] in ("lamp", "strip")]
            saved = await engine.save_display(dict(name="Shelf", kind="cloud", outputs=outputs,
                points=[[0, 0, 0], [1, 0, 1]]), revision=catalog["revision"])
            key = saved["display_id"]
            with patch.object(coordinator, "async_get_clientsession", return_value=web.session):
                client = coordinator.WavefrontClient(unittest.mock.Mock(), str(web.make_url("/")))
            await client.async_fetch_initial()
            for display_id in (tree.display_id, key):
                light = WavefrontLight(client, display_id)
                await light.async_turn_on(brightness=128, rgb_color=(15, 30, 45))
                self.assertTrue(light.is_on)
                self.assertEqual(light.rgb_color, (15, 30, 45))
                # A member changed outside the display after the last solid was saved.
                member = "top" if display_id == tree.display_id else "lamp"
                await engine.devices[member].command({"rgb": [60, 30, 10]})
                await light.async_turn_on(brightness=255)
                self.assertEqual(light.brightness, 255)
                self.assertTrue(light.extra_state_attributes["mixed_color"])
                self.assertEqual((await engine.devices[member].snapshot())["rgb"], [60, 30, 10])
            async with web.ws_connect("/ws") as ws, asyncio.timeout(4):
                client._handle_ws_message(await ws.receive_json())
                response = await web.post(f"/api/displays/{key}/command",
                                          json={"revision": saved["revision"], "brightness": 75})
                self.assertEqual(response.status, 200)
                while client.displays[key]["light_state"]["brightness"] != 75:
                    client._handle_ws_message(await ws.receive_json())
                self.assertEqual(client.displays[tree.display_id]["light_state"]["brightness"], 100)
                await WavefrontLight(client, key).async_turn_off()
                self.assertFalse((await engine.devices["lamp"].snapshot())["on"])
                self.assertTrue((await engine.devices["top"].snapshot())["on"])

    async def test_group_light_opt_in_and_live_catalog_changes(self):
        import asyncio
        from tempfile import TemporaryDirectory
        from aiohttp.test_utils import TestClient, TestServer
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.wavefront import coordinator, light
        from custom_components.wavefront.const import DOMAIN
        from wavefront.engine import EngineConfig
        from wavefront.server import KEY_RUNTIME, create_app

        config = EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": key, "pixel_count": size}
                     for key, size in (("lamp", 1), ("strip", 18), ("panel", 32))],
        )
        async with TestClient(TestServer(create_app(config))) as web, asyncio.timeout(8):
            engine = web.app[KEY_RUNTIME]
            shelf = await engine.assemble_display(name="Shelf", member_ids=["lamp", "strip"])
            await engine.assemble_display(name="Other layout", member_ids=["strip", "lamp"])
            hass = unittest.mock.Mock()
            with patch.object(coordinator, "async_get_clientsession", return_value=web.session):
                client = coordinator.WavefrontClient(hass, str(web.make_url("/")))
            await client.async_fetch_initial()
            hass.data = {DOMAIN: {"entry": client}}
            entities = []
            await light.async_setup_entry(hass, unittest.mock.Mock(entry_id="entry"), entities.extend)
            def enabled():
                return {e.unique_id for e in entities if e.entity_registry_enabled_default}

            self.assertEqual(enabled(), {f"{shelf.display_id}_light", "panel_light"})
            async with web.ws_connect("/ws") as ws:
                client._handle_ws_message(await ws.receive_json())
                await engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 1})
                while "desk_light" not in {e.unique_id for e in entities}:
                    client._handle_ws_message(await ws.receive_json())
                self.assertIn("desk_light", enabled())
                space = await engine.save_space({"name": "Study", "display_ids": [shelf.display_id, "device:panel"]},
                                                revision=(await engine.space_catalog())["revision"])
                while not client.spaces:
                    client._handle_ws_message(await ws.receive_json())
                group, = [e for e in entities if isinstance(e, light.WavefrontSpaceLight)]
                self.assertFalse(group.entity_registry_enabled_default)
                self.assertTrue(group.available)
                await group.async_turn_on(brightness=128, rgb_color=(10, 20, 30))
                while group.rgb_color != (10, 20, 30):
                    client._handle_ws_message(await ws.receive_json())
                self.assertTrue(group.is_on)
                self.assertIn(group.brightness, (127, 128))
                self.assertFalse((await engine.devices["desk"].snapshot())["on"])
                changed = await engine.save_space({"name": "Desk", "display_ids": ["device:lamp", "device:desk"]},
                                                  revision=space["revision"], space_id=space["space_id"])
                with self.assertRaises(HomeAssistantError):
                    await group.async_turn_off()
                while client.spaces["space:" + space["space_id"]]["member_ids"] != ["lamp", "desk"]:
                    client._handle_ws_message(await ws.receive_json())
                self.assertEqual(group.name, "Desk")
                await group.async_turn_off()
                self.assertTrue((await engine.devices["strip"].snapshot())["on"])
                self.assertFalse((await engine.devices["lamp"].snapshot())["on"])
                await engine.delete_space(space["space_id"], revision=changed["revision"])
                while client.spaces:
                    client._handle_ws_message(await ws.receive_json())
                self.assertFalse(group.available)
                self.assertEqual(len([e for e in entities if isinstance(e, light.WavefrontSpaceLight)]), 1)

    async def test_control_session_and_home_assistant_share_live_state_across_reconnect(self):
        import asyncio
        from tempfile import TemporaryDirectory

        from aiohttp.test_utils import TestClient, TestServer
        from custom_components.wavefront import coordinator
        from custom_components.wavefront.button import WavefrontStopEffectButton
        from custom_components.wavefront.light import WavefrontLight
        from custom_components.wavefront.number import WavefrontSpeedNumber
        from custom_components.wavefront.select import WavefrontPaletteSelect
        from wavefront.engine import EngineConfig
        from wavefront.server import KEY_RUNTIME, create_app

        config = EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": key, "pixel_count": 250} for key in ("a", "b")],
        )
        async with TestClient(TestServer(create_app(config))) as web, asyncio.timeout(8):
            engine = web.app[KEY_RUNTIME]
            tree = await engine.assemble_display(name="MEGATREE", member_ids=["a", "b"])
            key = tree.display_id
            await tree.command({"rgb": [12, 34, 56], "speed": 65, "palette": "Christmas Classic"})
            with patch.object(coordinator, "async_get_clientsession", return_value=web.session):
                client = coordinator.WavefrontClient(unittest.mock.Mock(), str(web.make_url("/")))
            await client.async_fetch_initial()
            light, speed, palette = (cls(client, key) for cls in (
                WavefrontLight, WavefrontSpeedNumber, WavefrontPaletteSelect))
            async with web.ws_connect("/ws") as ws:
                client._handle_ws_message(await ws.receive_json())
                path = f"/api/displays/{key}"
                body = {"revision": (await engine.display_catalog())["revision"], "effect": "3D: Spin"}
                session = await (await web.post(path + "/playback", json=body)).json()
                while light.effect != "3D: Spin":
                    client._handle_ws_message(await ws.receive_json())
                self.assertEqual(light.extra_state_attributes["engine_source"], "playback")
                self.assertEqual(light.extra_state_attributes["engine_target_id"], key)
                self.assertEqual((speed.native_value, palette.current_option), (50, "Default"))
                await web.patch("/api/playback", json={"session_id": session["session_id"],
                    "effect": "3D: Spin", "style": {"palette": "Aurora", "speed": 32}})
                while speed.native_value != 32:
                    client._handle_ws_message(await ws.receive_json())
                self.assertEqual(palette.current_option, "Aurora")
            async with web.ws_connect("/ws") as ws:
                client._handle_ws_message(await ws.receive_json())
                self.assertEqual((light.effect, speed.native_value), ("3D: Spin", 32))
                await light.async_turn_on(effect="3D: Rings", brightness=128)
                await speed.async_set_native_value(73)
                await palette.async_select_option("Winter Ice")
                active = await (await web.get("/api/playback")).json()
                self.assertEqual(session["session_id"], active["session_id"])
                self.assertEqual((active["effect"], active["style"]["speed"], active["style"]["palette"]),
                                 ("3D: Rings", 73, "Winter Ice"))
                levels = (await (await web.get("/api/devices")).json())["display_states"][key]
                self.assertEqual((levels["effect"], levels["speed"], levels["palette"]),
                                 ("3D: Rings", 73, "Winter Ice"))
                dim = await web.post(path + "/command", json={"revision": body["revision"], "brightness": 89})
                self.assertEqual(dim.status, 200)
                await WavefrontStopEffectButton(client, key).async_press()
                self.assertEqual((light.effect, speed.native_value, palette.current_option),
                                 ("off", 65, "Christmas Classic"))
                self.assertEqual(client.displays[key]["light_state"]["brightness"], 89)
                self.assertEqual((await engine.playback_status())["state"], "stopped")
                await light.async_turn_on(effect="3D: Spin")
                self.assertEqual(client.displays[key]["light_state"]["brightness"], 89)
                stale = await web.post(path + "/live/command", json={
                    "if_control": session["session_id"], "stop_effect": True})
                self.assertEqual(stale.status, 409)
                self.assertEqual((await tree.snapshot())["effect"], "3D: Spin")

    async def test_degraded_tree_survives_reconnect_and_stops_from_either_client(self):
        import asyncio
        from tempfile import TemporaryDirectory
        from aiohttp.test_utils import TestClient, TestServer
        from custom_components.wavefront import coordinator
        from custom_components.wavefront.button import WavefrontStopEffectButton
        from custom_components.wavefront.light import WavefrontLight
        from wavefront.engine import EngineConfig
        from wavefront.server import KEY_RUNTIME, create_app

        config = EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[dict(driver="virtual", device_id=k, pixel_count=250) for k in ("upper", "lower")],
        )
        async with TestClient(TestServer(create_app(config))) as web, asyncio.timeout(8):
            engine = web.app[KEY_RUNTIME]
            tree = await engine.assemble_display(name="Tree", member_ids=["upper", "lower"])
            key = tree.display_id
            path = f"/api/displays/{key}"
            revision = (await engine.display_catalog())["revision"]
            await tree.command({"rgb": [12, 34, 56]})
            with patch.object(coordinator, "async_get_clientsession", return_value=web.session):
                client = coordinator.WavefrontClient(unittest.mock.Mock(), str(web.make_url("/")))
            upper, lower = (d._output for d in engine.manager.ordered_devices())
            for start_in_ha in (True, False):
                await client.async_fetch_initial()
                light = WavefrontLight(client, key)
                if start_in_ha:
                    await light.async_turn_on(effect="3D: Spin")
                else:
                    response = await web.post(path + "/live/command", json={"effect": "3D: Spin"})
                    self.assertEqual(response.status, 200)
                while not all(d.frame_source for d in engine.manager.ordered_devices()):
                    await asyncio.sleep(.01)
                with patch.object(upper, "write_frame", side_effect=OSError("offline")):
                    while not (await tree.snapshot())["control"]["failed_members"]:
                        await asyncio.sleep(.01)
                    async with web.ws_connect("/ws") as ws:
                        client._handle_ws_message(await ws.receive_json())
                    controls = (await (await web.get("/api/devices")).json())["display_states"][key]["control"]
                    self.assertEqual(controls["failed_members"], ["upper"])
                    self.assertEqual(light.effect, "3D: Spin")
                    self.assertEqual(light.extra_state_attributes["engine_failed_members"], ["upper"])
                    self.assertEqual(client.displays[key]["control"]["guard"], controls["guard"])
                    if start_in_ha:
                        result = await web.post(path + "/command", json={"brightness": 42, "revision": revision})
                        self.assertEqual(result.status, 200)
                    else:
                        await light.async_turn_on(brightness=107)
                    self.assertEqual((await tree.snapshot())["light_state"]["brightness"], 42)
                    with patch.object(lower, "set_rgb", wraps=lower.set_rgb) as restore:
                        if start_in_ha:
                            response = await web.post(path + "/live/command", json={
                                "stop_effect": True, "if_control": controls["guard"]})
                            self.assertEqual(response.status, 200)
                        else:
                            await WavefrontStopEffectButton(client, key).async_press()
                        restore.assert_called_once()
                    stopped = await tree.snapshot()
                    self.assertEqual(stopped["control"]["mode"], "idle")
                    self.assertEqual(stopped["light_state"]["brightness"], 42)

    async def test_take_control_requires_one_exact_destination_and_never_follows_a_replacement(self):
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.wavefront import _async_take_control, dr, er
        from custom_components.wavefront.const import DOMAIN

        key = "device:lamp"
        owner = dict(mode="external", owner_target_id=key, actions=["take_control"],
                     guard="guard", control_session_id="session")
        client = self.make_client(devices=[{"id": "lamp", "control": owner}])
        client._async_post_json = unittest.mock.AsyncMock(return_value=dict(
            target_id=key, local="reclaimed", control_session_id="session", departure="not_applicable"))
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        with patch.object(dr, "async_get"), patch.object(er, "async_get"):
            for data in ({}, {"entity_id": []}, {"area_id": "room"}, {"device_id": ["a", "b"]}):
                with self.assertRaises(HomeAssistantError):
                    await _async_take_control(hass, unittest.mock.Mock(data=data))
            client._async_post_json.assert_not_called()
            await _async_take_control(hass, unittest.mock.Mock(data={"device_id": key}))
        client._async_post_json.assert_awaited_once_with("/api/control/take", dict(
            target_id=key, if_control="guard", control_session_id="session"))
        client.displays[key]["control"] = dict(owner, owner_target_id="space:room", guard=None, actions=[])
        client.spaces["space:room"] = {"member_ids": ["lamp"]}
        client.async_read_info = unittest.mock.AsyncMock(return_value={"external_controls": [
            dict(owner, owner_target_id="space:room", device_ids=["lamp"], control_session_id="new")]})
        for target in (key, "space:room"):
            with self.assertRaises(HomeAssistantError):
                await client.async_take_control(target)
        self.assertEqual(client._async_post_json.await_count, 1)

    async def test_stop_broadcast_skips_other_names_for_the_same_outputs(self):
        from custom_components.wavefront import _async_dispatch_targets
        from custom_components.wavefront.const import DOMAIN

        control = {"mode": "direct", "owner_target_id": "display:tree",
                   "actions": ["stop"], "guard": "tree-run"}
        client = self.make_client(
            devices=[{"id": "left"}, {"id": "right"}, {"id": "music", "mode": "music"}],
            assemblies=[{"id": "alias", "member_ids": ["left", "right"], "mode": "shared"},
                        {"id": "tree", "member_ids": ["left", "right"], "mode": "mixed", "control": control}],
        )
        client.async_stop_effects = unittest.mock.AsyncMock()
        # The alternate layout is primary. The degraded display owns playback.
        client.primary_ids = {"display:alias", "device:music"}
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        await _async_dispatch_targets(hass, unittest.mock.Mock(data={}), {"stop_effect": True})
        client.async_stop_effects.assert_awaited_once_with([
            {"target_id": "display:tree", "if_control": "tree-run"}])
        await _async_dispatch_targets(hass, unittest.mock.Mock(data={"entity_id": []}), {"stop_effect": True})
        self.assertEqual(client.async_stop_effects.await_count, 1)

    async def test_real_stop_broadcast_preserves_idle_light_and_replacement(self):
        import asyncio
        from contextlib import ExitStack
        from tempfile import TemporaryDirectory
        from aiohttp.test_utils import TestClient, TestServer
        from custom_components.wavefront import _async_dispatch_targets, coordinator
        from custom_components.wavefront.const import DOMAIN
        from wavefront.engine import EngineConfig
        from wavefront.server import KEY_RUNTIME, create_app

        config = EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": key, "pixel_count": 12} for key in ("a", "b", "lamp")],
        )
        async with TestClient(TestServer(create_app(config))) as web, asyncio.timeout(8):
            engine = web.app[KEY_RUNTIME]
            tree = await engine.assemble_display(name="Tree", member_ids=["a", "b"])
            await engine.assemble_display(name="Alias", member_ids=["a", "b"])
            lamp = engine.devices["lamp"]
            await lamp.command({"on": False})
            await tree.command({"effect": "3D: Spin"})
            with patch.object(coordinator, "async_get_clientsession", return_value=web.session):
                client = coordinator.WavefrontClient(unittest.mock.Mock(), str(web.make_url("/")))
            await client.async_fetch_initial()
            hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
            with ExitStack() as stack:
                output = engine.manager.devices["lamp"]._output
                calls = [stack.enter_context(patch.object(output, name, wraps=getattr(output, name)))
                         for name in ("set_power", "set_brightness", "set_rgb", "ensure_stream", "write_frame")]
                await _async_dispatch_targets(hass, unittest.mock.Mock(data={}), {"stop_effect": True})
                self.assertEqual((await tree.snapshot())["mode"], "off")
                self.assertFalse(any(d.on for d in engine.manager.ordered_devices()))
                # HA still holds the first run's guard.
                await tree.command({"effect": "3D: Rings"})
                await _async_dispatch_targets(hass, unittest.mock.Mock(data={}), {"stop_effect": True})
                self.assertEqual((await tree.snapshot())["effect"], "3D: Rings")
                self.assertFalse((await lamp.snapshot())["on"])
                for call in calls:
                    call.assert_not_called()

    async def test_default_actions_use_primary_displays_and_keep_compatible_hardware(self):
        from custom_components.wavefront import _resolve_targets
        from custom_components.wavefront.const import DOMAIN

        client = self.make_client(
            devices=[{"id": key} for key in ("a", "b", "c")],
            assemblies=[{"id": key, "member_ids": ["a", "b"]} for key in ("main", "copy")],
        )
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        client.primary_ids = {"display:main", "device:c"}
        call = unittest.mock.Mock(data={})
        self.assertEqual(_resolve_targets(hass, call, stopping=True), [])
        for kwargs in ({}, {"require_scenes": True}):
            self.assertCountEqual(_resolve_targets(hass, call, **kwargs),
                                  [(client, "display:main"), (client, "device:c")])
        client.displays["display:main"]["capabilities"] = {"onboard_scenes": False}
        client.displays["device:b"]["capabilities"] = {"onboard_scenes": False}
        self.assertCountEqual(_resolve_targets(hass, call, require_scenes=True),
                              [(client, "device:a"), (client, "device:c")])

    async def test_initial_driver_catalog_precedes_websocket_updates(self):
        from homeassistant.core import HomeAssistant
        from custom_components.wavefront import coordinator

        panel = {"name": "panel", "label": "RGB panel", "discoverable": False}
        with patch.object(coordinator, "async_get_clientsession") as session:
            client = coordinator.WavefrontClient(unittest.mock.Mock(spec=HomeAssistant), "http://localhost")

        def response(payload):
            request = unittest.mock.MagicMock()
            request.__aenter__.return_value = unittest.mock.Mock(
                status=200, json=unittest.mock.AsyncMock(return_value=payload),
            )
            return request

        session.return_value.get.side_effect = [response({"drivers": [panel], "live_displays": []}), response({"scenes": []})]
        await client.async_fetch_initial()
        self.assertEqual(client.drivers, {"panel": panel})
        self.assertFalse(client.supports_discovery)
        client._handle_ws_message({"type": "snapshot", "live_displays": [], "drivers": [{**panel, "discoverable": True}]})
        self.assertTrue(client.supports_discovery)

    async def test_scene_select_requires_support_and_defaults_to_enabled_on_legacy_engines(self):
        from homeassistant.core import HomeAssistant
        from custom_components.wavefront import coordinator, select
        from custom_components.wavefront.const import DOMAIN

        hass = unittest.mock.Mock(spec=HomeAssistant)
        with patch.object(coordinator, "async_get_clientsession"):
            client = coordinator.WavefrontClient(hass, "http://localhost")
        hass.data = {DOMAIN: {"entry": client}}
        client._handle_ws_message({"type": "snapshot", "live_displays": [
            display({"id": "old"}), display({"id": "short", "capabilities": {"onboard_scenes": False}}),
        ]})
        entities = []
        await select.async_setup_entry(hass, unittest.mock.Mock(entry_id="entry"), entities.extend)
        scenes = [e._registry_id for e in entities if isinstance(e, select.WavefrontAllScenesSelect)]
        self.assertEqual(scenes, ["old"])
        for name, supported in (("preview", False), ("tree", True)):
            client._handle_ws_message({"type": "live_display_update", "display": display({
                "id": name, "capabilities": {"onboard_scenes": supported},
            })})
        self.assertEqual([e._registry_id for e in entities if isinstance(e, select.WavefrontAllScenesSelect)],
                         ["old", "tree"])
        self.assertIn("preview", [e._registry_id for e in entities])

    async def test_scene_broadcast_includes_hardware_in_mixed_display_and_checks_explicit_targets(self):
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.wavefront import _async_dispatch_targets, dr, er
        from custom_components.wavefront.const import DOMAIN

        rgb_only = {"capabilities": {"onboard_scenes": False}}
        client = self.make_client(devices=[{"id": "left"}, {"id": "right", **rgb_only}],
                                  assemblies=[{"id": "pair", "member_ids": ["left", "right"], **rgb_only}])
        client.async_send_display_command = unittest.mock.AsyncMock()
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        scene = {"scene": "Classic Christmas"}
        await _async_dispatch_targets(hass, unittest.mock.Mock(data={}), scene)
        client.async_send_display_command.assert_awaited_once_with("device:left", scene)

        call = unittest.mock.Mock(data={"device_id": ["left", "right"]})
        with patch.object(dr, "async_get"), patch.object(er, "async_get"):
            with self.assertRaisesRegex(HomeAssistantError, "right does not support"):
                await _async_dispatch_targets(hass, call, scene)
        client.async_send_display_command.assert_awaited_once()
        client.async_send_display_command.reset_mock()
        await _async_dispatch_targets(hass, unittest.mock.Mock(data={}), {"stop_effect": True})
        client.async_send_display_command.assert_not_awaited()

    async def test_scene_collections_filter_before_display_dedup_but_explicit_targets_still_fail(self):
        from types import SimpleNamespace
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.wavefront import _async_dispatch_targets, dr, er
        from custom_components.wavefront.const import DOMAIN

        rgb_only = {"capabilities": {"onboard_scenes": False}}
        client = self.make_client(devices=[{"id": "tree"}, {"id": "desk", **rgb_only}],
                                  assemblies=[{"id": "pair", "member_ids": ["tree", "desk"], **rgb_only}])
        client.async_send_display_command = unittest.mock.AsyncMock()
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        devices = {
            key: SimpleNamespace(id=key, identifiers={(DOMAIN, name)}, area_id="room", labels=set())
            for key, name in (("a", "tree"), ("b", "desk"), ("c", "display:pair"))
        }
        entities = {
            f"light.{key}": SimpleNamespace(device_id=key, platform=DOMAIN, area_id=None, labels={"holiday"})
            for key in devices
        }
        dev_reg = SimpleNamespace(devices=devices, async_get=devices.get)
        ent_reg = SimpleNamespace(entities=entities, async_get=entities.get)
        with patch.object(dr, "async_get", return_value=dev_reg), patch.object(er, "async_get", return_value=ent_reg):
            for data in ({"area_id": "room"}, {"label_id": "holiday"}, {"device_id": "tree", "area_id": "room"}):
                for payload in ({"scene": "Classic Christmas"}, {"scene": "Custom", "custom_colors": [[1, 2, 3]]}):
                    await _async_dispatch_targets(hass, SimpleNamespace(data=data), payload)
                    client.async_send_display_command.assert_awaited_once_with("device:tree", payload)
                    client.async_send_display_command.reset_mock()
            for data in ({"device_id": "display:pair"}, {"device_id": "c", "label_id": "holiday"},
                         {"entity_id": "light.b", "area_id": "room"}, {"entity_id": "light.c"}):
                with self.assertRaisesRegex(HomeAssistantError, "does not support"):
                    await _async_dispatch_targets(hass, SimpleNamespace(data=data), {"scene": "Custom"})
        client.async_send_display_command.assert_not_awaited()

    async def test_command_delivery_errors_reach_home_assistant(self):
        from homeassistant.exceptions import HomeAssistantError

        client = self.make_client(devices=[{"id": "tree"}], assemblies=[{"id": "tree"}])
        response = client.session.post.return_value.__aenter__.return_value
        response.status = 502
        for key, message in (("device:tree", "Command failed for tree"), ("display:tree", "Failed on left")):
            response.json = unittest.mock.AsyncMock(return_value={"error": message, "members": {"failed": ["left"]}})
            with self.assertRaisesRegex(HomeAssistantError, message):
                await client.async_send_display_command(key, {"brightness": 41})

    async def test_display_platforms_keep_registry_ids_and_controls_across_upgrade(self):
        from custom_components.wavefront import button, light, number, select, sensor
        from custom_components.wavefront.const import DOMAIN

        client = self.make_client(devices=[{"id": "tree"}], assemblies=[{"id": "tree", "member_ids": ["a", "b"]}])
        entry = unittest.mock.Mock(entry_id="entry")
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        entities = []
        for platform in (button, light, number, select, sensor):
            await platform.async_setup_entry(hass, entry, entities.extend)

        shared = {"light", "speed", "stop_effect", "palette", "music_visualizer", "sync_source"}
        hardware = {"stream_fps", "music_sensitivity", "music_smoothing", "all_scenes",
                    "mode", "ddp_fps", "music_status", "geometry_map"}
        expected = (
            {"entry_discover", "entry_reconnect_sendspin", "entry_music_latency_ms"}
            | {"tree_" + suffix for suffix in shared | hardware}
            | {"display:tree_" + suffix for suffix in shared}
        )
        self.assertCountEqual([entity.unique_id for entity in entities], expected)
        by_id = {entity.unique_id: entity for entity in entities}
        tree = by_id["display:tree_light"]
        self.assertEqual(device_info_field(tree, "identifiers"), {(DOMAIN, "display:tree")})
        self.assertEqual(device_info_field(by_id["tree_light"], "identifiers"), {(DOMAIN, "tree")})
        self.assertEqual(tree.extra_state_attributes["member_ids"], ["a", "b"])

        rows = list(client.displays.values())
        client._handle_ws_message({"type": "snapshot", "live_displays": rows[:1]})
        self.assertFalse(tree.available)
        self.assertTrue(by_id["tree_light"].available)
        client._handle_ws_message({"type": "snapshot", "live_displays": rows})
        self.assertTrue(tree.available)
        self.assertCountEqual([entity.unique_id for entity in entities], expected)
        self.assertIs(type(tree), type(by_id["tree_light"]))
        client._handle_ws_message({"type": "live_display_update", "display": {**rows[1], "reachable": False}})
        self.assertFalse(tree.available)
        self.assertTrue(by_id["display:tree_sync_source"].available)
        client._handle_ws_message({"type": "live_display_update", "display": rows[1]})
        self.assertTrue(tree.available)

        send = client.async_send_display_command = unittest.mock.AsyncMock()
        await tree.async_turn_on(effect="Music (Tree): Bars")
        await by_id["display:tree_speed"].async_set_native_value(23)
        await by_id["display:tree_palette"].async_select_option("Default")
        await by_id["display:tree_music_visualizer"].async_select_option("Beat Scroll")
        await by_id["display:tree_sync_source"].async_select_option("off")
        await by_id["display:tree_stop_effect"].async_press()
        await by_id["tree_light"].async_turn_off()
        self.assertEqual(send.await_args_list, [
            unittest.mock.call("display:tree", {"on": True}),
            unittest.mock.call("display:tree", {"speed": 23}),
            unittest.mock.call("display:tree", {"palette": "Default"}),
            unittest.mock.call("display:tree", {"music_visualizer": "Beat Scroll"}),
            unittest.mock.call("display:tree", {"sync_source": "off"}),
            unittest.mock.call("display:tree", {"stop_effect": True}),
            unittest.mock.call("device:tree", {"on": False}),
        ])
        client._handle_ws_message({"type": "live_display_update", "display": {
            "id": "display:other", "local_id": "other", "kind": "assembly",
        }})
        self.assertCountEqual([entity.unique_id for entity in entities], expected | {"display:other_" + s for s in shared})
        for call in entry.async_on_unload.call_args_list:
            call.args[0]()
        count = len(entities)
        client._handle_ws_message({"type": "live_display_update", "display": display({"id": "late"})})
        self.assertEqual(len(entities), count)

    async def test_display_inventory_upgrade_reconnect_and_scoped_removal(self):
        from homeassistant.exceptions import HomeAssistantError

        client = self.make_client(devices=[{"id": "tree"}], assemblies=[{"id": "tree"}])
        post = client._async_post_json = unittest.mock.AsyncMock(return_value={"display": display({"id": "tree", "on": True}, "assembly")})
        await client.async_send_display_command("display:tree", {"on": True})
        post.assert_awaited_once_with("/api/displays/display%3Atree/live/command", {"on": True})
        self.assertTrue(client.displays["display:tree"]["on"])
        self.assertNotIn("on", client.displays["device:tree"])
        added = []
        remove = client.add_new_display_listener(lambda d: added.append(d["id"]))
        rows = list(client.displays.values())
        client._handle_ws_message({"type": "snapshot", "live_displays": rows})
        self.assertEqual(added, [])
        post.return_value = {"display": rows[1], "token": "opaque"}
        result = await client.async_arm_speech("display:tree")
        self.assertEqual(result["token"], "opaque")
        post.assert_awaited_with("/api/displays/display%3Atree/live/speech/arm", {"mood": "cheerful", "ttl_s": 25.0})
        client._handle_ws_message({"type": "live_displays_update", "scope": "assembly", "live_displays": []})
        self.assertEqual(list(client.displays), ["device:tree"])
        post.reset_mock()
        with self.assertRaisesRegex(HomeAssistantError, "Unknown"):
            await client.async_send_display_command("display:tree", {"on": False})
        post.assert_not_awaited()
        client._handle_ws_message({"type": "live_display_update", "display": rows[1]})
        self.assertEqual(added, ["display:tree"])
        remove()
        client._handle_ws_message({"type": "snapshot", "live_displays": [display({"id": "new"})]})
        self.assertEqual(added, ["display:tree"])
        self.assertEqual(list(client.displays), ["device:new"])
        post.return_value = {"display": display({"id": "new"})}
        await client.async_arm_speech("device:new", disarm=True, token="opaque")
        post.assert_awaited_once_with("/api/displays/device%3Anew/live/speech/arm", {"disarm": True, "token": "opaque"})

    async def test_late_display_reply_cannot_replace_a_recreated_target_or_retry_on_an_alias(self):
        from homeassistant.exceptions import HomeAssistantError

        row = {"id": "display:tree", "local_id": "tree", "kind": "assembly"}
        client = self.make_client(live_displays=[row])

        async def recreate(*args):
            client._handle_ws_message({"type": "live_displays_update", "scope": "assembly", "live_displays": []})
            client._handle_ws_message({"type": "live_display_update", "display": {**row, "name": "New"}})
            return {"display": {**row, "name": "Previous"}}

        post = client._async_post_json = unittest.mock.AsyncMock(side_effect=recreate)
        await client.async_send_display_command(row["id"], {"on": True})
        self.assertEqual(client.displays[row["id"]]["name"], "New")
        post.reset_mock()
        post.side_effect = HomeAssistantError("Unknown display")
        with self.assertRaisesRegex(HomeAssistantError, "Unknown display"):
            await client.async_send_display_command(row["id"], {"on": False})
        post.assert_awaited_once_with("/api/displays/display%3Atree/live/command", {"on": False})

    async def test_exact_display_ids_registry_aliases_and_covered_members(self):
        from types import SimpleNamespace
        from custom_components.wavefront import _resolve_targets, dr, er
        from custom_components.wavefront.const import DOMAIN

        client = self.make_client(devices=[{"id": "tree"}, {"id": "left"}],
                                  assemblies=[{"id": "tree", "member_ids": ["left"]}])
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        devices = {
            key: SimpleNamespace(identifiers={(DOMAIN, name)}) for key, name in (("ha1", "display:tree"), ("ha2", "tree"))
        }
        with patch.object(dr, "async_get", return_value=SimpleNamespace(async_get=devices.get)), patch.object(er, "async_get"):
            def resolve(*keys):
                return [key for _, key in _resolve_targets(hass, SimpleNamespace(data={"device_id": keys}))]
            self.assertEqual(resolve("tree", "device:tree", "ha2"), ["device:tree"])
            self.assertEqual(resolve("display:tree", "ha1", "left"), ["display:tree"])
            self.assertEqual(resolve("display:tree", "device:tree"), ["display:tree", "device:tree"])
            client._handle_ws_message({"type": "live_displays_update", "scope": "device", "live_displays": []})
            self.assertEqual(resolve("ha2", "device:tree", "tree", "group_tree"), [])

    async def test_speech_disarms_previous_display_if_next_arm_fails(self):
        from custom_components.wavefront import _async_register_services
        from custom_components.wavefront.const import DOMAIN, SERVICE_SPEAK
        from homeassistant.exceptions import HomeAssistantError

        client = self.make_client(devices=[{"id": "a"}, {"id": "b"}])
        client.async_arm_speech = unittest.mock.AsyncMock(side_effect=[
            {"token": "opaque"}, HomeAssistantError("busy"), {},
        ])
        hass = unittest.mock.Mock(data={DOMAIN: {"entry": client}})
        hass.services.has_service.return_value = False
        _async_register_services(hass)
        speak = next(c.args[2] for c in hass.services.async_register.call_args_list if c.args[1] == SERVICE_SPEAK)
        with self.assertRaisesRegex(HomeAssistantError, "busy"):
            await speak(unittest.mock.Mock(data={"message": "hello", "media_player_entity_id": "media_player.test",
                                                 "tts_entity_id": "tts.test"}))
        client.async_arm_speech.assert_awaited_with("device:a", disarm=True, token="opaque")

    async def test_config_flow_creates_wavefront_engine_entry_title(self):
        from custom_components.wavefront.config_flow import WavefrontConfigFlow
        from custom_components.wavefront.const import CONF_URL

        flow = WavefrontConfigFlow()
        flow.hass = unittest.mock.Mock()
        flow._async_validate_url = unittest.mock.AsyncMock(return_value=None)
        flow.async_set_unique_id = unittest.mock.AsyncMock()
        flow._abort_if_unique_id_configured = unittest.mock.Mock()
        result = await flow.async_step_user({CONF_URL: "http://localhost:8099/"})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "Wavefront Engine (http://localhost:8099)")
        self.assertEqual(result["data"], {CONF_URL: "http://localhost:8099"})

    async def test_config_flow_validates_live_displays_info_payload(self):
        from custom_components.wavefront import config_flow

        flow = config_flow.WavefrontConfigFlow()
        flow.hass = unittest.mock.Mock()

        def response(payload):
            request = unittest.mock.MagicMock()
            request.__aenter__.return_value = unittest.mock.Mock(
                raise_for_status=unittest.mock.Mock(),
                json=unittest.mock.AsyncMock(return_value=payload),
            )
            return request

        with patch.object(config_flow, "async_get_clientsession") as session:
            session.return_value.get.side_effect = [
                response({"live_displays": []}),
                response({"devices": []}),
                response({"live_displays": {}}),
            ]
            self.assertIsNone(await flow._async_validate_url("http://localhost:8099"))
            self.assertEqual(await flow._async_validate_url("http://localhost:8099"), "invalid_response")
            self.assertEqual(await flow._async_validate_url("http://localhost:8099"), "invalid_response")

    async def test_control_rejects_malformed_or_mismatched_display_response(self):
        from homeassistant.exceptions import HomeAssistantError

        client = self.make_client(devices=[{"id": "tree"}])
        post = client._async_post_json = unittest.mock.AsyncMock()
        for bad in ({}, {"id": 123}, display({"id": "other"})):
            post.return_value = {"display": bad}
            with self.assertRaisesRegex(HomeAssistantError, "Unexpected Wavefront display response"):
                await client.async_send_display_command("device:tree", {"on": True})
        post.return_value = {"ok": True}
        self.assertEqual(await client.async_send_display_command("device:tree", {"on": True}), {"ok": True})


@unittest.skipUnless(find_spec("homeassistant"), "requires Home Assistant Core")
class TestDisplayRegistry(unittest.IsolatedAsyncioTestCase):
    """Exercise real Core registries and entity lifecycle without starting a server."""

    async def asyncSetUp(self):
        from tempfile import TemporaryDirectory
        from types import MappingProxyType

        from homeassistant import config_entries, core, loader
        from homeassistant.helpers import device_registry as dr, entity_registry as er, frame, translation
        from custom_components.wavefront import DOMAIN, async_setup_entry, coordinator

        hass = self.hass = core.HomeAssistant(self.enterContext(TemporaryDirectory()))
        self.addAsyncCleanup(hass.async_stop, force=True)
        frame.async_setup(hass)
        loader.async_setup(hass)
        translation.async_setup(hass)
        self.entry = config_entries.ConfigEntry(
            domain=DOMAIN, title="Wavefront", data={"url": "http://localhost"},
            options={}, version=1, minor_version=1, unique_id=None, source="user",
            discovery_keys=MappingProxyType({}), subentries_data=None,
        )
        hass.config_entries = unittest.mock.Mock(spec=config_entries.ConfigEntries)
        hass.config_entries.async_get_entry.return_value = self.entry
        dr.async_setup(hass)
        await dr.async_load(hass, load_empty=True)
        await er.async_load(hass, load_empty=True)
        self.devices, self.entities = dr.async_get(hass), er.async_get(hass)
        with (
            patch.object(coordinator, "async_get_clientsession"),
            patch.object(coordinator.WavefrontClient, "async_fetch_initial"),
            patch.object(coordinator.WavefrontClient, "start_ws"),
        ):
            await async_setup_entry(hass, self.entry)

        self.client = hass.data[DOMAIN][self.entry.entry_id]
        self.tree = display({"id": "tree", "name": "MEGATREE", "on": True, "mode": "color",
                             "led_count": 500, "member_ids": ["base", "top"]}, "assembly")
        self.info = {"live_displays": [self.tree, display({"id": "base", "reachable": False})]}
        self.client._handle_ws_message({"type": "snapshot", **self.info})
        self.client.async_read_info = unittest.mock.AsyncMock(return_value=self.info)

    def device(self, identifier, **kwargs):
        return self.devices.async_get_or_create(
            config_entry_id=self.entry.entry_id, identifiers={(self.entry.domain, identifier)}, **kwargs
        )

    async def can_remove(self, device):
        from custom_components.wavefront import async_remove_config_entry_device

        return await async_remove_config_entry_device(self.hass, self.entry, device)

    async def test_primary_light_speed_palette_and_native_entity_opt_in(self):
        from datetime import timedelta
        import logging
        from homeassistant.helpers.entity_platform import EntityPlatform
        from homeassistant.helpers.entity_registry import RegistryEntryDisabler
        from custom_components.wavefront import DOMAIN, button, light, number, select, sensor

        group = display({"id": "sign", "name": "Sign", "member_ids": ["base", "top"]}, "assembly")
        rows = [display({"id": key, "name": key}) for key in ("base", "top", "lamp")] + [self.tree, group]
        targets = {"primary": ["display:tree", "device:lamp"], "spaces": [], "revision": "v1"}
        self.client._handle_ws_message({"type": "snapshot", "live_displays": rows, "light_targets": targets})
        for module in (light, number, select, sensor, button):
            platform = EntityPlatform(
                hass=self.hass, logger=logging.getLogger(__name__), domain=module.__name__.split(".")[-1],
                platform_name=DOMAIN, platform=module, scan_interval=timedelta(seconds=30), entity_namespace=None,
            )
            platform.config_entry = self.entry
            self.addAsyncCleanup(platform.async_reset)
            entities = []
            await module.async_setup_entry(self.hass, self.entry, entities.extend)
            await platform.async_add_entities(entities)

        def enabled():
            return {e.unique_id for e in self.entities.entities.values()
                    if not e.disabled and not e.unique_id.startswith(self.entry.entry_id)}

        defaults = {prefix + "_" + control for prefix in ("display:tree", "lamp")
                    for control in ("light", "speed", "palette")}
        self.assertEqual(enabled(), defaults)
        self.assertIsNone(self.hass.states.get("light.base"))
        self.assertIsNotNone(self.hass.states.get("light.megatree"))
        self.entities.async_update_entity("light.base", disabled_by=None)
        self.entities.async_update_entity("light.lamp", disabled_by=RegistryEntryDisabler.USER)
        self.client._handle_ws_message({"type": "spaces_update", "light_targets": targets})
        self.assertEqual(enabled(), (defaults - {"lamp_light"}) | {"base_light"})
        # Reclassifying an existing light updates the integration's own
        # defaults. Do not re-enable an entity disabled by the user.
        self.client._handle_ws_message({"type": "displays_update", "light_targets": {
            **targets, "primary": ["display:tree", "device:top"]}})
        self.assertIn("top_light", enabled())
        self.assertNotIn("lamp_speed", enabled())
        self.client._handle_ws_message({"type": "displays_update", "light_targets": targets})
        self.assertEqual(enabled(), (defaults - {"lamp_light"}) | {"base_light"})

    async def test_wavefront_installation_and_action_identity(self):
        import yaml
        from custom_components.wavefront import async_unload_entry

        root = Path(__file__).resolve().parents[1]
        component = root / "custom_components" / "wavefront"
        manifest = json.loads((component / "manifest.json").read_text())
        app = yaml.safe_load((root / "addon_wavefront/config.yaml").read_text())
        self.assertEqual(self.entry.domain, "wavefront")
        self.assertEqual(manifest["domain"], self.entry.domain)
        self.assertEqual(app["slug"], self.entry.domain)
        self.assertEqual(manifest["name"], "Wavefront")
        self.assertEqual(app["name"], manifest["name"])
        self.assertEqual(app["panel_title"], manifest["name"])
        self.assertEqual(self.client.hub_identifier, ("wavefront", f"engine_{self.entry.entry_id}"))
        actions = yaml.safe_load((component / "services.yaml").read_text())
        self.assertEqual(set(actions), {"play_scene", "play_custom_scene", "discover", "stop_effect", "take_control", "speak"})
        for name, action in actions.items():
            self.assertTrue(self.hass.services.has_service("wavefront", name))
            if name != "discover":
                for target in ("entity", "device"):
                    self.assertEqual(action["target"][target]["integration"], "wavefront")
        self.hass.config_entries.async_unload_platforms.return_value = True
        self.assertTrue(await async_unload_entry(self.hass, self.entry))
        for name in actions:
            self.assertFalse(self.hass.services.has_service("wavefront", name))

    async def test_reclaim_entity_id_without_readding_or_losing_state(self):
        from datetime import timedelta
        import logging

        from homeassistant.helpers.entity_platform import EntityPlatform
        from homeassistant.helpers.typing import Undefined
        from custom_components.wavefront import DOMAIN, light

        stale = self.device("group_grp_megatree")
        old = self.entities.async_get_or_create(
            "light", DOMAIN, "old_light", config_entry=self.entry, device_id=stale.id,
            suggested_object_id="megatree",
        )
        platform = EntityPlatform(
            hass=self.hass, logger=logging.getLogger(__name__), domain="light", platform_name=DOMAIN,
            platform=light, scan_interval=timedelta(seconds=30), entity_namespace=None,
        )
        platform.config_entry = self.entry
        self.addAsyncCleanup(platform.async_reset)
        lamp = light.WavefrontLight(self.client, self.tree["id"])
        await platform.async_add_entities([lamp])
        self.assertEqual(lamp.entity_id, "light.megatree_2")
        hub = self.devices.async_get(self.client.hub_device_id)
        self.assertEqual(hub.identifiers, {self.client.hub_identifier})
        self.assertEqual(lamp.device_entry.via_device_id, hub.id)
        self.assertIs(getattr(lamp.device_info, "via_device", Undefined), Undefined)
        self.assertFalse(await self.can_remove(stale))
        self.entities.async_remove(old.entity_id)
        self.assertTrue(await self.can_remove(stale))
        self.devices.async_remove_device(stale.id)

        with patch.object(lamp, "async_added_to_hass", wraps=lamp.async_added_to_hass) as added:
            self.entities.async_update_entity(lamp.entity_id, new_entity_id="light.megatree")
            await self.hass.async_block_till_done()
            added.assert_not_called()
        self.assertIsNone(self.hass.states.get("light.megatree_2"))
        self.assertEqual(self.hass.states.get("light.megatree").state, "on")
        self.assertEqual(self.entities.async_get("light.megatree").unique_id, "display:tree_light")
        self.client._handle_ws_message({"type": "live_display_update", "display": {**self.tree, "on": False}})
        self.assertEqual(self.hass.states.get("light.megatree").state, "off")
        self.client.async_send_display_command = unittest.mock.AsyncMock()
        await lamp.async_turn_off()
        self.client.async_send_display_command.assert_awaited_once_with("display:tree", {"on": False})

    async def test_removal_protects_hub_live_and_dependent_devices(self):
        from homeassistant.helpers import entity_registry as er

        self.assertFalse(await self.can_remove(self.devices.async_get(self.client.hub_device_id)))
        self.assertFalse(await self.can_remove(self.device("display:tree")))
        self.assertFalse(await self.can_remove(self.device("base")))  # Offline strand
        occupied = self.device("retired")
        self.entities.async_get_or_create(
            "light", self.entry.domain, "disabled", config_entry=self.entry, device_id=occupied.id,
            disabled_by=er.RegistryEntryDisabler.USER,
        )
        self.assertFalse(await self.can_remove(occupied))
        parent = self.device("parent")
        self.device("dependent", via_device_id=parent.id)
        self.assertFalse(await self.can_remove(parent))
        other = self.device("other")
        self.devices.async_get_or_create_child(
            config_entry_id=self.entry.entry_id, parent_device_id=other.id,
            identifiers={(self.entry.domain, "child")}, name="Child",
        )
        self.assertFalse(await self.can_remove(other))
        self.client.async_read_info.assert_not_awaited()

    async def test_removal_rechecks_registry_after_fetch(self):
        candidate = self.device("retired")

        async def gained_entity():
            self.entities.async_get_or_create(
                "light", self.entry.domain, "restored", config_entry=self.entry, device_id=candidate.id
            )
            return self.info

        self.client.async_read_info.side_effect = gained_entity
        self.assertFalse(await self.can_remove(candidate))
        self.client.async_read_info.assert_awaited_once()

    async def test_removal_requires_exclusive_ownership(self):
        from homeassistant.helpers import device_registry as dr

        foreign = dr.DeviceEntry(config_entry_id="other", identifiers={(self.entry.domain, "old")})
        self.assertFalse(await self.can_remove(foreign))
        for identifiers in ({("other", "old")}, {(self.entry.domain, "old"), ("other", "shared")}):
            with self.subTest(identifiers=identifiers):
                device = self.devices.async_get_or_create(
                    config_entry_id=self.entry.entry_id, identifiers=identifiers,
                )
                self.assertFalse(await self.can_remove(device))
        self.client.async_read_info.assert_not_awaited()

    async def test_removal_requires_current_inventory_and_unchanged_ownership(self):
        empty = self.device("reused")
        self.client.connected = False
        self.assertFalse(await self.can_remove(empty))
        self.client.connected = True
        self.client.async_read_info.side_effect = TimeoutError
        self.assertFalse(await self.can_remove(empty))
        self.client.async_read_info.side_effect = None
        for info in (None, {}, {"live_displays": [{}]}, {"live_displays": [display({"id": "reused"})]}):
            with self.subTest(info=info):
                self.client.async_read_info.return_value = info
                self.assertFalse(await self.can_remove(empty))
        self.assertNotIn("device:reused", self.client.displays)

        async def reappeared():
            self.client._handle_ws_message({"type": "live_display_update", "display": display({"id": "reused"})})
            return self.info

        self.client.async_read_info.side_effect = reappeared
        self.assertFalse(await self.can_remove(empty))
