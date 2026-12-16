"""Fixture discovery, direct control and coordinated output through the server."""

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch
from uuid import UUID

from aiohttp.test_utils import TestClient, TestServer

from wavefront.engine.inventory import read_inventory
from wavefront import hue_control as hue
from wavefront._hue_session import FixtureStream, HueSession
from wavefront.engine import AudioState, EngineConfig
from wavefront.server import KEY_RUNTIME, create_app
from wavefront.server.app import _host_drivers


KEY = hue.Pairing("192.0.2.4", "0" * 64, "private-user", "ab" * 16)
DESK = hue.Fixture(str(UUID(int=1)), "Desk", True, True, str(UUID(int=11)))
SHELF = hue.Fixture(str(UUID(int=2)), "Shelf", True, True, str(UUID(int=12)))
HALL = hue.Fixture(str(UUID(int=3)), "Hall", True, True, str(UUID(int=13)))
LAMP = hue.Fixture(str(UUID(int=4)), "Lamp", True, False)
AREA = hue.Area(str(UUID(int=88)), "Entertainment", (
    hue.Channel(3, (0, 1, 1), ((SHELF.renderer, 0),)),
    hue.Channel(9, (0, 1, 1), ((DESK.renderer, 0),)),
), (DESK.id, SHELF.id), False, None)


class TestHueFixtures(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.data / "private" / "hue-pairing.json"
        KEY.save(self.path)
        self.env = {"H6870_HUE_PAIRING_FILE": str(self.path), "H6870_HUE_LIGHT_IDS": f"{DESK.id},{SHELF.id}"}
        self.config = EngineConfig(
            data_dir=self.data, builtin_drivers=[], auto_discover=True,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
        )
        self.bridge = Mock(spec=hue.HueBridge, pairing=KEY)
        self.bridge.fixtures.return_value = (DESK, SHELF, HALL, LAMP)
        self.states = {f.id: hue.LightState(False, 100, (.3, .4)) for f in (DESK, SHELF, HALL)}
        self.bridge.light_states.return_value = self.states
        self.bridge.areas.return_value = (AREA,)
        self.bridge.start.return_value = "ours"
        self.enterContext(patch.object(hue, "HueBridge", return_value=self.bridge))
        sdk = Mock()
        sdk.LightColorCommand = lambda *args: args
        color = Mock()
        color.rgb_to_xy.return_value = (0.3, 0.4, 1)
        self.enterContext(patch.dict(sys.modules, {"hue_entertainment": sdk, "hue_entertainment.color": color}))
        self.sender = Mock(is_connected=True)
        self.enterContext(patch.object(hue.stream, "_sender_type", return_value=lambda: self.sender))

    def app(self):
        return create_app(self.config, drivers=_host_drivers(self.env))

    async def test_startup_and_external_edits_share_one_read_per_pass(self):
        self.states[DESK.id] = hue.LightState(True, 31.27, (.4462, .4086), 348)
        app = self.app()
        async with TestClient(TestServer(app)):
            desk, shelf = sorted(app[KEY_RUNTIME].manager.devices.values(), key=lambda d: d.name)
            async with asyncio.timeout(3):
                while not (desk.reachable and shelf.reachable):
                    await asyncio.sleep(.01)
            self.bridge.light_states.assert_called_once_with()
            self.assertIs(desk._readback_lock, shelf._readback_lock)
            self.assertEqual((desk.on, desk.mode, desk.brightness), (True, "color", 31))
            self.assertEqual(desk.reported_state["kelvin"], 2874)
            self.assertEqual(desk.reported_state["rgb"], desk.rgb)
            self.assertFalse(shelf.on)
            self.states[DESK.id] = hue.LightState(False, 55, (.64, .33))
            self.states[SHELF.id] = hue.LightState(True, 18, (.3, .6))
            async with asyncio.timeout(4):
                while desk.on or not shelf.on:
                    await asyncio.sleep(.01)
            self.assertEqual(self.bridge.light_states.call_count, 2)
            self.assertEqual((desk.mode, desk.brightness, desk.rgb[0]), ("off", 55, 255))
            self.assertEqual((shelf.mode, shelf.brightness, shelf.rgb[1]), ("color", 18, 255))
            self.bridge.set_light.assert_not_called()
            await asyncio.to_thread(desk.apply_command, {"on": True})
            self.bridge.set_light.assert_called_once_with(DESK, on=True)
            await asyncio.to_thread(shelf.apply_command, {"rgb": [255, 0, 0]})
            self.bridge.set_light.assert_called_with(SHELF, on=True, brightness=18, xy=(.3, .4))

    async def test_display_dimming_preserves_native_white_and_wakes_only_off_members(self):
        self.states[DESK.id] = hue.LightState(True, 100, (.4572, .4099), 366)
        self.states[SHELF.id] = hue.LightState(False, 70, (.25, .5))
        app = self.app()
        async with TestClient(TestServer(app)) as client:
            engine = app[KEY_RUNTIME]
            async with asyncio.timeout(3):
                while not all(d.reachable for d in engine.manager.devices.values()):
                    await asyncio.sleep(.01)
            catalog = await engine.display_catalog()
            saved = await engine.save_display({
                "name": "Study", "kind": "cloud", "points": [[0, 0, 0], [1, 0, 0]],
                "outputs": [d["outputs"][0] for d in catalog["devices"]],
            }, revision=catalog["revision"])

            # Home Assistant includes power-on even for a slider change.
            response = await client.post(f"/api/displays/{saved['display_id']}/live/command",
                                         json={"on": True, "brightness": 90})
            self.assertEqual(response.status, 200)
            self.assertCountEqual(self.bridge.set_light.call_args_list, [
                call(DESK, brightness=90), call(SHELF, brightness=90), call(SHELF, on=True),
            ])

    async def test_offline_bridge_recovers_and_slow_read_cannot_undo_a_command(self):
        started, release = threading.Event(), threading.Event()

        def delayed():
            started.set()
            release.wait(3)
            return {DESK.id: hue.LightState(True, 9, (.25, .5))}

        self.bridge.light_states.side_effect = [OSError("offline"), self.states]
        app = self.app()
        async with TestClient(TestServer(app)):
            desk, shelf = sorted(app[KEY_RUNTIME].manager.devices.values(), key=lambda d: d.name)
            async with asyncio.timeout(4):
                while not shelf.reachable:
                    await asyncio.sleep(.01)
            self.assertTrue(desk.reachable)
            self.assertEqual(self.bridge.light_states.call_count, 2)
            self.bridge.light_states.side_effect = delayed
            await asyncio.to_thread(desk.apply_command, {"on": True})
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            try:
                async with asyncio.timeout(1):
                    await asyncio.to_thread(desk.apply_command, {"on": False})
            finally:
                release.set()
            await asyncio.to_thread(desk._readback_lock.acquire)
            desk._readback_lock.release()
            self.assertFalse(desk.on)
            self.assertFalse(desk.reported_state["on"])
            self.assertEqual(desk.brightness, 100)

    def test_selection_must_be_explicit_and_exclusive(self):
        for variables in ({"H6870_HUE_AREA_ID": AREA.id}, {"H6870_HUE_LIGHT_IDS": f"{DESK.id},{DESK.id}"},
                          {"H6870_HUE_LIGHT_IDS": "not-a-light"}, {"H6870_HUE_PAIRING_FILE": ""}):
            with self.assertRaises(ValueError):
                _host_drivers({**self.env, **variables})
        self.bridge.fixtures.assert_not_called()

    async def test_pairing_only_picker_is_read_only_and_saves_selected_lights(self):
        del self.env["H6870_HUE_LIGHT_IDS"]
        async with TestClient(TestServer(self.app())) as client:
            meta, = (await (await client.get("/api/drivers")).json())["drivers"]
            self.assertTrue(meta["selectable"])
            self.assertFalse(meta["discoverable"])
            self.assertEqual((await (await client.post("/api/discover", json={})).json())["devices"], [])
            self.bridge.fixtures.assert_not_called()
            response = await client.get("/api/drivers/hue_light/candidates")
            self.assertEqual(response.status, 200)
            candidates = (await response.json())["candidates"]
            self.assertEqual({f["name"] for f in candidates}, {"Desk", "Shelf", "Hall"})
            self.assertTrue(all(f.keys() == {"device_id", "name"} for f in candidates))
            self.assertEqual(read_inventory(self.data).devices, [])
            chosen = candidates[0]
            response = await client.post("/api/devices", json={"driver": "hue_light", **chosen})
            self.assertEqual(response.status, 200)
            light = (await response.json())["device"]
            self.assertEqual(light["sync_source"], "sendspin_targets")
            self.assertEqual(light["display_type"], "point")
            self.assertEqual((await client.get("/api/drivers/hue_area/candidates")).status, 400)
            registered = await client.post("/api/devices", json={"driver": "hue_area", **chosen})
            self.assertEqual(registered.status, 400)
        self.bridge.fixtures.reset_mock()
        self.bridge.fixtures.side_effect = hue.HueError("Bridge offline")
        async with TestClient(TestServer(self.app())) as client:
            entry, = (await (await client.get("/api/devices")).json())["devices"]
            self.assertEqual(entry["id"], chosen["device_id"])
            self.bridge.fixtures.assert_not_called()
            self.bridge.fixtures.side_effect = None
            await client.post(f"/api/devices/{entry['id']}/command", json={"on": False})
            self.bridge.set_light.assert_called_once_with(DESK, on=False)
        self.bridge.start.assert_not_called()

    async def test_inventory_failure_is_redacted(self):
        self.bridge.fixtures.side_effect = OSError(KEY.username)
        del self.env["H6870_HUE_LIGHT_IDS"]
        async with TestClient(TestServer(self.app())) as client:
            response = await client.get("/api/drivers/hue_light/candidates")
            self.assertEqual(response.status, 502)
            self.assertNotIn(KEY.username, await response.text())

    async def test_selected_lights_have_stable_point_displays_and_direct_rest_control(self):
        self.env["H6870_HUE_LIGHT_IDS"] += "," + LAMP.id
        async with TestClient(TestServer(self.app())) as client:
            devices = (await (await client.get("/api/displays")).json())["devices"]
            self.assertEqual({d["name"] for d in devices}, {"Desk", "Shelf"})
            self.assertTrue(all(d["kind"] == "point" and len(d["outputs"]) == 1 for d in devices))
            desk = next(d for d in devices if d["name"] == DESK.name)
            self.assertEqual(desk["points"], [[0, 0, 0.5]])
            self.bridge.fixtures.assert_called_once()
            self.bridge.set_light.assert_not_called()
            path = f"/api/devices/{desk['device_id']}/command"
            response = await client.post(path, json={"rgb": [255, 0, 0]})
            self.assertEqual(response.status, 200)
            self.bridge.set_light.assert_called_once_with(DESK, on=True, brightness=100, xy=(0.3, 0.4))
            self.assertEqual((await client.post("/api/devices", json={
                "driver": "hue_light", "device_id": "unselected",
            })).status, 400)
            public = json.dumps(devices) + (await (await client.get("/api/info")).text())
            public += str(read_inventory(self.data).devices)
            for secret in (KEY.username, KEY.clientkey, KEY.host, str(self.path), DESK.id, DESK.renderer):
                self.assertNotIn(secret, public)
        self.bridge.fixtures.return_value = (SHELF, replace(DESK, name="Renamed", renderer=HALL.renderer))
        async with TestClient(TestServer(self.app())) as client:
            again = (await (await client.get("/api/displays")).json())["devices"]
            self.assertEqual({d["id"]: d["outputs"] for d in devices}, {d["id"]: d["outputs"] for d in again})
        self.bridge.areas.assert_not_called()
        self.bridge.start.assert_not_called()
        self.bridge.stop.assert_not_called()

    async def test_two_point_displays_share_one_sendspin_connection(self):
        app = self.app()
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            for dev in engine.devices.values():
                await dev.command({"sync_source": "sendspin_targets"})
            saved = await engine.save_space(
                {"name": "Study", "display_ids": ["device:" + key for key in engine.devices]},
                revision=(await engine.space_catalog())["revision"],
            )
            async with engine.target_audio_input("space:" + saved["space_id"]) as channel:
                await channel.push(AudioState(playing=True, bass=1))
                async with asyncio.timeout(3):
                    while self.sender.send_colors.call_count < 4:
                        await asyncio.sleep(0.01)
                state = channel.status()
                self.assertEqual(state["state"], "playing", state)
                self.assertTrue(all(count >= 4 for count in state["frames"].values()))
                self.assertTrue(all(count == 0 for count in state["delivery_errors"].values()))
                self.assertEqual([c[0] for c in self.sender.send_colors.call_args.args[0]], [3, 9])
                self.bridge.areas.assert_called_once()
                self.bridge.start.assert_called_once_with(AREA)
                self.sender.connect.assert_called_once()
            self.sender.disconnect.assert_called_once()
            self.bridge.stop.assert_called_once_with(AREA, "ours")
            self.assertEqual({c.args[0].id for c in self.bridge.set_light.call_args_list}, {DESK.id, SHELF.id})

    async def test_independent_animations_survive_refused_expansion_and_peer_stop(self):
        single = replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,))
        self.bridge.areas.return_value = (single, AREA)
        self.bridge.start.side_effect = ["ours", hue.HueError("capacity"), "ours", "ours", "ours"]
        app = self.app()
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            catalog = await engine.display_catalog()
            ids = {d["name"]: d["id"] for d in catalog["devices"]}

            async def start(name, effect):
                row = await engine.start_display(ids[name], revision=catalog["revision"], effect=effect)
                return row["session_id"]

            async def until(condition):
                async with asyncio.timeout(4):
                    while not condition(status := await engine.playback_status()):
                        await asyncio.sleep(.01)
                return status

            desk = await start("Desk", "3D: Gyroid")
            await until(lambda s: s["state"] == "playing")
            refused = await start("Shelf", "Stream: Rainbow")
            active = await until(lambda s: s["recent"] and s["recent"][0]["session_id"] == refused)
            self.assertEqual(active["recent"][0]["state"], "failed")
            self.assertEqual(active["session_id"], desk)
            self.bridge.set_light.assert_not_called()
            delivered = self.sender.send_colors.call_count
            await until(lambda s: self.sender.send_colors.call_count > delivered)
            self.assertEqual([c[0] for c in self.sender.send_colors.call_args.args[0]], [9])

            shelf = await start("Shelf", "Stream: Rainbow")
            together = await until(lambda s: len(s["sessions"]) == 2 and
                                   all(r["state"] == "playing" for r in s["sessions"]))
            self.assertEqual([r["session_id"] for r in together["sessions"]], [desk, shelf])
            # A driver can accept its first sample just before the shared batch flushes.
            await until(lambda s: len(self.sender.send_colors.call_args.args[0]) == 2)
            self.assertEqual([c[0] for c in self.sender.send_colors.call_args.args[0]], [3, 9])
            await engine.stop_playback(shelf)
            self.bridge.set_light.assert_called_once_with(SHELF, on=False)
            delivered = self.sender.send_colors.call_count
            remaining = await until(lambda s: self.sender.send_colors.call_count > delivered)
            self.assertEqual(remaining["session_id"], desk)
            self.assertEqual(remaining["state"], "playing")
            self.assertEqual([c[0] for c in self.sender.send_colors.call_args.args[0]], [9])
            await engine.stop_playback(desk)
            self.assertEqual([c.args[0] for c in self.bridge.set_light.call_args_list], [SHELF, DESK])

    async def test_restore_writes_brightness_once_when_another_fixture_disconnected(self):
        app = self.app()
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            for device in engine.devices.values():
                await device.command({"rgb": [112, 144, 206]})
            # An external controller changed both lights after our last command.
            self.states[DESK.id] = hue.LightState(True, 12.34, (.5423, .3082))
            self.states[SHELF.id] = hue.LightState(False, 31.28, (.4462, .4086), 348)
            self.bridge.set_light.reset_mock()
            row = await engine.start_space({"display_ids": ["device:" + key for key in engine.devices]},
                                           revision=(await engine.space_catalog())["revision"])
            async with asyncio.timeout(4):
                while (await engine.playback_status())["state"] != "playing":
                    await asyncio.sleep(.01)
            stopped = await engine.stop_playback(row["session_id"])
            self.assertEqual(stopped["state"], "stopped")
            self.assertEqual(self.bridge.set_light.call_count, 2)
            self.assertEqual({c.args[0].id: c.kwargs for c in self.bridge.set_light.call_args_list}, {
                DESK.id: {"on": True, "brightness": 12.34, "xy": (.5423, .3082)},
                SHELF.id: {"on": False},
            })
            desk, shelf = sorted(engine.manager.devices.values(), key=lambda d: d.name)
            self.assertEqual((desk.on, desk.brightness, shelf.on, shelf.brightness), (True, 12, False, 31))

    async def test_external_stream_refusal_does_not_send_restore_commands(self):
        self.bridge.areas.return_value = (replace(AREA, active=True, owner="someone-else"),)
        app = self.app()
        async with TestClient(TestServer(app)):
            engine = app[KEY_RUNTIME]
            await engine.start_space({"display_ids": ["device:" + key for key in engine.devices]},
                                     revision=(await engine.space_catalog())["revision"])
            async with asyncio.timeout(3):
                while (await engine.space_playback())["state"] != "failed":
                    await asyncio.sleep(0.01)
            self.bridge.start.assert_not_called()
            self.bridge.stop.assert_not_called()
            self.bridge.set_light.assert_not_called()
            self.sender.send_colors.assert_not_called()

    async def test_membership_changes_coalesce_and_preserve_per_light_brightness(self):
        session = HueSession(self.bridge)
        desk, shelf = FixtureStream(session, lambda: DESK), FixtureStream(session, lambda: SHELF)
        await asyncio.gather(asyncio.to_thread(desk.open), asyncio.to_thread(shelf.open))
        desk.write([(255, 0, 0)], 50)
        self.sender.send_colors.assert_not_called()
        shelf.write([(0, 255, 0)], 100)
        self.sender.send_colors.assert_called_once_with([(3, 0, 65535, 0), (9, 32768, 0, 0)])
        desk.write([(127, 0, 0)], 90)
        desk.write([(255, 0, 0)], 100)
        self.sender.send_colors.assert_called_with([(3, 0, 65535, 0), (9, 65535, 0, 0)])
        self.assertEqual(self.sender.send_colors.call_count, 2)
        self.bridge.light_states.assert_called_once_with(resolve_modes_for={DESK.id, SHELF.id})
        self.bridge.start.assert_called_once()
        original = self.states.copy()
        self.states.clear()  # All lights are streaming. Reconnect must not sample them.
        self.assertEqual(shelf.close(), original[SHELF.id])
        self.assertFalse(shelf.connected)
        self.assertFalse(desk.connected)
        self.bridge.stop.assert_called_once()
        single = replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,))
        self.bridge.areas.return_value = (AREA, single)
        # The other worker may have left between ensure_stream and write_frame.
        desk.write([(255, 0, 0)], 100)
        self.sender.send_colors.assert_called_with([(9, 65535, 0, 0)])
        with self.assertRaises(hue.HueError):
            shelf.write([(0, 0, 0)], 100)
        self.assertEqual(desk.close(), original[DESK.id])
        self.bridge.light_states.assert_called_once()
        self.assertEqual(self.bridge.start.call_count, 2)
        self.assertEqual(self.bridge.stop.call_count, 2)

    async def test_final_frame_only_addresses_releasing_channels_in_bridge_order(self):
        session = HueSession(self.bridge)
        desk, shelf = FixtureStream(session, lambda: DESK), FixtureStream(session, lambda: SHELF)
        self.states[DESK.id] = hue.LightState(True, 23.4, (.58, .37))
        for both in (True, False):
            await asyncio.gather(asyncio.to_thread(desk.open), asyncio.to_thread(shelf.open))
            with patch.object(hue.HueStream, "finish") as finish:
                closing = [asyncio.to_thread(desk.close, restore=True, brightness=71)]
                if both:
                    closing.append(asyncio.to_thread(shelf.close, restore=True))
                saved = await asyncio.gather(*closing)
                self.assertEqual(saved[0], replace(self.states[DESK.id], brightness=71))
                finish.assert_called_once_with([self.states[SHELF.id] if both else None, saved[0]])
                shelf.close()

    async def test_missing_snapshot_refuses_join_without_disturbing_existing_writer(self):
        self.bridge.areas.return_value = (replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,)),)
        session = HueSession(self.bridge)
        desk, shelf = FixtureStream(session, lambda: DESK), FixtureStream(session, lambda: SHELF)
        await asyncio.to_thread(desk.open)
        self.states.clear()
        with self.assertRaisesRegex(hue.HueError, "capture"):
            await asyncio.to_thread(shelf.open)
        self.assertFalse(shelf.joined)
        self.assertTrue(desk.connected)
        self.bridge.stop.assert_not_called()
        self.bridge.start.assert_called_once()
        desk.write([(32, 64, 128)], 50)
        self.sender.send_colors.assert_called_once()
        self.assertIsNotNone(desk.close())
        self.bridge.set_light.assert_not_called()

    async def test_restore_keeps_brightness_edits_and_yields_to_manual_takeover(self):
        self.bridge.areas.return_value = (replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,)),)
        self.states[DESK.id] = hue.LightState(True, 22.42, (.436, .384), 317)
        app = self.app()
        async with TestClient(TestServer(app)):
            desk = next(d for d in app[KEY_RUNTIME].manager.devices.values() if d.name == "Desk")
            await asyncio.to_thread(desk.push_designer_frame, [(210, 80, 64)])
            self.states[DESK.id] = hue.LightState(False, 1, (.25, .5))
            await asyncio.to_thread(desk.poll_status_once)
            self.assertEqual(desk.mode, "designer")
            await asyncio.to_thread(desk.apply_command, {"brightness": 48})
            self.bridge.set_light.assert_not_called()
            await asyncio.to_thread(desk.release_realtime_source, "designer")
            self.bridge.set_light.assert_called_once_with(DESK, on=True, brightness=48, mirek=317)
            self.assertEqual((desk.on, desk.mode, desk.brightness), (True, "color", 48))
            self.bridge.set_light.reset_mock()
            await asyncio.to_thread(desk.push_designer_frame, [(112, 144, 206)])
            await asyncio.to_thread(desk.apply_command, {"on": False})
            await asyncio.to_thread(desk.release_realtime_source, "designer")
        self.bridge.set_light.assert_called_once_with(DESK, on=False)

    async def test_off_light_restore_ignores_mid_stream_brightness_and_avoids_soft_off_attributes(self):
        self.bridge.areas.return_value = (replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,)),)
        self.states[DESK.id] = hue.LightState(False, 31.28, (.4462, .4086), 348)
        app = self.app()
        async with TestClient(TestServer(app)):
            desk = next(d for d in app[KEY_RUNTIME].manager.devices.values() if d.name == "Desk")
            await asyncio.to_thread(desk.push_designer_frame, [(210, 80, 64)])
            await asyncio.to_thread(desk.apply_command, {"brightness": 75})
            await asyncio.to_thread(desk.release_realtime_source, "designer")
            self.bridge.set_light.assert_called_once_with(DESK, on=False)
            self.assertEqual((desk.on, desk.brightness), (False, 31))

    async def test_idle_checks_reassert_only_temperature_once_after_cached_success(self):
        self.bridge.areas.return_value = (replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,)),)
        white = hue.LightState(True, 22.42, (.436, .384), 317)
        self.states[DESK.id] = white
        app = self.app()
        with patch("wavefront.hue.time") as clock:
            clock.monotonic.return_value = 10
            async with TestClient(TestServer(app)):
                desk = next(d for d in app[KEY_RUNTIME].manager.devices.values() if d.name == "Desk")
                await asyncio.to_thread(desk.push_designer_frame, [(210, 80, 64)])
                await asyncio.to_thread(desk.apply_command, {"brightness": 48})
                observed = self.states[DESK.id] = replace(white, brightness=48.03)
                await asyncio.to_thread(desk.release_realtime_source, "designer")
                for now in (10.2, 12, 16):
                    clock.monotonic.return_value = now
                    await asyncio.to_thread(desk.poll_status_once)
                self.bridge.set_light.assert_called_once_with(DESK, on=True, brightness=48, mirek=317)
                self.bridge.set_light.reset_mock()
                for now in (18, 20, 22):
                    clock.monotonic.return_value = now
                    await asyncio.to_thread(desk.poll_status_once)
                self.bridge.set_light.assert_called_once_with(DESK, mirek=317, expected=observed)

    def test_post_stop_dim_confirms_new_level_and_white_only_while_still_current(self):
        from wavefront.engine import DriverConfig, DriverRegistry
        from wavefront.hue import _device_id, register_hue_fixtures

        self.bridge.areas.return_value = (replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,)),)
        registry = DriverRegistry()
        register_hue_fixtures(registry, self.bridge, [DESK.id])
        create = registry._lookup("hue_light")[0]
        white = hue.LightState(True, 100, (.32, .33), 165)
        for case in ("restore", "quantized", "changed", "stale", "failed", "power", "expired"):
            with self.subTest(case=case), patch("wavefront.hue.time") as clock:
                driver = create(DriverConfig(driver="hue_light", device_id=_device_id(DESK.id), name="Desk", sku=""))
                self.states[DESK.id] = white
                clock.monotonic.return_value = 0
                driver.ensure_stream(100)
                driver.set_brightness(60)
                driver.restore_stream_state()
                self.states[DESK.id] = replace(white, brightness=60)
                clock.monotonic.return_value = 1
                driver.settle_stream_restore(driver.read_status())
                if case == "failed":
                    with patch.object(self.bridge, "set_light", side_effect=OSError("offline")), self.assertRaises(OSError):
                        driver.set_brightness(100)
                else:
                    driver.set_brightness(80)
                    driver.set_brightness(100)
                if case == "power":
                    driver.set_power(False)
                if case not in ("stale", "failed"):
                    self.states[DESK.id] = replace(white, brightness=99.98 if case == "quantized" else 100)
                clock.monotonic.return_value = 3
                driver.settle_stream_restore(driver.read_status())
                if case == "changed":
                    self.states[DESK.id] = replace(white, brightness=99.97)
                self.bridge.set_light.reset_mock()
                for now in ((16, 18) if case == "expired" else (8, 10)):
                    clock.monotonic.return_value = now
                    driver.settle_stream_restore(driver.read_status())
                if case in ("restore", "quantized"):
                    self.bridge.set_light.assert_called_once_with(
                        DESK, mirek=165, brightness=self.states[DESK.id].brightness, expected=self.states[DESK.id],
                    )
                else:
                    self.bridge.set_light.assert_not_called()
                driver.close()

    def test_early_xy_report_can_settle_once_without_chasing_a_moving_color(self):
        from wavefront.engine import DriverConfig, DriverRegistry
        from wavefront.hue import _device_id, register_hue_fixtures

        self.bridge.areas.return_value = (replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,)),)
        registry = DriverRegistry()
        register_hue_fixtures(registry, self.bridge, [DESK.id])
        create = registry._lookup("hue_light")[0]
        white = hue.LightState(True, 100, (.4572, .4099), 366)
        terminal = hue.LightState(True, 100, (.4571, .4142))
        for first, last, restore in (
            (terminal, terminal, True),
            (white, terminal, True),
            (terminal, replace(terminal, xy=(.457, .4142)), False),
            (white, replace(terminal, xy=(.30, .35)), False),
            (white, replace(white, mirek=365), False),
            (white, replace(terminal, on=False), False),
        ):
            with self.subTest(first=first, last=last), patch("wavefront.hue.time") as clock:
                driver = create(DriverConfig(driver="hue_light", device_id=_device_id(DESK.id), name="Desk", sku=""))
                self.states[DESK.id] = white
                clock.monotonic.return_value = 0
                driver.ensure_stream(50)
                driver.restore_stream_state()
                self.bridge.set_light.reset_mock()
                for now, observed in ((1, white), (4, first), (8, last), (10, white)):
                    clock.monotonic.return_value = now
                    self.states[DESK.id] = observed
                    driver.settle_stream_restore(driver.read_status())
                if restore:
                    self.bridge.set_light.assert_called_once_with(DESK, mirek=366, expected=terminal)
                else:
                    self.bridge.set_light.assert_not_called()
                driver.close()

    def test_white_follow_up_yields_to_new_owners_edits_misses_and_expiry(self):
        from wavefront.engine import DriverConfig, DriverRegistry
        from wavefront.hue import _device_id, register_hue_fixtures

        self.bridge.areas.return_value = (replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,)),)
        registry = DriverRegistry()
        register_hue_fixtures(registry, self.bridge, [DESK.id])
        create = registry._lookup("hue_light")[0]
        white = hue.LightState(True, 22.42, (.436, .384), 317)
        for case in ("off", "xy", "brightness", "color", "missing", "external", "dim", "rejoin", "expired", "close"):
            with self.subTest(case=case), patch("wavefront.hue.time") as clock:
                driver = create(DriverConfig(driver="hue_light", device_id=_device_id(DESK.id), name="Desk", sku=""))
                saved = self.states[DESK.id] = replace(white, on=case != "off", mirek=None if case == "xy" else 317)
                clock.monotonic.return_value = 0
                driver.ensure_stream(50)
                driver.restore_stream_state()
                clock.monotonic.return_value = 2
                if case == "brightness":
                    driver.set_brightness(22)
                elif case == "color":
                    driver.set_rgb((240, 60, 20))
                elif case == "missing":
                    driver.settle_stream_restore(None)
                elif case in ("external", "dim"):
                    self.states[DESK.id] = (replace(white, xy=(.4361, .384)) if case == "external"
                                            else replace(white, brightness=22.4))
                    driver.settle_stream_restore(driver.read_status())
                    self.states[DESK.id] = saved
                elif case == "rejoin":
                    driver.ensure_stream(70)
                elif case == "close":
                    driver.close()
                self.bridge.set_light.reset_mock()
                clock.monotonic.return_value = 30 if case == "expired" else 8
                if case == "close":
                    driver.settle_stream_restore(None)
                else:
                    driver.settle_stream_restore(driver.read_status())
                self.bridge.set_light.assert_not_called()
                driver.stop_stream()

    async def test_local_effect_refused_without_snapshot_never_writes_guessed_color(self):
        self.states.clear()
        app = self.app()
        async with TestClient(TestServer(app)):
            desk = next(d for d in app[KEY_RUNTIME].manager.devices.values() if d.name == "Desk")
            await asyncio.to_thread(desk.apply_command, {"effect": "Stream: Rainbow"})
            async with asyncio.timeout(3):
                while desk.mode == "stream":
                    await asyncio.sleep(.01)
            self.assertFalse(desk.on)
            self.assertTrue(desk.to_dict()["last_stream_error"])
        self.bridge.start.assert_not_called()
        self.bridge.set_light.assert_not_called()

    async def test_failed_handshake_releases_new_area_and_can_retry(self):
        session = HueSession(self.bridge)
        desk = FixtureStream(session, lambda: DESK)
        single = replace(AREA, channels=AREA.channels[1:], light_ids=(DESK.id,))
        session._route = Mock()
        session._route.select.return_value = (single, (DESK.id,))
        self.sender.connect.side_effect = OSError("timeout")
        with self.assertRaisesRegex(hue.HueError, "handshake"):
            desk.open()
        self.assertFalse(desk.connected)
        self.bridge.stop.assert_called_once_with(single, "ours")
        session._route.close.assert_called_once()
        self.sender.connect.side_effect = None
        desk.open()
        self.assertTrue(desk.connected)
        desk.close()
        self.assertEqual(session._route.close.call_count, 2)

    async def test_stale_renderer_cache_invalidates_and_recovers_on_retry(self):
        from wavefront.engine import DriverConfig, DriverRegistry, StreamUnavailableError
        from wavefront.hue import _device_id, register_hue_fixtures

        updated_desk = replace(DESK, renderer=str(UUID(int=99)))
        updated_area = hue.Area(
            str(UUID(int=89)), "Updated",
            (hue.Channel(0, (0, 0, 0), ((updated_desk.renderer, 0),)),),
            (DESK.id,), False, None,
        )
        registry = DriverRegistry()
        register_hue_fixtures(registry, self.bridge, [DESK.id])
        driver = registry._lookup("hue_light")[0](
            DriverConfig(driver="hue_light", device_id=_device_id(DESK.id), name="Desk", sku="")
        )
        # Simulate the Bridge changing the light's entertainment renderer UUID.
        self.bridge.fixtures.return_value = (updated_desk,)
        self.bridge.areas.return_value = (updated_area,)
        with self.assertRaises(StreamUnavailableError):
            driver.ensure_stream(80)
        # Cache was invalidated on failure so the next retry picks up the new renderer.
        driver.ensure_stream(80)
        self.bridge.start.assert_called_once_with(updated_area)
        driver.close()

    async def test_set_rgb_keeps_brightness_independent_of_rgb_to_xy_value(self):
        # Pure blue has low CIE luminance Y (~0.0722); readback fixtures keep brightness separate.
        sys.modules["hue_entertainment.color"].rgb_to_xy.return_value = (0.15, 0.06, 0.0722)
        app = self.app()
        async with TestClient(TestServer(app)):
            desk = next(d for d in app[KEY_RUNTIME].manager.devices.values() if d.name == "Desk")
            async with asyncio.timeout(3):
                while not desk.reachable:
                    await asyncio.sleep(.01)
            self.states[DESK.id] = hue.LightState(True, 80.0, (0.15, 0.06))
            await asyncio.to_thread(desk.apply_command, {"brightness": 80, "rgb": [0, 0, 255]})
            self.bridge.set_light.assert_called_with(DESK, on=True, brightness=80.0, xy=(0.15, 0.06))
            await asyncio.to_thread(desk.poll_status_once)
            self.assertEqual(desk.brightness, 80)
