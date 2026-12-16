"""Application-level Sendspin discovery with isolated connections and real routing."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

from govee_h6870.bridges import SendspinVisualizerBridge
from govee_h6870.bridges.music_targets import SendspinTargets
from govee_h6870.engine import EngineConfig
from govee_h6870.server import KEY_RUNTIME, KEY_SENDSPIN, create_app


class SendspinTargetsTest(unittest.IsolatedAsyncioTestCase):
    path = "/api/sendspin/targets"

    def setUp(self):
        self.config = EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            sendspin_enabled=True, wled_enabled=False, ddp_port=0, artnet_port=0,
            devices=[dict(driver="virtual", device_id=k, pixel_count=4) for k in ("a", "b", "lamp")])
        self.clients = {}

        async def connect(bridge):
            self.clients[bridge.target_id] = bridge
            bridge._client = SimpleNamespace(is_time_synchronized=lambda: False, now_us=lambda: 5,
                                             disconnect=AsyncMock())
            bridge.connected = True
            bridge.pairing_token = "secret"
            await asyncio.Event().wait()

        self.enterContext(patch.object(SendspinVisualizerBridge, "_connection_loop", connect))

    async def catalog(self, web):
        reply = await web.get(self.path)
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.headers["Cache-Control"], "no-store")
        data = await reply.json()
        self.assertNotIn("secret", json.dumps(data))
        return data

    async def test_import_display_pairing_and_pulse_origin(self):
        from hashlib import sha256

        root = self.config.data_dir / "sendspin_targets"
        old = root / sha256(b"group:pine").hexdigest()
        old.mkdir(parents=True)
        (old / "sendspin_identity").write_text("test identity")
        (root / "settings.json").write_text(json.dumps({"group:pine": {"origin_id": "group:pine"}}))
        (self.config.data_dir / "groups.json").write_text(json.dumps([
            {"id": "pine", "name": "Pine", "member_ids": ["a", "b"]},
        ]))
        async with TestClient(TestServer(create_app(self.config))) as web:
            data = await self.catalog(web)
            tree, = [d for d in data["targets"] if d["id"] == "assembly:pine"]
            self.assertEqual(tree["kind"], "display")
            self.assertEqual(tree["origin_id"], tree["id"])
            self.assertNotIn("group:", (root / "settings.json").read_text())
            folder = root / sha256(b"assembly:pine").hexdigest()
            self.assertEqual((folder / "sendspin_identity").read_text(), "test identity")

    async def test_import_conflicting_display_settings_leaves_disk_untouched(self):
        from hashlib import sha256

        root = self.config.data_dir / "sendspin_targets"
        old = root / sha256(b"group:pine").hexdigest()
        target = root / sha256(b"assembly:pine").hexdigest()
        old.mkdir(parents=True)
        (old / "sendspin_identity").write_text("test identity")
        original = json.dumps({"group:pine": {"enabled": False}, "assembly:pine": {"enabled": True}})
        (root / "settings.json").write_text(original)
        (self.config.data_dir / "groups.json").write_text(json.dumps([
            {"id": "pine", "name": "Pine", "member_ids": ["a", "b"]},
        ]))
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            self.assertEqual((await web.get(self.path)).status, 500)
            targets = SendspinTargets(app[KEY_RUNTIME], app[KEY_SENDSPIN], None)
            with self.assertRaises(OSError):
                await targets.catalog()
            self.assertEqual((old / "sendspin_identity").read_text(), "test identity")
            self.assertFalse(target.exists())
            self.assertEqual((root / "settings.json").read_text(), original)

    async def test_import_migrates_pairing_for_loaded_assembly_missing_member(self):
        from hashlib import sha256

        root = self.config.data_dir / "sendspin_targets"
        old = root / sha256(b"group:pine").hexdigest()
        target = root / sha256(b"assembly:pine").hexdigest()
        old.mkdir(parents=True)
        (old / "sendspin_identity").write_text("test identity")
        (self.config.data_dir / "groups.json").write_text(json.dumps([
            {"id": "pine", "name": "Pine", "member_ids": ["a", "missing"]},
        ]))
        async with TestClient(TestServer(create_app(self.config))) as web:
            data = await self.catalog(web)
            self.assertNotIn("assembly:pine", {d["id"] for d in data["targets"]})
            self.assertFalse(old.exists())
            self.assertEqual((target / "sendspin_identity").read_text(), "test identity")

    async def test_reconcile_names_pairing_effects_visibility_removal_and_restart(self):
        key = "device:lamp"
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            runtime = app[KEY_RUNTIME]
            first = await self.catalog(web)
            await asyncio.sleep(.01)
            lamp = self.clients[key]
            self.assertNotEqual(lamp.data_dir, self.clients[None].data_dir)
            self.assertNotEqual(lamp.data_dir, self.clients["device:a"].data_dir)
            token = await web.post(self.path + "/pairing", json={"id": key})
            self.assertEqual((await token.json())["pairing_token"], "secret")
            self.assertEqual(token.headers["Cache-Control"], "no-store")
            self.assertNotIn("secret", await (await web.get("/api/info")).text())
            group = await runtime.assemble_display(name="Tree", member_ids=["a", "b"])
            data = await self.catalog(web)
            self.assertFalse(self.clients["device:a"].connected)
            self.assertIs(self.clients[key], lamp)
            change = dict(id=key, revision=data["revision"], enabled=True, effect="3D Spectrum")
            for update in ({"speed_mps": 2}, {"enabled": 1}, {"effect": "broken"}, {"origin_id": "missing"},
                           {"revision": first["revision"]}, {"other": 1}):
                self.assertEqual((await web.put(self.path, json={**change, **update})).status, 400)
            self.assertEqual((await web.put(self.path, json=change)).status, 200)
            await asyncio.sleep(.01)
            self.assertIs(self.clients[key], lamp)
            self.assertTrue(lamp.connected)
            self.assertEqual(lamp.audio_input.effect, "3D Spectrum")
            group_key = "assembly:" + group.id
            active = self.clients[group_key]
            await group.remove()
            after = await self.catalog(web)
            self.assertFalse(active.connected)
            hide = dict(id=key, revision=after["revision"], enabled=False, effect="3D Spectrum")
            self.assertEqual((await web.put(self.path, json=hide)).status, 200)
            self.assertEqual((await web.post(self.path + "/pairing", json={"id": key})).status, 404)
        self.assertFalse(any(bridge.connected for bridge in self.clients.values()))
        self.clients.clear()
        async with TestClient(TestServer(create_app(self.config))) as web:
            lamp, = [t for t in (await self.catalog(web))["targets"] if t["id"] == key]
            self.assertFalse(lamp["enabled"])
            self.assertEqual(lamp["effect"], "3D Spectrum")
            self.assertNotIn(key, self.clients)

    async def test_real_bridge_clock_routes_only_to_the_selected_space_and_stops_when_hidden(self):
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            runtime = app[KEY_RUNTIME]
            result = await runtime.save_space(dict(name="Porch", display_ids=["device:a", "device:b"]),
                                              revision=(await runtime.space_catalog())["revision"])
            key = "space:" + result["space_id"]
            data = await self.catalog(web)
            await asyncio.sleep(.01)
            bridge = self.clients[key]
            bridge._on_visualizer_frames([SimpleNamespace(loudness=64000, spectrum=None,
                                                          is_downbeat=True, peak_strength=None)])
            async with asyncio.timeout(3):
                while True:
                    row, = [t for t in (await self.catalog(web))["targets"] if t["id"] == key]
                    if row["playback"]["state"] == "playing":
                        break
                    await asyncio.sleep(.02)
            self.assertEqual(set(row["playback"]["frames"]), {"a", "b"})
            self.assertFalse(self.clients[None].streaming)
            self.assertIsNone(runtime.manager.devices["lamp"]._owner)
            self.assertEqual((await runtime.space_playback())["state"], "idle")
            session = row["playback"]["session_id"]
            client = bridge._client
            style = dict(palette="Winter Ice", speed=72, custom_colors=[])
            for settings in (dict(effect="3D Candy Spin", style=style), dict(effect="3D Spectrum"),
                             dict(effect="Bass Pulse", speed_mps=7,
                                                               origin_id="device:b")):
                change = dict(id=key, revision=data["revision"], enabled=True, **settings)
                reply = await web.put(self.path, json=change)
                self.assertEqual(reply.status, 200)
                data = await reply.json()
                row, = [t for t in data["targets"] if t["id"] == key]
                self.assertEqual(row["playback"]["session_id"], session)
                self.assertEqual(row["style"], style)
                self.assertEqual(row["playback"]["style"], style)
                for field, value in settings.items():
                    self.assertEqual(row["playback"][field], value)
                self.assertIs(self.clients[key]._client, client)
                async with asyncio.timeout(1):
                    while runtime.manager.devices["a"].effect != "Sendspin · " + settings["effect"]:
                        await asyncio.sleep(.01)
            hide = dict(id=key, revision=data["revision"], enabled=False)
            self.assertEqual((await web.put(self.path, json=hide)).status, 200)
            self.assertTrue(all(d._owner is None for d in runtime.manager.ordered_devices()))

    async def test_short_track_gap_reuses_writers_but_long_gap_and_stop_release(self):
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            await self.catalog(web)
            await asyncio.sleep(0)
            lamp = app[KEY_RUNTIME].manager.devices["lamp"]
            bridge = self.clients["device:lamp"]
            channel = bridge.audio_input

            async def play():
                bridge._on_visualizer_frames([SimpleNamespace(loudness=64000, spectrum=None,
                                                              is_downbeat=True, peak_strength=None)])
                async with asyncio.timeout(2):
                    while channel.status()["state"] != "playing" or not bridge.audio.playing:
                        await asyncio.sleep(.01)
                return channel.status()["session_id"]

            async def released(timeout):
                async with asyncio.timeout(timeout):
                    while channel.status()["state"] != "idle" or lamp._owner is not None:
                        await asyncio.sleep(.01)

            first = await play()
            bridge._on_stream_end(["player"])
            self.assertTrue(bridge.streaming)
            bridge._on_stream_end(["visualizer"])
            await asyncio.sleep(.1)
            self.assertFalse(bridge.streaming)
            self.assertEqual(lamp._owner, first)
            self.assertEqual(await play(), first)
            bridge._on_stream_end(None)
            await released(2)
            self.assertNotEqual(await play(), first)
            bridge._on_stream_end(None)
            bridge._on_group_update(SimpleNamespace(playback_state="stopped"))
            await released(.4)
            await play()
            bridge._on_stream_end(None)
            await bridge._disconnect(bridge._client)
            await released(.4)

    async def test_stream_clear_honors_roles_and_scheduled_cutoff(self):
        async with TestClient(TestServer(create_app(self.config))) as web:
            await self.catalog(web)
            await asyncio.sleep(0)
            bridge = self.clients["device:a"]
            bridge._on_visualizer_frames([SimpleNamespace(timestamp_us=t) for t in (100, 200, 300)])

            def clear(roles, cutoff=None):
                bridge._on_stream_clear(SimpleNamespace(payload=SimpleNamespace(roles=roles, from_timestamp=cutoff)))

            clear(["player"])
            self.assertEqual(len(bridge._frame_heap), 3)
            clear(["visualizer"], 200)
            self.assertEqual([entry[2].timestamp_us for entry in bridge._frame_heap], [100])
            clear(None)
            self.assertFalse(bridge._frame_heap)
            self.assertTrue(bridge.streaming)

    async def test_reserved_target_runtime_error_is_isolated_during_refresh(self):
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            runtime = app[KEY_RUNTIME]
            await self.catalog(web)
            await asyncio.sleep(.01)
            group = await runtime.assemble_display(name="Tree", member_ids=["a", "b"])
            await self.catalog(web)
            await asyncio.sleep(.01)
            self.assertFalse(self.clients["device:a"].connected)
            self.assertFalse(self.clients["device:b"].connected)
            # Reserve device:a directly so SendspinTargets._open() hits RuntimeError.
            async with runtime.target_audio_input("device:a"):
                await group.remove()
                data = await self.catalog(web)
                await asyncio.sleep(.01)
                rows = {row["id"]: row for row in data["targets"]}
                self.assertEqual(rows["device:a"]["issue"], "Could not open this destination")
                self.assertIsNone(rows["device:b"]["issue"])
                self.assertTrue(self.clients["device:b"].connected)
                self.assertTrue(self.clients["device:lamp"].connected)
            # Once released, the previously reserved destination reconciles cleanly.
            recovered = await self.catalog(web)
            await asyncio.sleep(.01)
            rows = {row["id"]: row for row in recovered["targets"]}
            self.assertIsNone(rows["device:a"]["issue"])
            self.assertTrue(self.clients["device:a"].connected)

    async def test_invalid_persisted_style_recovers_when_resaved_without_style(self):
        settings_file = self.config.data_dir / "sendspin_targets" / "settings.json"
        settings_file.parent.mkdir(parents=True, exist_ok=True)
        valid_style = {"palette": "Winter Ice", "speed": 70, "custom_colors": []}
        settings_file.write_text(json.dumps({
            "device:lamp": {
                "enabled": True, "effect": "3D Spectrum",
                "style": {"palette": "Obsolete Palette", "speed": 50, "custom_colors": []},
            },
            "device:a": {"enabled": True, "effect": "3D Spectrum", "style": valid_style},
        }))
        async with TestClient(TestServer(create_app(self.config))) as web:
            data = await self.catalog(web)
            await asyncio.sleep(.01)
            rows = {row["id"]: row for row in data["targets"]}
            self.assertIn("Unknown palette", rows["device:lamp"].get("settings_error", ""))
            self.assertFalse(rows["device:lamp"]["enabled"])
            self.assertNotIn("device:lamp", self.clients)
            self.assertEqual(rows["device:a"]["style"], valid_style)
            self.assertNotIn("settings_error", rows["device:a"])

            # Explicit invalid style in a PUT request is still rejected.
            bad = dict(id="device:lamp", revision=data["revision"], enabled=True, effect="3D Spectrum",
                       style={"palette": "Obsolete Palette"})
            self.assertEqual((await web.put(self.path, json=bad)).status, 400)

            # Re-saving without "style" (music_targets.js / older client path) drops the invalid style and recovers.
            recover = dict(id="device:lamp", revision=data["revision"], enabled=True, effect="3D Spectrum")
            reply = await web.put(self.path, json=recover)
            self.assertEqual(reply.status, 200)
            after = await reply.json()
            await asyncio.sleep(.01)
            recovered = {row["id"]: row for row in after["targets"]}
            self.assertNotIn("settings_error", recovered["device:lamp"])
            self.assertTrue(recovered["device:lamp"]["enabled"])
            self.assertEqual(recovered["device:lamp"]["style"],
                             {"speed": 50, "palette": "Default", "custom_colors": []})
            self.assertTrue(self.clients["device:lamp"].connected)
            persisted = json.loads(settings_file.read_text())
            self.assertEqual(persisted["device:lamp"]["style"],
                             {"speed": 50, "palette": "Default", "custom_colors": []})
            self.assertEqual(persisted["device:a"]["style"], valid_style)

    async def test_globally_disabled_never_connects(self):
        self.config.sendspin_enabled = False
        async with TestClient(TestServer(create_app(self.config))) as web:
            self.assertFalse((await self.catalog(web))["enabled"])
            self.assertFalse(self.clients)
