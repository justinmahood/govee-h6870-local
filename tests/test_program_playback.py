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
from wavefront.engine import DriverRegistry, EngineConfig, EngineRuntime, LayoutConflictError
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
