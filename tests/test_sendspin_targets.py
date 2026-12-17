"""Application-level Sendspin discovery with isolated connections and real routing."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

from wavefront.bridges import SendspinVisualizerBridge
from wavefront.engine import EngineConfig
from wavefront.server import KEY_RUNTIME, create_app


class SendspinLeaveTest(unittest.IsolatedAsyncioTestCase):
    async def test_leave_is_scoped_to_the_admitted_connection_and_rejects_disconnect(self):
        try:
            from aiosendspin.client import SendspinClient
            from aiosendspin.client.connection import SendspinConnection
        except ModuleNotFoundError as exc:
            if exc.name != "aiosendspin":
                raise
            self.skipTest("Requires the sendspin extra")

        # Probe the real client and wire format without advertising a destination.
        wire = AsyncMock()
        connection = SimpleNamespace(connected=True, _send_message=wire)
        connection.send_leave = lambda: SendspinConnection.send_leave(connection)
        client = SimpleNamespace(_admitted_connection=connection)
        await SendspinClient.send_leave(client)
        wire.assert_awaited_once()
        self.assertEqual(json.loads(wire.await_args.args[0]), {"type": "client/leave", "payload": {}})
        connection.connected = False
        with self.assertRaises(RuntimeError):
            await SendspinClient.send_leave(client)
        wire.assert_awaited_once()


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
            display = await runtime.assemble_display(name="Tree", member_ids=["a", "b"])
            data = await self.catalog(web)
            self.assertFalse(self.clients["device:a"].connected)
            self.assertIs(self.clients[key], lamp)
            change = dict(id=key, revision=data["revision"], enabled=True, effect="3D Spectrum")
            for update in ({"speed_mps": 2}, {"enabled": 1}, {"ignore_music": 1}, {"effect": "broken"}, {"origin_id": "missing"},
                           {"revision": first["revision"]}, {"other": 1}):
                self.assertEqual((await web.put(self.path, json={**change, **update})).status, 400)
            self.assertEqual((await web.put(self.path, json=change)).status, 200)
            await asyncio.sleep(.01)
            self.assertIs(self.clients[key], lamp)
            self.assertTrue(lamp.connected)
            self.assertEqual(lamp.audio_input.effect, "3D Spectrum")
            active = self.clients[display.display_id]
            await display.remove()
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

    async def test_ignore_music_survives_restart_and_never_interrupts_a_member(self):
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            runtime = app[KEY_RUNTIME]
            result = await runtime.save_space(dict(name="Porch", display_ids=["device:a", "device:b"]),
                                              revision=(await runtime.space_catalog())["revision"])
            key = "space:" + result["space_id"]
            data = await self.catalog(web)
            self.assertIn("3D: Rings", data["effects"])
            self.assertNotIn("3D: Rings", data["music_effects"])
            self.assertIn("3D Spectrum", data["music_effects"])
            preferences = dict(id=key, enabled=True, effect="Bass Pulse", speed_mps=7, origin_id="device:b")
            for patch_values in ({"ignore_music": True}, {}):  # An older client saves visibility.
                reply = await web.put(self.path, json=dict(preferences, revision=data["revision"], **patch_values))
                self.assertEqual(reply.status, 200)
                data = await reply.json()
                self.assertTrue(next(t for t in data["targets"] if t["id"] == key)["ignore_music"])

        self.clients.clear()
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            runtime = app[KEY_RUNTIME]
            data = await self.catalog(web)
            await asyncio.sleep(.01)
            bridge, member = self.clients[key], self.clients["device:a"]
            client = bridge._client
            client.send_leave = AsyncMock()
            sample = SimpleNamespace(loudness=64000, spectrum=None, is_downbeat=True, peak_strength=None)
            member._on_visualizer_frames([sample])
            async with asyncio.timeout(2):
                while not member.audio_input.claimed:
                    await asyncio.sleep(.01)
            session = member.audio_input.session_id
            with patch.object(bridge.audio_input, "begin", wraps=bridge.audio_input.begin) as begin:
                bridge._on_visualizer_frames([sample])
                await asyncio.sleep(.12)
                row = next(t for t in (await self.catalog(web))["targets"] if t["id"] == key)
                self.assertTrue(row["connected"] and row["streaming"] and row["ignore_music"])
                self.assertEqual(row["playback"]["state"], "idle")
                self.assertEqual((row["speed_mps"], row["origin_id"]), (7, "device:b"))
                self.assertEqual(member.audio_input.session_id, session)
                self.assertTrue(member.audio_input.claimed)
                self.assertIsNone(runtime.manager.devices["b"]._owner)
                begin.assert_not_awaited()
            self.assertIs(bridge._client, client)
            client.send_leave.assert_not_awaited()

    async def test_ignore_during_a_song_restores_direct_playback_and_reenables_in_place(self):
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            runtime = app[KEY_RUNTIME]
            data = await self.catalog(web)
            key = "device:lamp"
            await runtime.devices["lamp"].command({"effect": "3D: Rings"})
            lamp = runtime.manager.devices["lamp"]
            direct = runtime.manager.control.direct(lamp)
            self.assertIsNotNone(direct)
            bridge = self.clients[key]
            client = bridge._client
            client.send_leave = AsyncMock()
            sample = SimpleNamespace(loudness=64000, spectrum=None, is_downbeat=True, peak_strength=None)
            bridge._on_visualizer_frames([sample])
            async with asyncio.timeout(2):
                while not bridge.audio_input.claimed:
                    await asyncio.sleep(.01)
            for ignore in (True, False, True):
                reply = await web.put(self.path, json=dict(id=key, revision=data["revision"], enabled=True,
                                                           effect="3D Spectrum", ignore_music=ignore))
                self.assertEqual(reply.status, 200)
                data = await reply.json()
                self.assertTrue(bridge.streaming)
                self.assertIs(bridge._client, client)
                if ignore:
                    bridge._on_visualizer_frames([sample])
                    await asyncio.sleep(.12)
                    self.assertFalse(bridge.audio_input.claimed)
                    self.assertIs(runtime.manager.control.direct(lamp), direct)
                    self.assertFalse(direct.pacer.stopped)
                    self.assertTrue(lamp.effect.endswith("Rings"))
                else:
                    async with asyncio.timeout(2):
                        while not bridge.audio_input.claimed:
                            await asyncio.sleep(.01)
                    self.assertEqual(bridge.audio_input.status()["effect"], "3D Spectrum")
            client.send_leave.assert_not_awaited()

    async def test_ignore_serializes_with_an_inflight_claim(self):
        async with TestClient(TestServer(create_app(self.config))) as web:
            await self.catalog(web)
            await asyncio.sleep(.01)
            bridge = self.clients["device:lamp"]
            channel = bridge.audio_input
            original = channel.begin
            entering, resume = asyncio.Event(), asyncio.Event()

            async def slow_claim(**kwargs):
                entering.set()
                await resume.wait()
                return await original(**kwargs)

            sample = SimpleNamespace(loudness=64000, spectrum=None, is_downbeat=True, peak_strength=None)
            with patch.object(channel, "begin", slow_claim):
                bridge._on_visualizer_frames([sample])
                async with asyncio.timeout(2):
                    await entering.wait()
                    pending = asyncio.create_task(bridge.set_ignore_music(True))
                    await asyncio.sleep(0)
                    resume.set()
                    await pending
            bridge._on_visualizer_frames([sample])
            await asyncio.sleep(.12)
            self.assertTrue(bridge.streaming)
            self.assertFalse(channel.claimed)
            self.assertIsNone(bridge._session)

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

    async def test_http_take_control_drops_replay_and_leaves_only_the_observed_group(self):
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            await self.catalog(web)
            await asyncio.sleep(0)
            key = "device:lamp"
            bridge = self.clients[key]
            lamp = app[KEY_RUNTIME].manager.devices["lamp"]
            client = bridge._client
            client.send_leave = AsyncMock()
            bridge._on_group_update(SimpleNamespace(group_id="group", playback_state="playing"))
            self.assertIsNone(lamp._owner)
            frames = [SimpleNamespace(loudness=0, spectrum=None, is_downbeat=False, peak_strength=None)]
            bridge._on_visualizer_frames(frames)
            async with asyncio.timeout(2):
                while bridge.audio_input.status()["state"] != "playing":
                    await asyncio.sleep(.01)
            ctrl = bridge.audio_input.status()["control"]
            payload = dict(target_id=key, control_session_id=ctrl["control_session_id"], if_control=ctrl["guard"])
            path = "/api/control/take"
            self.assertEqual((await web.post(path, json={})).status, 400)
            self.assertEqual((await web.post(path, json=dict(payload, target_id="device:a"))).status, 409)
            client.send_leave.assert_not_called()
            response = await web.post(path, json=payload)
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["departure"], "unconfirmed")
            self.assertEqual((await web.post(path, json=payload)).status, 409)
            client.send_leave.assert_awaited_once()
            self.assertIsNone(lamp._owner)
            # Even if the peer keeps sending after a failed leave, suppressed
            # frames no longer extend the receive timer once the attempt ends.
            last_rx = bridge._last_frame_rx_t
            bridge._on_visualizer_frames(frames)
            self.assertEqual(bridge._last_frame_rx_t, last_rx)
            bridge._on_stream_end(None)
            await asyncio.sleep(.1)
            bridge._on_visualizer_frames(frames)
            await asyncio.sleep(.1)
            self.assertIsNone(lamp._owner)
            bridge._on_group_update(SimpleNamespace(group_id="new", playback_state="playing"))
            bridge._on_visualizer_frames(frames)
            async with asyncio.timeout(2):
                while lamp._owner is None:
                    await asyncio.sleep(.01)
            self.assertNotEqual(lamp._owner, ctrl["control_session_id"])
            client.send_leave.assert_awaited_once()

    async def test_departure_requires_a_different_stopped_group_on_the_same_connection(self):
        async with TestClient(TestServer(create_app(self.config))) as web:
            await self.catalog(web)
            await asyncio.sleep(0)
            bridge = self.clients["device:lamp"]
            client = bridge._client

            def update(group, state):
                bridge._on_group_update(SimpleNamespace(group_id=group, playback_state=state))

            for group, state, expected in (("fresh", "stopped", True), ("other", "playing", False),
                                           ("group", "paused", False), ("other", "paused", False)):
                with self.subTest(group=group, state=state):
                    update("group", "playing")
                    # A reply may arrive while the transport is still flushing.
                    client.send_leave = AsyncMock(side_effect=lambda: update(group, state))
                    async with asyncio.timeout(1):
                        result = await bridge._leave(client, "group", bridge._interval)
                    self.assertIs(result, expected)
                    client.send_leave.assert_awaited_once()

            update("group", "playing")
            sent = asyncio.Event()
            client.send_leave = AsyncMock(side_effect=sent.set)
            task = asyncio.create_task(bridge._leave(client, "group", bridge._interval))
            async with asyncio.timeout(1):
                await sent.wait()
                update("group", "stopped")
                self.assertFalse(task.done())
                await bridge._disconnect(client)
                update("fresh", "stopped")
                self.assertFalse(await task)

    async def test_raced_departure_and_reconnect_cannot_leave_a_new_group_or_replay_audio(self):
        async with TestClient(TestServer(create_app(self.config))) as web:
            await self.catalog(web)
            await asyncio.sleep(0)
            bridge = self.clients["device:lamp"]
            client = bridge._client
            client.send_leave = AsyncMock()
            bridge._on_group_update(SimpleNamespace(group_id="g", playback_state="playing"))
            frames = [SimpleNamespace(loudness=0, spectrum=None, is_downbeat=False, peak_strength=None)]
            bridge._on_visualizer_frames(frames)
            async with asyncio.timeout(2):
                while bridge.audio_input.status()["state"] != "playing":
                    await asyncio.sleep(.01)
            ctrl = bridge.audio_input.status()["control"]
            stop = bridge.audio_input.stop

            async def replace_group():
                await stop()
                bridge._on_group_update(SimpleNamespace(group_id="solo", playback_state="stopped"))

            with patch.object(bridge.audio_input, "stop", replace_group):
                response = await web.post("/api/control/take", json=dict(target_id="device:lamp",
                    control_session_id=ctrl["control_session_id"], if_control=ctrl["guard"]))
            self.assertEqual((await response.json())["departure"], "unconfirmed")
            client.send_leave.assert_not_called()
            bridge._on_visualizer_frames(frames)
            self.assertFalse(bridge.streaming)
            await bridge._disconnect(client)
            bridge._client = SimpleNamespace(is_time_synchronized=lambda: False, now_us=lambda: 5,
                                             disconnect=AsyncMock(), send_leave=AsyncMock())
            bridge.connected = True
            bridge._on_visualizer_frames(frames)
            self.assertFalse(bridge.streaming)
            bridge._client.send_leave.assert_not_called()

    async def test_slow_reclaim_leaves_an_active_group_but_not_a_timed_out_stream(self):
        for receiving in (True, False):
            with self.subTest(receiving=receiving):
                await self.slow_reclaim(receiving)

    async def slow_reclaim(self, receiving):
        async with TestClient(TestServer(app := create_app(self.config))) as web:
            await self.catalog(web)
            await asyncio.sleep(0)
            key = "device:lamp"
            bridge = self.clients[key]
            client, channel = bridge._client, bridge.audio_input
            lamp = app[KEY_RUNTIME].manager.devices["lamp"]
            frames = [SimpleNamespace(loudness=50000, spectrum=None, is_downbeat=False, peak_strength=None)]
            bridge._on_group_update(SimpleNamespace(group_id="music", playback_state="playing"))
            bridge._on_visualizer_frames(frames)
            async with asyncio.timeout(2):
                while channel.status()["state"] != "playing":
                    await asyncio.sleep(.01)
            control = channel.status()["control"]
            stop = channel.stop

            async def slow_restore():
                await stop()
                self.assertTrue(channel.reclaimed)
                # Simulate a Hue release spanning the receive timeout. Wait for
                # the real render loop to either expire or process the stream.
                interval = bridge._interval
                bridge._last_frame_rx_t -= 3
                if receiving:
                    bridge._on_visualizer_frames(frames)
                    self.assertFalse(bridge._frame_heap)
                with patch.object(bridge, "_consume_due_frames", wraps=bridge._consume_due_frames) as consume:
                    async with asyncio.timeout(1):
                        while not consume.called and bridge._interval == interval:
                            await asyncio.sleep(.01)
                self.assertIsNone(lamp._owner)

            def confirm():
                bridge._on_group_update(SimpleNamespace(group_id="solo", playback_state="stopped"))

            client.send_leave = AsyncMock(side_effect=confirm)
            with patch.object(channel, "stop", slow_restore):
                response = await web.post("/api/control/take", json=dict(target_id=key,
                    control_session_id=control["control_session_id"], if_control=control["guard"]))
            self.assertEqual(response.status, 200)
            result = await response.json()
            self.assertEqual(result["local"], "reclaimed")
            self.assertEqual(result["departure"], "confirmed" if receiving else "unconfirmed")
            self.assertEqual(client.send_leave.await_count, int(receiving))
            last_rx = bridge._last_frame_rx_t
            bridge._on_visualizer_frames(frames)
            self.assertEqual(bridge._last_frame_rx_t, last_rx)
            self.assertFalse(bridge.streaming)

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
            display = await runtime.assemble_display(name="Tree", member_ids=["a", "b"])
            await self.catalog(web)
            await asyncio.sleep(.01)
            self.assertFalse(self.clients["device:a"].connected)
            self.assertFalse(self.clients["device:b"].connected)
            # Reserve device:a directly so SendspinTargets._open() hits RuntimeError.
            async with runtime.target_audio_input("device:a"):
                await display.remove()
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
