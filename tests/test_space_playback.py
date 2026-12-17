"""Exercise playback with real worker clocks, controlled animation time and virtual outputs."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from wavefront.engine import (
    AudioState, EngineRuntime, LayoutConflictError, RuntimeConfig, SpacePlan, StreamUnavailableError,
)


class TestSpacePlayback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = RuntimeConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())),
            auto_discover=False,
            devices=[{"driver": "virtual", "device_id": key, "pixel_count": 1} for key in ("left", "right")],
        )
        self.runtime = await self.enterAsyncContext(EngineRuntime(self.config))
        self.left, self.right = self.runtime.devices.values()
        self.outputs = [d._output for d in self.runtime.manager.ordered_devices()]
        self.selection = dict(display_ids=["device:left", "device:right"], placements={
            "device:left": {"position": [0, 0, 0]}, "device:right": {"position": [1, 0, 0]},
        })
        self.plan = await self.runtime.compile_space(self.selection)
        self.revision = self.plan.revision

    async def start(self):
        return await self.runtime.start_space(self.selection, revision=self.revision, speed_mps=2)

    async def wait_for(self, condition):
        async with asyncio.timeout(4):
            while not condition(status := await self.runtime.space_playback()):
                await asyncio.sleep(0.01)
        return status

    async def arm(self, **kwargs):
        return await self.runtime.start_space(self.selection, revision=self.revision, effect="Bass Pulse",
                                              audio_source="sendspin", speed_mps=2, **kwargs)

    async def test_light_targets_cover_standalone_assembled_fixed_and_partial_layouts(self):
        self.assertCountEqual((await self.runtime.light_targets())["primary"], ["device:left", "device:right"])
        pair = await self.runtime.assemble_display(name="Shelf", member_ids=["right", "left"])
        alias = await self.runtime.assemble_display(name="Wall", member_ids=["left", "right"])
        catalog = await self.runtime.display_catalog()
        layout = catalog["displays"][0]
        saved = await self.runtime.save_display(
            dict(name="Reading corner", **{k: layout[k] for k in ("kind", "outputs", "points")}),
            revision=catalog["revision"])
        self.assertEqual((await self.runtime.light_targets())["primary"], [pair.display_id])
        await pair.remove()
        self.assertEqual((await self.runtime.light_targets())["primary"], [alias.display_id])
        await alias.remove()
        self.assertEqual((await self.runtime.light_targets())["primary"], [saved["display_id"]])

        await self.runtime.add_device({"driver": "virtual", "device_id": "strip", "pixel_count": 5})
        catalog = await self.runtime.display_catalog()
        strip = next(d for d in catalog["devices"] if d["device_id"] == "strip")
        partial = await self.runtime.save_display(
            dict(name="First pixels", kind="strip", outputs=strip["outputs"][:2], points=strip["points"][:2]),
            revision=catalog["revision"])
        current = await self.runtime.space_catalog()
        await self.runtime.save_space({"name": "Partial group", "display_ids": [partial["display_id"], "device:left"]},
                                      revision=current["revision"])
        targets = await self.runtime.light_targets()
        self.assertCountEqual(targets["primary"], [saved["display_id"], "device:strip"])
        self.assertEqual(targets["spaces"], [])

    async def test_live_controls_follow_only_the_exact_playing_display_and_restore_settings(self):
        tree = await self.runtime.assemble_display(name="MEGATREE", member_ids=["left", "right"])
        catalog = await self.runtime.display_catalog()
        layout, = catalog["displays"]
        saved = await self.runtime.save_display(
            dict(name="XmasTree", **{k: layout[k] for k in ("kind", "outputs", "points")}),
            revision=catalog["revision"])
        alias = self.runtime.display_target(saved["display_id"])
        for primary, other in ((tree, alias), (alias, tree)):
            baseline = await primary.command({"rgb": [20, 30, 40], "speed": 65, "palette": "Christmas Classic"})
            before = self.runtime.manager.inventory_store.path.read_bytes()
            session = await self.runtime.start_display(primary.display_id, revision=saved["revision"],
                                                       effect="3D: Spin", style={"speed": 50})
            key = session["session_id"]
            await self.wait_for(lambda s: s["state"] == "playing")
            live = await primary.snapshot()
            self.assertEqual((live["mode"], live["effect"], live["speed"], live["palette"]),
                             ("stream", "3D: Spin", 50, "Default"))
            self.assertEqual(live["source"]["session_id"], key)
            self.assertEqual(live["source"]["target_id"], primary.display_id)
            self.assertEqual(live["light_state"], (await self.runtime.light_inventory())["display_states"][primary.display_id])
            self.assertEqual((await other.snapshot())["mode"], "shared")
            self.assertFalse((await other.snapshot())["effect"])
            for wrong in (other, self.left):
                with self.assertRaises(LayoutConflictError):
                    await wrong.command({"stop_effect": True})
                with self.assertRaises(LayoutConflictError):
                    await wrong.command({"speed": 12})
            with self.assertRaises(ValueError):
                await primary.command({"palette": "missing", "on": False})
            with self.assertRaises(LayoutConflictError):
                await primary.command({"if_control": "direct", "effect": "3D: Rings"})
            await primary.command({"speed": 0})
            await primary.command({"custom_colors": ["#abcd12"]})
            changed = await primary.command({"on": True, "effect": "3D: Rings", "if_control": key})
            self.assertEqual(changed["custom_colors"], [[171, 205, 18]])
            await primary.command({"palette": "Winter Ice"})
            status = await self.runtime.playback_status()
            self.assertEqual((status["session_id"], status["effect"]), (key, "3D: Rings"))
            self.assertEqual(status["style"], {"speed": 0, "palette": "Winter Ice", "custom_colors": []})
            self.assertEqual(before, self.runtime.manager.inventory_store.path.read_bytes())
            await primary.command({"on": True, "brightness": 42})
            stopped = await primary.command({"on": True, "stop_effect": True, "if_control": key})
            self.assertEqual((await self.runtime.playback_status())["state"], "stopped")
            self.assertEqual(stopped["light_state"]["brightness"], 42)
            for field in ("source", "mode", "effect", "palette", "speed", "custom_colors"):
                self.assertEqual(stopped[field], baseline[field])
            with self.assertRaises(LayoutConflictError):
                await primary.command({"if_control": key, "speed": 70})

    async def test_direct_display_style_reaches_members_without_replacing_their_settings(self):
        tree = await self.runtime.assemble_display(name="Tree", member_ids=["left", "right"])
        await self.left.command({"speed": 25})
        started = await tree.command({"effect": "3D: Spin", "speed": 65, "palette": "Christmas Classic"})
        guard = started["control"]["guard"]
        async with asyncio.timeout(3):
            for speed in (65, 40):
                if speed == 40:
                    await tree.command({"speed": speed, "if_control": guard})
                for light in (self.left, self.right):
                    while (state := await light.snapshot())["speed"] != speed:
                        await asyncio.sleep(.01)
                    self.assertEqual(state["palette"], "Christmas Classic")
                    self.assertEqual(state["source"], {"kind": "direct", "target_id": tree.display_id})
        await tree.command({"stop_effect": True, "if_control": guard})
        self.assertEqual((await self.left.snapshot())["speed"], 25)

    async def test_transient_playback_does_not_become_a_local_effect_after_power_on(self):
        tree = await self.runtime.assemble_display(name="Tree", member_ids=["left", "right"])
        revision = (await self.runtime.display_catalog())["revision"]
        await self.runtime.start_display(tree.display_id, revision=revision, effect="3D: Spin")
        await self.wait_for(lambda s: s["state"] == "playing")
        self.assertFalse((await tree.command({"stop_effect": True}))["on"])
        await self.runtime.command_display(tree.display_id, {"on": True}, revision=revision)
        for light in (tree, self.left, self.right):
            state = await light.snapshot()
            self.assertEqual((state["mode"], state["effect"]), ("color", ""))

    async def test_device_playback_style_edits_and_color_takeover_are_local_to_one_session(self):
        revision = (await self.runtime.display_catalog())["revision"]
        await self.left.command({"rgb": [10, 20, 30], "speed": 19})
        started = await self.runtime.start_display("device:left", revision=revision, effect="3D: Spin")
        peer = await self.runtime.start_display("device:right", revision=revision, effect="3D: Rings")
        await self.wait_for(lambda s: all(row["state"] == "playing" for row in s["sessions"]))
        state = await self.left.command({"on": True, "speed": 88, "brightness": 61})
        self.assertEqual((state["speed"], state["brightness"]), (88, 61))
        self.assertEqual(state["source"]["session_id"], started["session_id"])
        async with asyncio.timeout(3):
            state = await self.left.command({"rgb": [1, 2, 3]})
        self.assertEqual((state["mode"], state["speed"]), ("color", 19))
        status = await self.runtime.playback_status()
        self.assertEqual(status["recent"][0]["state"], "stopped")
        self.assertEqual(status["session_id"], peer["session_id"])

    async def test_waiting_music_has_no_effect_and_shared_session_cannot_be_edited_by_a_member(self):
        tree = await self.runtime.assemble_display(name="Tree", member_ids=["left", "right"])
        revision = (await self.runtime.display_catalog())["revision"]
        await tree.command({"rgb": [20, 30, 40]})
        session = await self.runtime.start_display(tree.display_id, revision=revision,
                                                   effect="Bass Pulse", audio_source="sendspin")
        self.assertEqual((await tree.snapshot())["source"]["kind"], "direct")
        async with self.runtime.audio_input() as audio:
            await audio.push(AudioState(playing=True, bass=1))
            await self.wait_for(lambda s: s["state"] == "playing")
            live = await tree.snapshot()
            self.assertEqual((live["source"]["kind"], live["mode"]), ("sendspin", "music"))
            with self.assertRaises(LayoutConflictError):
                await tree.command({"speed": 10})
            await audio.release()
            self.assertEqual((await tree.snapshot())["source"]["kind"], "direct")
        await self.runtime.stop_playback(session["session_id"])
        self.revision = (await self.runtime.space_catalog())["revision"]
        await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        self.assertEqual((await tree.snapshot())["mode"], "shared")
        with self.assertRaises(LayoutConflictError):
            await tree.command({"stop_effect": True})
        self.assertEqual((await self.runtime.playback_status())["state"], "playing")

    async def test_wait_play_pause_restart_stop_and_normal_display_fallback(self):
        display = await self.runtime.assemble_display(name="Tree", member_ids=["left", "right"])
        self.revision = (await self.runtime.space_catalog())["revision"]
        original = [(80, 40, 20), (10, 35, 45)]
        for target, rgb in zip((self.left, self.right), original):
            await target.command({"rgb": list(rgb), "brightness": 100})
        status = await self.arm(origin_id="device:right")
        key = status["session_id"]
        self.assertEqual(status["state"], "waiting")
        self.assertEqual(status["origin_id"], "device:right")
        self.assertFalse(any(status["frames"].values()))
        self.assertEqual(self.outputs[0].last_frame, (original[0],))
        beat = AudioState(playing=True, bass=1, album_colors=[(0, 255, 0)])
        async with self.runtime.audio_input() as audio:
            for _ in range(2):
                await audio.push(beat)
                playing = await self.wait_for(lambda s: s["state"] == "playing")
                self.assertEqual(playing["session_id"], key)
                self.assertEqual(playing["audio_source"], "sendspin")
                self.assertEqual([d._owner for d in self.runtime.manager.ordered_devices()], [key, key])
                self.assertGreater(self.outputs[1].last_frame[0][1], self.outputs[0].last_frame[0][1])
                await audio.release()
                self.assertEqual((await self.runtime.space_playback())["state"], "waiting")
                self.assertEqual([d.last_frame[0] for d in self.outputs], original)
            self.assertEqual((await self.runtime.stop_space(key))["state"], "stopped")
            await audio.push(beat)
            self.assertTrue((await display.snapshot())["effect"].startswith("Music (Tree)"))

    async def test_reclaim_precedes_arming_and_next_interval_uses_only_unselected_members(self):
        other = await self.runtime.add_device(dict(driver="virtual", device_id="other", pixel_count=1))
        display = await self.runtime.assemble_display(name="All", member_ids=["left", "right", "other"])
        self.revision = (await self.runtime.space_catalog())["revision"]
        manager = self.runtime.manager
        beat = AudioState(playing=True, bass=1)
        async with self.runtime.audio_input() as audio:
            await audio.push(beat)
            display_key = manager.devices["other"]._owner
            self.assertEqual(manager.devices["left"]._owner, display_key)
            self.assertIn(display.id, display_key)
            with self.assertRaises(LayoutConflictError):
                await self.arm()
            control = (await display.snapshot())["control"]
            await self.runtime.take_control(display.display_id, control_session_id=control["control_session_id"],
                                            if_control=control["guard"])
            session = await self.arm()
            await audio.push(beat)
            await self.wait_for(lambda s: s["state"] == "playing")
            self.assertIsNone(manager.devices["other"]._owner)
            await audio.release()
            await audio.push(beat)
            await self.wait_for(lambda s: s["state"] == "playing")
            self.assertEqual(manager.devices["left"]._owner, session["session_id"])
            self.assertEqual(manager.devices["other"]._owner, display_key)
            self.assertEqual((await other.snapshot())["mode"], "music")
            await audio.release()
            self.assertEqual((await self.runtime.space_playback())["state"], "waiting")
            self.assertTrue(all(d._owner is None for d in manager.ordered_devices()))

    async def test_stalled_output_does_not_hold_audio_or_erase_short_beats(self):
        await self.runtime.assemble_display(name="Existing", member_ids=["left", "right"])
        self.revision = (await self.runtime.space_catalog())["revision"]
        for device in (self.left, self.right):
            await device.command({"brightness": 100})
        waiting, resume = threading.Event(), threading.Event()
        connect = self.outputs[1].ensure_stream

        def slow(brightness):
            waiting.set()
            if not resume.wait(3):
                raise TimeoutError()
            connect(brightness)

        async with self.runtime.audio_input() as audio:
            with (patch("wavefront.engine.playback.time") as clock,
                  patch("wavefront.engine.inputs.time") as inputs,
                  patch.object(self.outputs[1], "ensure_stream", side_effect=slow)):
                clock.monotonic.return_value = inputs.monotonic.return_value = 10.0
                await self.arm()
                try:
                    await audio.push(AudioState(playing=True, peak_flash=1, album_colors=[(255, 0, 0)]))
                    await self.wait_for(lambda s: waiting.is_set() and s["frames"]["left"] >= 2)
                    self.assertEqual(self.outputs[0].last_frame, ((255, 0, 0),))
                    inputs.monotonic.return_value = 10.1
                    await asyncio.wait_for(audio.push(AudioState(playing=True, album_colors=[(0, 0, 255)])), 1)
                    clock.monotonic.return_value = 10.5
                    await self.wait_for(lambda s: self.outputs[0].last_frame[0][2] > 0)
                finally:
                    resume.set()
                playing = await self.wait_for(lambda s: s["state"] == "playing")
                self.assertEqual(playing["first_frame_ms"], {"left": 0, "right": 500})
                self.assertEqual(self.outputs[1].last_frame, ((255, 0, 0),))
                clock.monotonic.return_value = 13.0
                await self.wait_for(lambda s: s["state"] == "waiting")
                self.assertFalse(any(d._owner for d in self.runtime.manager.ordered_devices()))

    async def test_sync_policy_speech_and_unrelated_audio_channel(self):
        await self.right.command({"sync_source": "off"})
        with self.assertRaisesRegex(LayoutConflictError, "Live Sync"):
            await self.arm()
        await self.right.command({"sync_source": "sendspin"})
        await self.arm()
        beat = AudioState(playing=True, bass=1)
        async with self.runtime.audio_input() as audio, self.runtime.audio_input("wled_audiosync") as wled:
            await audio.push(beat)
            await self.wait_for(lambda s: s["state"] == "playing")
            await wled.push(beat)
            await wled.release()
            self.assertEqual((await self.runtime.space_playback())["state"], "playing")
            await self.right.arm_speech("santa")
            await audio.push(beat)
            await self.wait_for(lambda s: s["state"] == "failed")
            self.assertEqual((await self.right.snapshot())["effect"], "Speaking: santa")

    async def test_session_never_reclaims_a_manually_changed_light_between_tracks(self):
        await self.arm()
        async with self.runtime.audio_input() as audio:
            await audio.push(AudioState(playing=True))
            await self.wait_for(lambda s: s["state"] == "playing")
            await audio.release()
            await self.right.command({"on": False})
            await audio.push(AudioState(playing=True))
            self.assertEqual((await self.runtime.playback_status())["state"], "stopped")
            self.assertFalse((await self.right.snapshot())["on"])

    async def test_sync_beat_uses_one_clock_for_both_outputs_without_audio(self):
        effect = "Stream: Sync Beat"
        catalog = await self.runtime.space_catalog()
        self.assertIn(effect, catalog["preview_effects"])
        self.assertIn(effect, catalog["fixed_color_effects"])
        self.assertNotIn(effect, catalog["music_effects"])
        style = {"speed": 0, "custom_colors": [[255, 0, 0]]}
        cyan, white, dark = (0, 160, 180), (128, 128, 128), (0, 0, 0)
        render = self.plan.renderer(effect, style=style)
        for t, color in ((0, cyan), (.249, cyan), (.25, dark), (1, white), (2, white),
                         (3.125, white), (3.95, dark), (4, cyan), (3601, white), (3604, cyan)):
            self.assertEqual(render(t), [color, color])
        clip = self.plan.preview(effect, style={"speed": 100})
        expected = b"".join(bytes(color * 2) * 4 + bytes(dark * 2) * 11
                            for color in (cyan, white, white, white))
        self.assertEqual(clip, expected)

        for device in (self.left, self.right):
            await device.command({"brightness": 100})
        with patch("wavefront.engine.playback.time") as clock:
            clock.monotonic.return_value = 10.
            started = await self.runtime.start_space(self.selection, revision=self.revision,
                                                     effect=effect, style=style)
            try:
                for offset, color in ((.1, cyan), (.5, dark), (1.1, white), (8.1, cyan), (8.7, dark)):
                    clock.monotonic.return_value = 10. + offset
                    status = await self.wait_for(lambda s: s["state"] == "playing"
                                                 and all(o.last_frame == (color,) for o in self.outputs))
                    self.assertEqual(status["session_id"], started["session_id"])
                    self.assertEqual(status["inputs"], {})
            finally:
                await self.runtime.stop_space(started["session_id"])

    async def test_stalled_output_joins_current_tick_and_wave_travels_one_meter_in_half_a_second(self):
        waiting, resume = threading.Event(), threading.Event()
        left, right = self.outputs
        connect = right.ensure_stream

        def block(brightness):
            waiting.set()
            if not resume.wait(3):
                raise TimeoutError()
            connect(brightness)

        for target in (self.left, self.right):
            await target.command({"brightness": 100})
        renderer = self.plan.renderer((await self.runtime.space_catalog())["wave_effect"], speed_mps=2)
        with (patch("wavefront.engine.playback.time") as clock,
              patch.object(SpacePlan, "renderer", wraps=renderer, return_value=renderer) as build,
              patch.object(right, "ensure_stream", side_effect=block),
              patch.object(right, "write_frame", wraps=right.write_frame) as writes):
            clock.monotonic.return_value = 10.0
            try:
                started = await self.start()
                await self.wait_for(lambda s: waiting.is_set() and s["frames"]["left"] >= 4)
                initial = left.last_frame
                self.assertEqual(initial, (renderer(0)[0],))
                self.assertFalse(writes.called)
                clock.monotonic.return_value = 10.5
                await self.wait_for(lambda s: left.last_frame != initial)
            finally:
                resume.set()
            await self.wait_for(lambda s: s["state"] == "playing")
            self.assertEqual(right.last_frame, initial)
            self.assertEqual(writes.call_args_list[0].args[0], list(initial))
            self.assertEqual(left.last_frame, (renderer(0.5)[0],))
            build.assert_called_once()
            await self.runtime.stop_space(started["session_id"])

    async def test_first_write_failure_and_later_delivery_failure_restore_both_outputs(self):
        left, right = self.outputs
        for first in (True, False):
            with self.subTest(first=first):
                if not first:
                    await self.start()
                    await self.wait_for(lambda s: s["state"] == "playing")
                with patch.object(right, "write_frame", side_effect=OSError("private key")) as io:
                    if first:
                        await self.start()
                    status = await self.wait_for(lambda s: s["state"] == "failed")
                    self.assertEqual(io.call_count, 1 if first else 3)
                self.assertNotIn("private key", str(status))
                self.assertEqual(left.last_frame, right.last_frame)
                self.assertEqual(left.last_frame, ((0, 0, 0),))
                self.assertFalse(any(d.has_lease(status["session_id"]) for d in self.runtime.manager.ordered_devices()))

    async def test_music_delivery_recovers_with_current_audio_while_peer_keeps_playing(self):
        right = self.outputs[1]
        original = right.write_frame
        recovered = []

        def intermittent(frame):
            if write.call_count <= 3:
                raise OSError("private")
            recovered.append(frame)
            original(frame)

        armed = await self.arm()
        self.assertEqual(armed["first_frame_ms"], {"left": None, "right": None})
        async with self.runtime.audio_input() as audio:
            await audio.push(AudioState(playing=True, album_colors=[(255, 0, 0)]))
            playing = await self.wait_for(lambda s: s["state"] == "playing")
            self.assertTrue(all(ms >= 0 for ms in playing["first_frame_ms"].values()))
            with patch.object(right, "write_frame", side_effect=intermittent) as write:
                await self.wait_for(lambda s: s["delivery_errors"]["right"] >= 1)
                await audio.push(AudioState(playing=True, loudness=1, album_colors=[(0, 255, 0)]))
                done = await self.wait_for(lambda s: bool(recovered))
            self.assertEqual(done["state"], "playing")
            self.assertEqual(done["session_id"], armed["session_id"])
            self.assertEqual(done["first_frame_ms"], playing["first_frame_ms"])
            self.assertEqual(done["delivery_errors"], {"left": 0, "right": 3})
            self.assertGreater(done["frames"]["left"], done["frames"]["right"])
            r, g, b = recovered[0][0]
            self.assertGreater(g, r)
            self.assertNotIn("private", str(done))

    async def test_music_retry_budget_is_bounded_and_explicit_refusal_is_terminal(self):
        for error, attempts in ((OSError, 6), (StreamUnavailableError, 1)):
            with self.subTest(error=error):
                await self.arm()
                async with self.runtime.audio_input() as audio:
                    await audio.push(AudioState(playing=True))
                    await self.wait_for(lambda s: s["state"] == "playing")
                    with patch.object(self.outputs[1], "ensure_stream", side_effect=error("private")) as start:
                        failed = await self.wait_for(lambda s: s["state"] == "failed")
                        self.assertEqual(start.call_count, attempts)
                    self.assertEqual(failed["delivery_errors"]["right"], attempts)
                    self.assertNotIn("private", str(failed))
                    self.assertTrue(all(d._owner is None for d in self.runtime.manager.ordered_devices()))

    async def test_manual_off_during_music_retries_prevents_reacquisition(self):
        await self.arm()
        async with self.runtime.audio_input() as audio:
            await audio.push(AudioState(playing=True))
            await self.wait_for(lambda s: s["state"] == "playing")
            with patch.object(self.outputs[1], "write_frame", side_effect=OSError()) as write:
                await self.wait_for(lambda s: s["delivery_errors"]["right"] >= 3)
                await self.right.command({"on": False})
                calls = write.call_count
                self.assertEqual((await self.runtime.playback_status())["state"], "stopped")
                left, right = self.runtime.manager.ordered_devices()
                self.assertIsNone(left._owner)
                self.assertIsNone(right._owner)
                # The original whole-engine input resumes on eligible devices.
                await audio.push(AudioState(playing=True))
                self.assertEqual(write.call_count, calls)
            self.assertEqual(left._owner, "sendspin")
            self.assertIsNone(right._owner)
            self.assertFalse(right.on)

    async def test_lost_output_never_reclaims_or_overwrites_a_new_owner(self):
        await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        dev = self.runtime.manager.devices["right"]
        dev.push_designer_frame([(22, 33, 44)])
        before = await self.right.virtual_frame()
        await self.wait_for(lambda s: s["state"] == "failed")
        self.assertTrue(dev.has_lease("designer"))
        self.assertEqual(await self.right.virtual_frame(), before)
        self.assertEqual(await self.left.virtual_frame(), ((0, 0, 0),))

    async def test_cancellation_while_compiling_does_not_orphan_playback(self):
        waiting, resume = threading.Event(), threading.Event()
        compile_plan = self.runtime._spaces.compile

        def block(*args):
            waiting.set()
            if not resume.wait(3):
                raise TimeoutError()
            return compile_plan(*args)

        with patch.object(self.runtime._spaces, "compile", side_effect=block):
            task = asyncio.create_task(self.start())
            self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
            task.cancel()
            resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual((await self.runtime.space_playback())["state"], "stopped")
            self.assertEqual(await self.left.virtual_frame(), ((0, 0, 0),))

    async def test_explicit_stop_during_first_frame_io_error_finishes_stopped(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        before = await self.left.virtual_frame()
        waiting, abort = threading.Event(), threading.Event()

        def fail_on_abort(_brightness):
            waiting.set()
            if not abort.wait(3):
                raise TimeoutError()
            raise OSError("connection aborted")

        with patch.object(right, "ensure_stream", side_effect=fail_on_abort):
            started = await self.start()
            try:
                await self.wait_for(lambda s: waiting.is_set() and s["frames"]["left"] >= 1)
                stop_task = asyncio.create_task(self.runtime.stop_space(started["session_id"]))
                await self.wait_for(lambda s: s["state"] == "stopping")
            finally:
                abort.set()
            stopped = await stop_task
        self.assertEqual(stopped["state"], "stopped")
        self.assertIsNone(stopped["error"])
        self.assertEqual((await self.runtime.space_playback())["state"], "stopped")
        self.assertEqual(left.last_frame, before)
        self.assertEqual(right.last_frame, ((0, 0, 0),))
        self.assertFalse(any(d.has_lease(started["session_id"]) for d in self.runtime.manager.ordered_devices()))

    async def test_stream_unavailable_rollback_restores_started_output_without_touching_unavailable_output(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        before = await self.left.virtual_frame()
        waiting, fail = threading.Event(), threading.Event()

        def refuse(_brightness):
            waiting.set()
            if not fail.wait(3):
                raise TimeoutError()
            raise StreamUnavailableError("busy elsewhere")

        with (patch.object(right, "ensure_stream", side_effect=refuse),
              patch.object(right, "stop_stream", wraps=right.stop_stream) as stop_stream,
              patch.object(right, "set_power", wraps=right.set_power) as set_power,
              patch.object(right, "set_rgb", wraps=right.set_rgb) as set_rgb,
              patch.object(right, "write_frame", wraps=right.write_frame) as write_frame):
            started = await self.start()
            try:
                await self.wait_for(lambda s: waiting.is_set() and s["frames"]["left"] >= 1)
            finally:
                fail.set()
            status = await self.wait_for(lambda s: s["state"] == "failed")
        self.assertEqual(left.last_frame, before)
        stop_stream.assert_not_called()
        set_power.assert_not_called()
        set_rgb.assert_not_called()
        write_frame.assert_not_called()
        self.assertFalse(any(d.has_lease(started["session_id"]) for d in self.runtime.manager.ordered_devices()))
        self.assertEqual(status["session_id"], started["session_id"])

    async def test_command_display_stops_active_managed_display_stream(self):
        display = await self.runtime.assemble_display(name="Pair", member_ids=["left", "right"])
        managed = self.runtime.manager.displays[display.display_id]
        catalog = await self.runtime.display_catalog()
        await display.command({"effect": "3D: Rings"})
        async with asyncio.timeout(2):
            while any(d._owner != display.display_id for d in self.runtime.manager.ordered_devices()):
                await asyncio.sleep(0.01)
        await self.runtime.command_display(display.display_id, {"rgb": [12, 34, 56]}, revision=catalog["revision"])
        self.assertIsNone(managed._stream_thread)
        self.assertEqual(managed.mode, "color")
        await asyncio.sleep(0.12)
        for target in (self.left, self.right):
            self.assertEqual(await target.virtual_frame(), ((12, 34, 56),))
        self.assertTrue(all(d._owner is None for d in self.runtime.manager.ordered_devices()))

        await display.command({"effect": "3D: Rings"})
        async with asyncio.timeout(2):
            while any(d._owner != display.display_id for d in self.runtime.manager.ordered_devices()):
                await asyncio.sleep(0.01)
        await self.runtime.command_display(display.display_id, {"on": False}, revision=catalog["revision"])
        self.assertIsNone(managed._stream_thread)
        self.assertEqual(managed.mode, "off")
        await asyncio.sleep(0.12)
        self.assertFalse(any(d.on for d in self.runtime.manager.ordered_devices()))

    async def test_mid_playback_reverse_and_removal_cancel_and_restore_active_session(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        await self.right.command({"rgb": [40, 50, 60], "brightness": 100})
        left_before = await self.left.virtual_frame()
        right_before = await self.right.virtual_frame()

        first = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        await self.right.update_config({"reverse": True})
        status = await self.wait_for(lambda s: s["state"] == "failed")
        self.assertIn("Control changed", status["error"])
        self.assertEqual(left.last_frame, left_before)
        self.assertEqual(right.last_frame, right_before)
        self.assertFalse(any(d.has_lease(first["session_id"]) for d in self.runtime.manager.ordered_devices()))

        self.revision = (await self.runtime.space_catalog())["revision"]
        second = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        await self.right.remove()
        status = await self.wait_for(lambda s: s["state"] == "failed")
        self.assertIn("Control changed", status["error"])
        self.assertEqual(left.last_frame, left_before)
        self.assertNotIn("right", self.runtime.manager.devices)
        self.assertFalse(self.runtime.manager.devices["left"].has_lease(second["session_id"]))

    async def test_restore_error_during_worker_cleanup_still_completes_session(self):
        left, right = self.outputs
        await self.left.command({"rgb": [10, 20, 30], "brightness": 100})
        await self.right.command({"rgb": [40, 50, 60], "brightness": 100})
        left_before = await self.left.virtual_frame()

        started = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        with patch.object(right, "set_rgb", side_effect=OSError("private restore failure")):
            async with asyncio.timeout(4):
                stopped = await self.runtime.stop_space(started["session_id"])
        self.assertEqual(stopped["state"], "failed")
        self.assertIn("Could not restore", stopped["error"])
        self.assertNotIn("private restore failure", str(stopped))
        self.assertEqual(left.last_frame, left_before)
        self.assertFalse(any(d.has_lease(started["session_id"]) for d in self.runtime.manager.ordered_devices()))

        follow_up = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        ended = await self.runtime.stop_space(follow_up["session_id"])
        self.assertEqual(ended["state"], "stopped")

    async def test_concurrent_start_space_allows_only_one_winner_without_leaking_streams(self):
        compile_plan = self.runtime._spaces.compile
        barrier = threading.Barrier(2, timeout=3)

        def synchronized_compile(*args):
            barrier.wait()
            return compile_plan(*args)

        with patch.object(self.runtime._spaces, "compile", side_effect=synchronized_compile):
            results = await asyncio.gather(self.start(), self.start(), return_exceptions=True)
        conflicts = [r for r in results if isinstance(r, LayoutConflictError)]
        winners = [r for r in results if isinstance(r, dict)]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        active = await self.wait_for(lambda s: s["state"] == "playing")
        self.assertEqual(active["session_id"], winner["session_id"])
        stopped = await self.runtime.stop_space(winner["session_id"])
        self.assertEqual(stopped["state"], "stopped")
        self.assertFalse(any(d.has_lease(winner["session_id"]) for d in self.runtime.manager.ordered_devices()))
        for output in self.outputs:
            self.assertEqual(output.last_frame, ((0, 0, 0),))

    async def test_independent_displays_update_stop_and_restore_only_their_outputs(self):
        revision = (await self.runtime.display_catalog())["revision"]
        await self.left.command({"rgb": [8, 12, 16], "brightness": 100})
        before = await self.left.virtual_frame()
        left, right = await asyncio.gather(
            self.runtime.start_display("device:left", revision=revision, effect="3D: Gyroid"),
            self.runtime.start_display("device:right", revision=revision, effect="Stream: Rainbow"),
        )
        a, b = left["session_id"], right["session_id"]
        self.assertNotEqual(a, b)
        status = await self.wait_for(lambda s: len(s["sessions"]) == 2 and
                                     all(row["state"] == "playing" for row in s["sessions"]))
        self.assertEqual({row["target_id"] for row in status["sessions"]}, set(self.selection["display_ids"]))
        self.assertEqual([d._owner for d in self.runtime.manager.ordered_devices()], [a, b])
        with self.assertRaises(LayoutConflictError):
            await self.start()
        edited = await self.runtime.update_animation(a, effect="3D: Spin", style={"palette": "Winter Ice"})
        self.assertEqual(edited["device_ids"], ["left"])
        self.assertEqual(edited["effect"], "3D: Spin")
        frames = next(s["frames"]["right"] for s in status["sessions"] if s["session_id"] == b)
        await self.runtime.stop_playback(a)
        self.assertEqual(await self.left.virtual_frame(), before)
        live = await self.wait_for(lambda s: s["frames"]["right"] > frames)
        self.assertEqual([s["session_id"] for s in live["sessions"]], [b])
        self.assertEqual((live["effect"], live["session_id"]), ("Stream: Rainbow", b))
        self.assertEqual(live["recent"][0]["session_id"], a)
        with self.assertRaises(LayoutConflictError):
            await self.runtime.stop_playback(a)
        with self.assertRaises(LayoutConflictError):
            await self.runtime.update_animation(a, effect="3D: Rings")

    async def test_disjoint_spaces_survive_failure_of_one_and_guard_display_aliases(self):
        for key in ("shelf", "lamp"):
            await self.runtime.add_device(dict(driver="virtual", device_id=key, pixel_count=1))
        display = await self.runtime.assemble_display(name="Tree", member_ids=["left", "right"])
        catalog = await self.runtime.space_catalog()
        self.revision = catalog["revision"]
        paired = dict(display_ids=["device:shelf", "device:lamp"])
        tree = await self.start()
        with self.assertRaises(LayoutConflictError):
            await self.runtime.start_display("display:" + display.id, revision=catalog["display_revision"])
        with self.assertRaises(LayoutConflictError):
            await self.runtime.start_space(dict(display_ids=["device:lamp", "device:left"]), revision=self.revision)
        self.assertIsNone(self.runtime.manager.devices["lamp"]._owner)
        room = await self.runtime.start_space(paired, revision=self.revision)
        await self.wait_for(lambda s: all(row["state"] == "playing" for row in s["sessions"]))
        await self.right.command({"on": False})
        result = await self.wait_for(lambda s: s["recent"] and s["recent"][0]["state"] == "stopped")
        self.assertEqual(result["recent"][0]["session_id"], tree["session_id"])
        self.assertFalse((await self.right.snapshot())["on"])
        self.assertIsNone(self.runtime.manager.devices["left"]._owner)
        self.assertEqual([s["session_id"] for s in result["sessions"]], [room["session_id"]])
        self.assertEqual(result["state"], "playing")

    async def test_armed_sessions_hold_outputs_and_both_follow_sendspin(self):
        revision = (await self.runtime.display_catalog())["revision"]
        for key in self.selection["display_ids"]:
            await self.runtime.start_display(key, revision=revision, effect="Bass Pulse", audio_source="sendspin")
        with self.assertRaises(LayoutConflictError):
            await self.start()
        async with self.runtime.audio_input() as audio:
            await audio.push(AudioState(playing=True, bass=1))
            live = await self.wait_for(lambda s: all(row["state"] == "playing" for row in s["sessions"]))
            self.assertEqual(len(live["sessions"]), 2)
            for row in live["sessions"]:
                device, = row["device_ids"]
                self.assertEqual(self.runtime.manager.devices[device]._owner, row["session_id"])
            await audio.release()
            paused = await self.runtime.playback_status()
            self.assertEqual([row["state"] for row in paused["sessions"]], ["waiting", "waiting"])
            with self.assertRaises(LayoutConflictError):
                await self.start()

    async def test_stopping_session_reserves_entire_route_until_final_restore(self):
        revision = (await self.runtime.display_catalog())["revision"]
        live = await self.start()
        await self.wait_for(lambda s: s["state"] == "playing")
        blocked, resume = threading.Event(), threading.Event()
        original = self.outputs[1].set_power

        def slow_restore(on):
            blocked.set()
            if not resume.wait(3):
                raise TimeoutError()
            original(on)

        # Compile the contender first so this tests reservation independently
        # of the catalog snapshot lock on the stalled output.
        plan = await self.runtime.compile_display("device:left")
        with patch.object(self.outputs[1], "set_power", side_effect=slow_restore):
            stopping = asyncio.create_task(self.runtime.stop_playback(live["session_id"]))
            try:
                self.assertTrue(await asyncio.to_thread(blocked.wait, 2))
                await self.wait_for(lambda s: s["state"] == "stopping" and
                                    self.runtime.manager.devices["left"]._owner is None)
                with patch.object(self.runtime._spaces, "compile", return_value=plan):
                    with self.assertRaises(LayoutConflictError):
                        await self.runtime.start_display("device:left", revision=revision)
            finally:
                resume.set()
                await stopping
        await self.runtime.start_display("device:left", revision=revision)

    async def test_retired_results_are_bounded_and_detached(self):
        for _ in range(11):
            armed = await self.arm()
            await self.runtime.stop_playback(armed["session_id"])
            self.assertEqual(self.runtime._playback._sessions, {})
        result = await self.runtime.playback_status()
        self.assertEqual(result["sessions"], [])
        self.assertEqual(len(result["recent"]), 8)
        result["recent"][0]["device_ids"].clear()
        self.assertEqual((await self.runtime.playback_status())["recent"][0]["device_ids"], ["left", "right"])
        await self.arm()
        await asyncio.to_thread(self.runtime._playback.close)
        self.assertEqual(self.runtime._playback._sessions, {})
