"""Independent renderers for music destinations, using real playback workers."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import AsyncMock, patch

from wavefront.engine import AudioState, EngineNotRunningError, EngineRuntime, LayoutConflictError, RuntimeConfig


class MusicTargetsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = RuntimeConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            devices=[dict(driver="virtual", device_id=k, pixel_count=3) for k in ("a", "b", "lamp")])
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config))
        self.tree = await self.engine.assemble_display(name="MEGATREE", member_ids=["a", "b"])
        self.key = "display:" + self.tree.id
        self.lamp = "device:lamp"
        self.ids = [self.key, self.lamp]
        result = await self.engine.save_space(dict(name="Test", display_ids=self.ids),
                                             revision=(await self.engine.space_catalog())["revision"])
        self.space = "space:" + result["space_id"]
        self.beat = AudioState(playing=True, loudness=1, bass=1, album_colors=[(0, 255, 0)])
        self.devices = self.engine.manager.ordered_devices()

    async def listen(self, key):
        return await self.enterAsyncContext(self.engine.target_audio_input(key))

    async def play(self, channel, sample=None):
        await channel.push(sample or self.beat)
        async with asyncio.timeout(3):
            while channel.status()["state"] == "starting":
                await asyncio.sleep(.01)
        self.assertEqual(channel.status()["state"], "playing", channel.status())

    async def test_explicit_reclaim_checks_scope_drains_first_and_coalesces_leave(self):
        channel = await self.listen(self.space)
        sent, finish = asyncio.Event(), asyncio.Event()

        async def leave():
            sent.set()
            await finish.wait()
            raise OSError("offline")

        callback = AsyncMock(side_effect=leave)
        key = await channel.begin(leave=callback)
        await self.play(channel)
        ctrl = channel.status()["control"]
        member = (await self.tree.snapshot())["control"]
        self.assertEqual(member["owner_target_id"], self.space)
        self.assertEqual(member["actions"], [])
        self.assertIsNone(member["guard"])
        for target, seen, guard in [(self.lamp, key, ctrl["guard"]), (self.space, key, "old"),
                                    (self.space, "old", ctrl["guard"])]:
            with self.assertRaises(LayoutConflictError):
                await self.engine.take_control(target, control_session_id=seen, if_control=guard)
        callback.assert_not_called()
        with self.assertRaises(LayoutConflictError):
            await self.engine.devices["lamp"].command({"rgb": [0, 0, 1]})
        await self.engine.devices["lamp"].command({"brightness": 50, "on": True})
        self.assertEqual(channel.status()["control"], ctrl)

        def reclaim():
            return self.engine.take_control(self.space, control_session_id=key, if_control=ctrl["guard"])

        first = asyncio.create_task(reclaim())
        await asyncio.wait_for(sent.wait(), 2)
        try:
            self.assertTrue(all(d._owner is None for d in self.devices))
            await channel.push(self.beat)
            self.assertEqual(channel.status()["state"], "reclaimed")
            duplicate = asyncio.create_task(reclaim())
            await asyncio.sleep(.02)
        finally:
            finish.set()
        a, b = await asyncio.gather(first, duplicate)
        self.assertEqual(a, b)
        self.assertEqual((a["local"], a["departure"]), ("reclaimed", "unconfirmed"))
        callback.assert_awaited_once()
        await channel.release()
        await self.play(channel)
        self.assertNotEqual(channel.status()["session_id"], key)
        with self.assertRaises(LayoutConflictError):
            await reclaim()
        await channel.release()
        callback.assert_awaited_once()

    async def test_direct_local_writers_survive_named_space_and_return_independently(self):
        await self.tree.command({"effect": "3D: Rings"})
        await self.engine.devices["lamp"].command({"effect": "3D: Rings"})
        await asyncio.sleep(.1)
        direct = [self.engine.manager.control.direct(d) for d in self.devices]
        self.assertTrue(all(direct))
        channel = await self.listen(self.space)
        await self.play(channel)
        await asyncio.sleep(.15)
        self.assertTrue(all(d._owner == channel.session_id for d in self.devices))
        await channel.release()
        await asyncio.sleep(.2)
        self.assertEqual([self.engine.manager.control.direct(d) for d in self.devices], direct)
        self.assertTrue(all(d.mode == "stream" and d.effect.endswith("Rings") for d in self.devices))
        self.assertTrue(all(not run.pacer.stopped for run in direct))

    async def test_armed_effect_yields_to_named_input_free_effect(self):
        row = await self.engine.start_display(self.lamp, revision=(await self.engine.display_catalog())["revision"],
                                              effect="Bass Pulse", audio_source="sendspin")
        async with self.engine.audio_input() as passive:
            await passive.push(self.beat)
            await asyncio.sleep(.1)
            channel = await self.enterAsyncContext(self.engine.target_audio_input(self.lamp, effect="3D: Rings"))
            await self.play(channel, AudioState(playing=True))
            ctrl = channel.status()["control"]
            self.assertEqual(ctrl["effect"], "3D: Rings")
            self.assertEqual((await self.engine.playback_status())["state"], "suspended")
            await channel.set_effect("Bass Pulse", speed_mps=None, origin_id=None)
            self.assertEqual(channel.status()["control"]["guard"], ctrl["guard"])
            await channel.release()
            await passive.push(self.beat)
            await asyncio.sleep(.1)
            self.assertEqual(self.devices[-1]._owner, row["session_id"])
            self.assertEqual((await self.engine.playback_status())["state"], "playing")

    async def test_destination_can_select_a_dual_purpose_preset_without_restarting(self):
        await self.engine.save_preset({"name": "Custom", "category": "both", "layers": [{"generator": "gradient"}]})
        catalog = await self.engine.music_catalog()
        preset, = [k for k, name in catalog["preset_names"].items() if name == "Custom"]
        self.assertIn(preset, catalog["effects"])
        channel = await self.listen(self.key)
        await self.play(channel)
        key = channel.session_id
        await channel.set_effect(preset, speed_mps=None, origin_id=None)
        await self.play(channel)
        self.assertEqual(channel.status()["audio_requirement"], "optional")
        self.assertEqual(channel.status()["session_id"], key)

    async def test_partial_first_write_failure_restores_original_direct_writers(self):
        row = await self.engine.start_display(self.key, revision=(await self.engine.display_catalog())["revision"],
                                              effect="3D: Rings")
        await asyncio.sleep(.1)
        channel = await self.listen(self.space)
        with patch.object(self.devices[-1]._output, "write_frame", side_effect=OSError("lost bridge")):
            await channel.push(self.beat)
            async with asyncio.timeout(3):
                while channel.status()["state"] != "failed":
                    await asyncio.sleep(.01)
        await asyncio.sleep(.1)
        self.assertTrue(all(d._owner == row["session_id"] for d in self.devices[:2]))
        self.assertIsNone(self.devices[-1]._owner)
        self.assertEqual((await self.engine.playback_status())["state"], "playing")

    async def test_passive_input_gap_during_borrow_does_not_retire_the_arm(self):
        row = await self.engine.start_display(self.lamp, revision=(await self.engine.display_catalog())["revision"],
                                              effect="Bass Pulse", audio_source="sendspin")
        async with self.engine.audio_input() as passive:
            await passive.push(self.beat)
            await asyncio.sleep(.1)
            channel = await self.listen(self.lamp)
            await self.play(channel)
            await passive.release()
            self.assertEqual((await self.engine.playback_status())["state"], "waiting")
            await channel.release()
            await passive.push(self.beat)
            await asyncio.sleep(.1)
            self.assertEqual(self.devices[-1]._owner, row["session_id"])

    async def test_ineligible_space_never_interrupts_the_admitted_display(self):
        tree, room = await self.listen(self.key), await self.listen(self.space)
        await self.play(tree)
        key = tree.session_id
        await self.engine.devices["lamp"].command({"sync_source": "off"})
        await room.push(self.beat)
        self.assertEqual(room.status()["state"], "failed")
        await self.play(tree)
        self.assertEqual(tree.session_id, key)

    async def test_off_retires_the_space_once_and_delayed_release_cannot_end_its_successor(self):
        room = await self.listen(self.space)
        leave = AsyncMock(return_value=False)
        old = await room.begin(leave=leave)
        await self.play(room)
        await self.engine.devices["lamp"].command({"on": False})
        async with asyncio.timeout(2):
            while not leave.await_count:
                await asyncio.sleep(.005)
        self.assertFalse(self.devices[-1].on)
        self.assertTrue(all(d._owner is None for d in self.devices))
        await self.engine.devices["lamp"].command({"on": True})
        await room.push(self.beat)
        self.assertEqual(room.status()["state"], "reclaimed")
        await room.release(old)
        await self.play(room)
        current = room.session_id
        await room.release(old)
        room.feed(old, self.beat)
        self.assertEqual(room.status()["session_id"], current)
        self.assertNotEqual(old, current)
        leave.assert_awaited_once()

    async def test_defaults_deduplicate_copy_and_keep_space_references(self):
        source, = (d := await self.engine.display_catalog())["displays"]
        copy = await self.engine.save_display(
            dict(name="XmasTree", kind="cloud", points=source["points"], outputs=source["outputs"]),
            revision=d["revision"])
        await self.engine.save_space(dict(name="Test", display_ids=[copy["display_id"], self.lamp]),
                                     revision=(await self.engine.space_catalog())["revision"],
                                     space_id=self.space.removeprefix("space:"))
        catalog = await self.engine.music_catalog()
        self.assertEqual([r["id"] for r in catalog["targets"] if r["default_enabled"]],
                         [self.key, self.lamp, self.space])
        self.assertEqual(catalog["targets"][-1]["display_ids"], [copy["display_id"], self.lamp])
        await self.play(await self.listen(self.space))

    async def test_independent_colors_preemption_release_and_no_global_fanout(self):
        tree, lamp, space = [await self.listen(k) for k in (*self.ids, self.space)]
        red = AudioState(playing=True, loudness=1, bass=1, album_colors=[(255, 0, 0)])
        await self.play(tree)
        external = (await self.engine.display_target(self.key).snapshot())["control"]
        self.assertEqual((external["mode"], external["controller"], external["execution"]),
                         ("external", "sendspin", "wavefront"))
        self.assertEqual(external["owner_target_id"], self.key)
        self.assertNotIn("stop", external["actions"])
        self.assertIsNone(self.devices[-1]._owner)
        await self.play(lamp, red)
        self.assertEqual((await self.engine.space_playback())["state"], "idle")
        for d in self.devices[:2]:
            r, g, b = d._output.last_frame[0]
            self.assertGreater(g, r)
        r, g, b = self.devices[-1]._output.last_frame[0]
        self.assertGreater(r, g)
        await self.play(space)
        for ch in (tree, lamp):
            await ch.push(self.beat)
            self.assertEqual(ch.status()["state"], "blocked")
        self.assertEqual({d._owner for d in self.devices}, {space.status()["session_id"]})
        await space.release()
        await self.play(lamp)
        self.assertTrue(all(d._owner is None for d in self.devices[:2]))
        await lamp.release()
        self.assertTrue(all(d._owner is None for d in self.devices))

    async def test_blocked_source_manual_control_stale_layout_and_duplicate_producers(self):
        target = await self.listen(self.space)
        with self.assertRaises(RuntimeError):
            await self.listen(self.space)
        await self.engine.devices["lamp"].command({"sync_source": "off"})
        await target.push(self.beat)
        self.assertIn("Enable Sendspin", target.status()["error"])
        self.assertTrue(all(d._owner is None for d in self.devices))
        await target.release()
        await self.engine.devices["lamp"].command({"sync_source": "sendspin_targets"})
        async with self.engine.audio_input() as legacy:
            await legacy.push(self.beat)
            self.assertIsNone(self.devices[-1]._owner)
        await self.play(target)
        await self.engine.devices["lamp"].command({"on": False})
        async with asyncio.timeout(3):
            while target.status()["state"] != "failed":
                await asyncio.sleep(.02)
        await target.push(self.beat)
        self.assertFalse(self.devices[-1].on)
        await target.release()
        await self.tree.remove()
        await target.push(self.beat)
        self.assertEqual(target.status()["state"], "failed")
        self.assertTrue(all(d._owner is None for d in self.devices))

    async def test_track_boundary_discards_previous_pulses_while_writers_stay_active(self):
        channel = await self.listen(self.lamp)
        await self.play(channel)
        before = channel.status()
        lamp = self.devices[-1]
        self.assertTrue(channel.reset_track())
        async with asyncio.timeout(1):
            while channel.status()["frames"]["lamp"] <= before["frames"]["lamp"] + 1:
                await asyncio.sleep(.01)
        self.assertEqual(channel.status()["session_id"], before["session_id"])
        self.assertLess(lamp._output.last_frame[0][1], 20)
        self.assertGreater(lamp._output.last_frame[0][1], 0)

    async def test_failed_space_does_not_block_overlapping_display_or_space(self):
        other = await self.engine.save_space(
            dict(name="Second", display_ids=self.ids),
            revision=(await self.engine.space_catalog())["revision"])
        other_space_id = "space:" + other["space_id"]
        space, tree, other_space = [await self.listen(k) for k in (self.space, self.key, other_space_id)]
        await self.play(space)
        await self.engine.devices["lamp"].command({"on": False})
        async with asyncio.timeout(3):
            while space.status()["state"] != "failed":
                await asyncio.sleep(.02)
        self.assertTrue(space.claimed)
        self.assertFalse(space.active())
        # Dead space still refuses to reacquire lamp on continued audio ticks...
        await space.push(self.beat)
        self.assertFalse(self.devices[-1].on)
        # ...but does NOT block an overlapping display from claiming immediately.
        await self.play(tree)
        self.assertEqual({d._owner for d in self.devices[:2]}, {tree.status()["session_id"]})
        # Nor does it block another overlapping space once lamp is available again.
        await self.engine.devices["lamp"].command({"on": True})
        await self.play(other_space)
        self.assertEqual({d._owner for d in self.devices}, {other_space.status()["session_id"]})
        self.assertEqual(space.status()["state"], "failed")

    async def test_concurrent_runtime_stop_drains_inflight_target_close_before_driver_teardown(self):
        target = await self.listen(self.space)
        await self.play(target)
        closing_started = threading.Event()
        allow_finish = threading.Event()
        events = []
        orig_player_close = target.player.close
        lamp_output = self.devices[-1]._output
        orig_driver_close = lamp_output.close

        def slow_player_close(*args, **kwargs):
            closing_started.set()
            assert allow_finish.wait(5)
            events.append("player_closed")
            return orig_player_close(*args, **kwargs)

        def tracked_driver_close(*args, **kwargs):
            events.append("driver_closed")
            return orig_driver_close(*args, **kwargs)

        with patch.object(target.player, "close", side_effect=slow_player_close), \
                patch.object(lamp_output, "close", side_effect=tracked_driver_close):
            close_task = asyncio.create_task(target.close())
            self.assertTrue(await asyncio.to_thread(closing_started.wait, 2))
            stop_task = asyncio.create_task(self.engine.stop())
            await asyncio.sleep(.05)
            self.assertFalse(stop_task.done())
            self.assertEqual(events, [])
            allow_finish.set()
            await asyncio.gather(close_task, stop_task)
        self.assertEqual(events, ["player_closed", "driver_closed"])
        self.assertNotIn(self.space, self.engine._music_targets.inputs)

    async def test_eager_validation_of_speed_and_origin_on_entry(self):
        for kwargs in (
            dict(speed_mps=0),
            dict(speed_mps=-1),
            dict(speed_mps=101),
            dict(speed_mps=True),
            dict(speed_mps=float("nan")),
            dict(speed_mps=float("inf")),
            dict(origin_id="missing"),
            dict(origin_id=123),
            dict(effect="3D Spectrum", speed_mps=3),
            dict(effect="3D Spectrum", origin_id=self.lamp),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                async with self.engine.target_audio_input(self.space, **kwargs):
                    pass
        self.assertNotIn(self.space, self.engine._music_targets.inputs)
        async with self.engine.target_audio_input(self.space, effect="Bass Pulse", speed_mps=5,
                                                  origin_id=self.lamp) as channel:
            await self.play(channel)
            self.assertEqual(channel.status()["speed_mps"], 5)
            self.assertEqual(channel.status()["origin_id"], self.lamp)

    async def test_shutdown_releases_and_rejects_stale_producer(self):
        async with self.engine.target_audio_input(self.lamp) as closed_channel:
            await self.play(closed_channel)
        with self.assertRaises(RuntimeError) as ctx:
            await closed_channel.push(self.beat)
        self.assertNotIsInstance(ctx.exception, EngineNotRunningError)
        with self.assertRaises(RuntimeError) as ctx:
            await closed_channel.release()
        self.assertNotIsInstance(ctx.exception, EngineNotRunningError)

        target = await self.listen(self.space)
        await self.play(target)
        await self.engine.stop()
        with self.assertRaises(EngineNotRunningError):
            await target.push(self.beat)
        with self.assertRaises(EngineNotRunningError):
            await target.release()
