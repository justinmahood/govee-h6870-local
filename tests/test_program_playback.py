"""T27 and T29. A test-only show drives both the virtual room and an outside driver."""

import asyncio
from io import BytesIO
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from examples.rgb_output import RGBStreamDriver
from wavefront.engine import AudioState, DriverRegistry, EngineConfig, EngineRuntime, LayoutConflictError
from wavefront.engine.animations import Animation, EffectStyle, WAVE
from wavefront.engine.programs import TimedProgram
from wavefront.rendering.spatial import lerp_palette, scale_rgb


def show(tree, spot, trace):
    def bind(geometry):
        a, b = geometry.span(tree), geometry.span(spot)
        rings = Animation(geometry.local[a], "3D: Rings", EffectStyle())
        wave = Animation(geometry.placed, WAVE, EffectStyle())

        def sample(t, _audio):
            trace.append(t)
            if t >= 12:
                return wave(t - 10)
            frame = [(0, 0, 0)] * len(geometry.placed)
            frame[a] = rings(t)
            amber = scale_rgb((255, 126, 0), .6 + .4 * math.cos(t * math.pi))
            frame[b] = [amber] * (b.stop - b.start)
            if t < 10:
                return frame
            f = (t - 10) / 2
            return [tuple(round(x + (y - x) * f) for x, y in zip(old, new, strict=True))
                    for old, new in zip(frame, wave(t - 10), strict=True)]

        return sample

    return TimedProgram("Evening", 30, bind)


def scaled(frame, level):
    return tuple(tuple((v * level + 50) // 100 for v in rgb) for rgb in frame)


class TestProgramPlayback(unittest.IsolatedAsyncioTestCase):
    async def room(self, strip=False):
        self.stream = BytesIO()
        drivers = DriverRegistry()
        drivers.register("strip", lambda _: RGBStreamDriver(self.stream, 17))
        config = EngineConfig(data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False)
        self.engine = await self.enterAsyncContext(EngineRuntime(config, drivers=drivers))
        self.tree = [await self.engine.add_device(dict(driver="virtual", device_id=key, pixel_count=250))
                     for key in ("upper", "lower")]
        tree = await self.engine.assemble_display(name="Tree", member_ids=["upper", "lower"])
        self.spot = await self.engine.add_device(dict(driver="strip", device_id="strip") if strip else
                                                 dict(driver="virtual", device_id="spot", pixel_count=1))
        self.targets = [*self.tree, self.spot]
        self.levels = [100, 80, 50]
        self.colors = [(100, 20, 30), (10, 100, 70), (80, 50, 120)]
        for target, color, level in zip(self.targets, self.colors, self.levels, strict=True):
            await target.command({"rgb": list(color), "brightness": level})
        self.ids = [tree.display_id, self.spot.display_id]
        self.selection = dict(display_ids=self.ids, placements={
            self.ids[0]: {"position": [-1, 0, 1], "scale": [1.5, 1.5, 1.5]}, self.ids[1]: {"position": [2, 0, 1]},
        })
        self.plan = await self.engine.compile_space(self.selection)
        self.trace = []
        self.program = show(*self.ids, self.trace)

    async def start(self, program=None):
        return await self.engine.start_space(self.selection, revision=self.plan.revision,
                                             effect=program or self.program)

    async def wait(self, condition):
        async with asyncio.timeout(4):
            while not condition(row := await self.engine.playback_status()):
                await asyncio.sleep(.005)
            return row

    async def check_outputs(self, frame):
        for i, (target, pixels) in enumerate(zip(self.targets, (frame[:250], frame[250:500], frame[500:]), strict=True)):
            expected = scaled(pixels, self.levels[i])
            if target is self.spot and len(pixels) == 17:
                self.assertEqual(self.stream.getvalue()[-51:], bytes(v for rgb in expected for v in rgb))
            else:
                self.assertEqual(await target.virtual_frame(), expected)

    async def interrupt(self, *, strip=True):
        await self.room(strip=strip)
        saved = await self.engine.save_space({"name": "Room", **self.selection}, revision=self.plan.revision)
        self.plan = await self.engine.compile_space(self.selection)
        self.room_id = "space:" + saved["space_id"]
        channel = await self.enterAsyncContext(self.engine.target_audio_input(self.room_id))
        self.clock = self.enterContext(patch("wavefront.engine.playback.time"))
        self.enterContext(patch("wavefront.engine.target_audio.time", self.clock))
        self.clock.monotonic.return_value = 100.
        self.restores = [self.enterContext(patch.object(d._output, "set_rgb", wraps=d._output.set_rgb))
                         for d in self.engine.manager.ordered_devices()]
        self.original = (await self.start())["session_id"]
        await self.wait(lambda row: row["state"] == "playing")
        self.clock.monotonic.return_value = 111.
        await self.wait(lambda row: 11 in self.trace)
        await channel.push(AudioState(playing=True))
        async with asyncio.timeout(3):
            while channel.status()["state"] == "starting":
                await asyncio.sleep(.005)
        self.assertEqual(channel.status()["state"], "playing")
        await asyncio.sleep(.12)
        row = await self.engine.playback_status()
        self.assertEqual(row["state"], "suspended", row)
        self.assertEqual(row["session_id"], self.original)
        return channel

    async def advance_with_music(self, channel, until):
        # Keep the destination's audio fresh as the interrupted show ages.
        while self.clock.monotonic.return_value < until:
            self.clock.monotonic.return_value += 1.
            await channel.push(AudioState(playing=True))

    async def test_reclaim_mid_show_keeps_original_time_and_device_returns(self):
        await self.check_mid_show_reclaim(strip=True)

    async def test_reclaim_mid_show_with_one_pixel_spot(self):
        await self.check_mid_show_reclaim(strip=False)

    async def check_mid_show_reclaim(self, *, strip):
        channel = await self.interrupt(strip=strip)
        owner = channel.status()["control"]
        await self.spot.command({"brightness": 40})
        self.levels[-1] = 40
        await self.advance_with_music(channel, 116.)
        counts = (await self.engine.playback_status())["frames"]
        await self.engine.take_control(self.room_id, control_session_id=owner["control_session_id"],
                                       if_control=owner["guard"])
        await channel.push(AudioState(playing=True))
        row = await self.wait(lambda r: all(r["frames"][k] > n + 1 for k, n in counts.items()))
        self.assertEqual(row["session_id"], self.original)
        self.assertFalse(any(r.called for r in self.restores))
        await self.check_outputs([lerp_palette(EffectStyle().colors, (x - 6) / 4)
                                  for x, _, _ in self.plan.points])
        self.clock.monotonic.return_value = 130.
        await self.wait(lambda row: row["state"] == "stopped")
        self.assertEqual([r.call_count for r in self.restores], [1, 1, 1])

    async def test_expired_show_cannot_resume_on_natural_release(self):
        channel = await self.interrupt()
        await self.advance_with_music(channel, 130.)
        await self.wait(lambda row: row["state"] == "stopped")
        self.assertEqual(channel.status()["state"], "playing")
        self.assertFalse(any(r.called for r in self.restores))
        await channel.release()
        self.assertEqual([r.call_count for r in self.restores], [1, 1, 1])
        self.assertNotIn(30, self.trace)

    async def test_stop_while_suspended_does_not_disturb_the_borrower(self):
        channel = await self.interrupt()
        await self.engine.stop_playback(self.original)
        self.assertEqual(channel.status()["state"], "playing")
        self.assertFalse(any(r.called for r in self.restores))
        await channel.release()
        self.assertEqual([r.call_count for r in self.restores], [1, 1, 1])

    async def test_logical_frame_producer_scatters_spot_first_without_a_renderer(self):
        await self.room()
        plan = await self.engine.compile_space({**self.selection, "display_ids": self.ids[::-1]})
        colors = [(i % 256, (i * 13) % 251, 255 - i // 2) for i in range(501)]
        async with self.engine.pixel_input() as pixels:
            targets = {target.id: target for target in pixels.targets()}
            buffers = {k: [(0, 0, 0)] * v.pixel_count for k, v in targets.items()}
            with patch.object(type(plan), "bind", side_effect=AssertionError("Unexpected renderer")):
                plan.scatter(colors, buffers)
                for key, frame in buffers.items():
                    await pixels.push(targets[key], frame)
            await self.check_outputs(colors[1:] + colors[:1])
            snapshot = await self.engine.snapshot()
            self.assertEqual(snapshot["active_runs"], [])
            self.assertEqual([c["execution"] for c in snapshot["external_controls"]], ["external_frames"] * 3)
        await self.check_outputs([self.colors[0]] * 250 + [self.colors[1]] * 250 + [self.colors[2]])

    async def test_partial_raw_interruption_suppresses_only_continuous_traffic_on_upper(self):
        await self.room()
        key = (await self.start())["session_id"]
        await self.wait(lambda r: r["state"] == "playing")
        raw = [(i, i // 2, 0) for i in range(250)]
        async with self.engine.pixel_input() as pixels:
            upper, lower, _ = pixels.targets()
            with patch("wavefront.engine.device_manager._packet_time", return_value=10.) as clock:
                await pixels.push(upper, raw)
                owner = (await self.tree[0].snapshot())["control"]
                self.assertEqual(owner["execution"], "external_frames")
                self.assertEqual(owner["owner_target_id"], "device:upper")
                counts = (await self.engine.playback_status())["frames"]
                row = await self.wait(lambda r: r["frames"]["lower"] > counts["lower"] + 2)
                self.assertEqual(row["suspended_device_ids"], ["upper"])
                self.assertEqual(row["frames"]["upper"], counts["upper"])
                self.assertEqual(await self.tree[0].virtual_frame(), tuple(raw))
                result = await self.engine.take_control("device:upper", control_session_id=owner["control_session_id"],
                                                        if_control=owner["guard"])
                self.assertEqual(result["departure"], "not_applicable")
                for t in range(11, 18):
                    clock.return_value = float(t)
                    await pixels.push(upper, raw)
                await self.wait(lambda r: r["frames"]["upper"] > counts["upper"] + 1)
                self.assertNotEqual(await self.tree[0].virtual_frame(), tuple(raw))
                await pixels.push(lower, raw)
                self.assertEqual(await self.tree[1].virtual_frame(), scaled(raw, self.levels[1]))
                clock.return_value = 20.
                await pixels.push(upper, raw)
                self.assertEqual(await self.tree[0].virtual_frame(), tuple(raw))
                with self.assertRaises(LayoutConflictError):
                    await self.engine.take_control("device:upper", control_session_id=owner["control_session_id"],
                                                   if_control=owner["guard"])
        row = await self.wait(lambda r: r["frames"]["lower"] > counts["lower"] + 4)
        self.assertEqual((row["session_id"], row["state"]), (key, "playing"))

    async def exercise(self, strip):
        await self.room(strip)
        n = 17 if strip else 1
        self.assertEqual(len(self.plan.points), 500 + n)
        clock = self.enterContext(patch("wavefront.engine.playback.time"))
        clock.monotonic.return_value = 100.
        manager = self.engine.manager
        instances = manager.ordered_devices()
        returns = [self.enterContext(patch.object(d, "_return_state", wraps=d._return_state)) for d in instances]
        restores = [self.enterContext(patch.object(d._output, "set_rgb", wraps=d._output.set_rgb)) for d in instances]
        admit = self.enterContext(patch.object(manager.control, "register", wraps=manager.control.register))
        preview = show(*self.ids, []).bind(self.plan.geometry)
        self.assertFalse(self.trace)
        start = await self.start()
        key = start["session_id"]
        status = await self.wait(lambda row: row["state"] == "playing")
        past = []
        colors = EffectStyle().colors
        for t in (0, 9, 10, 11, 12, 16, 29):
            past.append(t)
            clock.monotonic.return_value = 100. + t
            counts = status["frames"]
            status = await self.wait(lambda row: all(row["frames"][k] > c + 1 for k, c in counts.items()))
            self.assertEqual(self.trace, past)
            self.assertEqual(status["session_id"], key)
            self.assertEqual(len(status["sessions"]), 1)
            self.assertEqual([r["playback_id"] for r in (await self.engine.snapshot())["active_runs"]], [key])
            self.assertEqual([r.call_count for r in returns], [1, 1, 1])
            self.assertFalse(any(r.called for r in restores))
            frame = preview.sample(t, None)
            incoming = [lerp_palette(colors, (x - (t - 10)) / 4) for x, _, _ in self.plan.points]
            if t < 12:
                phase = (len(past) - 1) * .1 * .45 * 1.15
                opening = [scale_rgb(lerp_palette(colors, z * 1.4 - phase),
                                     .625 + .375 * math.sin((z - phase) * 3.5 * math.tau))
                           for _, _, z in self.plan.local_points[:500]]
                opening += [scale_rgb((255, 126, 0), .2 if t % 2 else 1)] * n
                expected = opening if t <= 10 else [tuple((x+y)/2 for x, y in zip(a, b))
                                                    for a, b in zip(opening, incoming)]
            else:
                expected = incoming
            self.assertLessEqual(max(abs(x-y) for a, b in zip(frame, expected, strict=True)
                                     for x, y in zip(a, b, strict=True)), 1)
            await self.check_outputs(frame)
            if t == 11:
                await self.spot.command({"brightness": 40})
                self.levels[-1] = 40
        admit.assert_called_once()
        self.assertNotIn(30, self.trace)
        clock.monotonic.return_value = 130.
        await self.wait(lambda row: row["state"] == "stopped")
        self.assertNotIn(30, self.trace)
        self.assertEqual([r.call_count for r in restores], [1, 1, 1])
        await self.check_outputs([self.colors[0]] * 250 + [self.colors[1]] * 250 + [self.colors[2]] * n)
        self.assertFalse((await self.engine.snapshot())["active_runs"])

    async def test_virtual_room(self):
        await self.exercise(False)

    async def test_same_show_on_independent_strip(self):
        await self.exercise(True)

    async def test_strip_connecting_across_fade_joins_the_current_wave(self):
        await self.room(True)
        clock = self.enterContext(patch("wavefront.engine.playback.time"))
        clock.monotonic.return_value = 50.
        entered, unblock = threading.Event(), threading.Event()
        driver = self.engine.manager.devices["strip"]._output
        connect = driver.ensure_stream

        def stall(level):
            entered.set()
            if not unblock.wait(4):
                raise TimeoutError()
            connect(level)

        with patch.object(driver, "ensure_stream", side_effect=stall), patch.object(
                driver, "write_frame", wraps=driver.write_frame) as writes:
            try:
                key = (await self.start())["session_id"]
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                await self.wait(lambda s: s["frames"]["upper"] >= 2)
                clock.monotonic.return_value = 66.
                await self.wait(lambda s: 16 in self.trace and s["frames"]["lower"] >= 4)
                writes.assert_not_called()
            finally:
                unblock.set()
            await self.wait(lambda s: s["state"] == "playing")
            expected = [lerp_palette(EffectStyle().colors, (x - 6) / 4) for x, _, _ in self.plan.points]
            self.assertEqual(writes.call_args_list[0].args[0], expected[-17:])
            await self.check_outputs(expected)
            await self.engine.stop_playback(key)

    async def test_invalid_scope_stop_during_fade_and_late_completion(self):
        await self.room()
        with patch("wavefront.engine.playback.time") as clock:
            clock.monotonic.return_value = 1.
            with self.assertRaisesRegex(ValueError, "outside"):
                await self.start(show(self.ids[0], "missing", []))
            self.assertEqual((await self.engine.playback_status())["state"], "idle")
            key = (await self.start())["session_id"]
            await self.wait(lambda row: row["state"] == "playing")
            first = self.engine._playback._lookup(key)
            timer = first._timer
            self.assertEqual(timer.interval, 30)
            clock.monotonic.return_value = 12.
            await self.wait(lambda _: 11 in self.trace)
            with self.assertRaises(ValueError):
                await self.engine.update_animation(key, effect="3D: Spin")
            await self.engine.stop_playback(key)
            self.assertTrue(timer.finished.is_set())
            second = await self.start()
            timer.function()
            with self.assertRaises(LayoutConflictError):
                await self.engine.stop_playback(key)
            self.assertEqual((await self.wait(lambda row: row["state"] == "playing"))["session_id"],
                             second["session_id"])

    async def test_real_timer_completes_without_another_tick(self):
        await self.room()
        await self.start(TimedProgram("Brief", .15, self.program.compile))
        await self.wait(lambda row: row["state"] == "playing")
        await self.wait(lambda row: row["state"] == "stopped")
        self.assertFalse((await self.engine.snapshot())["active_runs"])
