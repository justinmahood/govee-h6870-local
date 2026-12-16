"""Cross-client control invariants, using the real runtime and virtual drivers."""

import asyncio
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from wavefront.engine import EngineRuntime, LayoutConflictError, RuntimeConfig


class TestControlContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = RuntimeConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            devices=[dict(driver="virtual", device_id=k, pixel_count=n)
                     for k, n in (("upper", 250), ("lower", 250), ("spot", 1))],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(config))
        self.upper, self.lower, self.spot = self.engine.devices.values()
        self.tree = await self.engine.assemble_display(name="Tree", member_ids=["upper", "lower"])
        self.outputs = [d._output for d in self.engine.manager.ordered_devices()]

    def record(self, stack):
        calls = []
        for i, driver in enumerate(self.outputs):
            for name in ("set_power", "set_brightness", "set_rgb", "ensure_stream", "write_frame", "stop_stream"):
                original = getattr(driver, name)

                def record(*args, key=(i, name), write=original, **kwargs):
                    calls.append(key)
                    return write(*args, **kwargs)

                stack.enter_context(patch.object(driver, name, side_effect=record))
        return calls

    async def test_idle_stop_is_silent_on_devices_and_displays(self):
        for target in (self.spot, self.tree):
            for on in (False, True):
                for stop in ({"stop_effect": True}, {"on": True, "effect": "Off"}, {"scene": None}):
                    with self.subTest(target=target.id, on=on, stop=stop):
                        await target.command({"rgb": [48, 66, 192], "brightness": 50})
                        if not on:
                            await target.command({"on": False})
                        before = await target.snapshot()
                        with ExitStack() as stack:
                            calls = self.record(stack)
                            await target.command(stop)
                            await target.command(stop)
                        self.assertEqual(calls, [])
                        self.assertEqual(await target.snapshot(), before)

    async def test_stop_plus_explicit_commands(self):
        for target in (self.tree, self.spot):
            await target.command({"on": False})
            result = await target.command({"on": True, "stop_effect": True, "brightness": 22})
            self.assertFalse(result["on"])
            self.assertEqual(result["brightness"], 22)
            result = await target.command({"stop_effect": True, "rgb": [1, 2, 3]})
            self.assertEqual((result["on"], result["rgb"]), (True, [1, 2, 3]))
            with self.assertRaises(ValueError):
                await target.command({"stop_effect": True, "rgb": [1]})

    async def test_stop_after_active_stream_is_idempotent(self):
        for target in (self.spot, self.tree):
            await target.command({"rgb": [10, 20, 30]})
            await target.command({"effect": "3D: Spin"})
            if target is self.tree:
                await self.wait_for(self.tree, lambda s: all(d.frame_source for d in
                                    self.engine.manager.ordered_devices()[:2]))
            with ExitStack() as stack:
                calls = self.record(stack)
                self.assertEqual((await target.command({"stop_effect": True}))["mode"], "color")
                for i in ((0, 1) if target is self.tree else (2,)):
                    self.assertEqual(calls.count((i, "set_rgb")), 1)
            with ExitStack() as stack:
                calls = self.record(stack)
                await target.command({"stop_effect": True})
            self.assertEqual(calls, [])

    async def wait_for(self, target, condition):
        async with asyncio.timeout(3):
            while True:
                state = await target.snapshot()
                if condition(state):
                    return state
                await asyncio.sleep(.01)

    async def test_degraded_run_can_only_be_stopped_by_its_own_display(self):
        alias = await self.engine.assemble_display(name="Alias", member_ids=["upper", "lower"])
        with patch.object(self.outputs[0], "write_frame", side_effect=OSError("offline")):
            await self.tree.command({"effect": "3D: Spin"})
            state = await self.wait_for(self.tree, lambda s: s["control"].get("failed_members"))
            owner = state["control"]
            self.assertEqual(owner["failed_members"], ["upper"])
            self.assertEqual(owner["health"], "degraded")
            self.assertEqual(owner["effect"], "3D: Spin")
            self.assertIn("stop", owner["actions"])
            states = (await self.engine.light_inventory())["display_states"]
            self.assertEqual(states[self.tree.display_id]["control"], owner)
            for other in (alias, self.upper, self.lower):
                view = (await other.snapshot())["control"]
                self.assertEqual(view["owner_target_id"], self.tree.display_id)
                self.assertFalse(view["actions"])
                self.assertIsNone(view["guard"])
                for command in ({"stop_effect": True}, {"speed": 1}):
                    with self.assertRaises(LayoutConflictError):
                        await other.command(command)
            await self.tree.command({"brightness": 41, "if_control": owner["guard"]})
            await self.tree.command({"stop_effect": True, "if_control": owner["guard"]})
            self.assertEqual((await self.tree.snapshot())["control"]["mode"], "idle")

    async def test_stale_edits_and_batch_stop_never_retarget(self):
        for target in (self.tree, self.spot):
            first = await target.command({"effect": "3D: Spin"})
            old = {"if_control": first["control"]["guard"]}
            await target.command({"on": False})
            with ExitStack() as stack:
                calls = self.record(stack)
                with self.assertRaises(LayoutConflictError):
                    await target.command({**old, "stop_effect": True})
                self.assertFalse(calls)
            second = await target.command({"effect": "3D: Spin"})
            key = second["control"]["guard"]
            self.assertNotEqual(key, old["if_control"])
            with self.assertRaises(LayoutConflictError):
                await target.command({**old, "speed": 12})
            stale = {"target_id": target.display_id, **old}
            active = {"target_id": target.display_id, "if_control": key}
            with self.assertRaises(ValueError):
                await self.engine.stop_effects([active, {}])
            self.assertEqual(await self.engine.stop_effects([stale]), [{**stale, "status": "stale"}])
            self.assertEqual((await target.snapshot())["control"]["guard"], key)
            self.assertEqual(await self.engine.stop_effects([active, active]), [{**active, "status": "stopped"}])
            self.assertEqual(await self.engine.stop_effects([active]), [{**active, "status": "stale"}])

    async def test_retired_frame_cannot_rearm_after_a_member_is_replaced(self):
        upper = self.engine.manager.devices["upper"]
        revision = (await self.engine.display_catalog())["revision"]
        await self.spot.command({"effect": "3D: Rings"})
        for portable in (False, True):
            await self.tree.command({"rgb": [15, 20, 70], "brightness": 100})
            run = (await self.tree.command({"effect": "3D: Spin"}))["control"]
            await self.wait_for(self.upper, lambda s: s["mode"] == "stream")
            late = upper.frame_source
            with self.assertRaises(ValueError):
                await self.upper.command({"rgb": [1]})
            self.assertEqual((await self.tree.snapshot())["control"]["guard"], run["guard"])
            with ExitStack() as stack:
                calls = self.record(stack)
                red = {"rgb": [255, 0, 0]}
                if portable:
                    await self.engine.command_display("device:upper", red, revision=revision)
                else:
                    await self.upper.command(red)
                self.assertEqual(calls.count((0, "set_rgb")), 1)
                self.assertEqual(calls.count((1, "set_rgb")), 1)
                calls.clear()
                self.assertFalse(upper.push_display_frame([(0, 255, 0)] * 250, source=late,
                                                        mode="stream", label="late"))
                self.assertFalse([call for call in calls if call[0] != 2])
            self.assertEqual(await self.upper.virtual_frame(), ((255, 0, 0),) * 250)
            self.assertEqual(await self.lower.virtual_frame(), ((15, 20, 70),) * 250)
            self.assertEqual((await self.tree.snapshot())["control"]["mode"], "idle")
            self.assertEqual((await self.spot.snapshot())["mode"], "stream")

    async def test_portable_dim_uses_no_preset_catalog_and_does_not_replace_playback(self):
        revision = (await self.engine.display_catalog())["revision"]
        await self.tree.command({"speed": 7, "palette": "Winter Ice"})
        session = await self.engine.start_display(self.tree.display_id, revision=revision, effect="3D: Rings",
                                                  style={"speed": 81, "palette": "Christmas Classic"})
        await self.wait_for(self.tree, lambda s: s["mode"] == "stream")
        with (
            patch.object(self.engine.manager.preset_store, "list_presets", side_effect=AssertionError),
            patch("wavefront.engine.spaces._place", side_effect=AssertionError),
        ):
            await self.engine.command_display(self.tree.display_id, {"brightness": 42}, revision=revision)
        live = (await self.engine.control_snapshot()).devices[0]
        self.assertEqual((live.speed, live.palette, live.brightness), (81, "Christmas Classic", 42))
        self.assertEqual((await self.tree.snapshot())["control"]["guard"], session["session_id"])

    async def test_fresh_effect_keeps_portable_dim_after_coordinated_stop(self):
        revision = (await self.engine.display_catalog())["revision"]
        await self.tree.command({"brightness": 99, "rgb": [12, 34, 56]})
        session = await self.engine.start_display(self.tree.display_id, revision=revision, effect="3D: Rings")
        await self.wait_for(self.tree, lambda s: s["mode"] == "stream")
        await self.engine.command_display(self.tree.display_id, {"brightness": 89}, revision=revision)
        stopped = await self.tree.command({"stop_effect": True, "if_control": session["session_id"]})
        self.assertEqual(stopped["light_state"]["brightness"], 89)
        await self.tree.command({"on": True, "effect": "3D: Spin"})
        members = self.engine.manager.ordered_devices()[:2]
        self.assertEqual([d.brightness for d in members], [89, 89])
        await self.tree.command({"stop_effect": True})
        await self.tree.command({"effect": "3D: Spin", "brightness": 44})
        self.assertEqual([d.brightness for d in members], [44, 44])

    async def test_frame_already_dispatched_when_the_display_yields_is_rejected(self):
        upper = self.engine.manager.devices["upper"]
        entered, release, returned = threading.Event(), threading.Event(), threading.Event()
        accepted = []
        original = upper.push_display_frame

        def hold(*args, **kwargs):
            entered.set()
            if not release.wait(6):
                raise TimeoutError("test did not release frame")
            accepted.append(original(*args, **kwargs))
            returned.set()
            return accepted[-1]

        with patch.object(upper, "push_display_frame", side_effect=hold):
            try:
                await self.tree.command({"effect": "3D: Spin"})
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                # The old worker outlives its bounded join. The device itself
                # is free, so manual control can complete before we unblock it.
                await asyncio.wait_for(self.upper.command({"rgb": [255, 0, 0]}), 4)
                with ExitStack() as stack:
                    calls = self.record(stack)
                    release.set()
                    self.assertTrue(await asyncio.to_thread(returned.wait, 2))
                    self.assertEqual(accepted, [False])
                    self.assertFalse([call for call in calls if call[0] == 0])
            finally:
                release.set()
        self.assertEqual(await self.upper.virtual_frame(), ((255, 0, 0),) * 250)

    async def test_failed_off_never_compensates_by_powering_back_on(self):
        await self.tree.command({"rgb": [10, 20, 30]})
        await self.tree.command({"effect": "3D: Spin"})
        await self.wait_for(self.upper, lambda s: s["mode"] == "stream")
        with patch.object(self.outputs[0], "set_power", side_effect=OSError("offline")) as power, \
                patch.object(self.outputs[0], "set_rgb") as color:
            with self.assertRaises(OSError):
                await self.upper.command({"on": False})
            power.assert_called_once_with(False)
            color.assert_not_called()
        self.assertEqual((await self.tree.snapshot())["control"]["mode"], "idle")
        self.assertIsNone(self.engine.manager.devices["upper"]._owner)

    async def test_batch_reports_one_failed_restore_without_blocking_an_independent_stop(self):
        targets = []
        for target in (self.spot, self.tree):
            await target.command({"rgb": [10, 20, 30]})
            state = await target.command({"effect": "3D: Spin"})
            targets.append({"target_id": target.display_id, "if_control": state["control"]["guard"]})
        await self.wait_for(self.upper, lambda s: s["mode"] == "stream")
        with patch.object(self.outputs[0], "set_rgb", side_effect=OSError("offline")) as write:
            spot, tree = await self.engine.stop_effects(targets)
            write.assert_called_once()
        self.assertEqual(spot["status"], "stopped")
        self.assertEqual(tree["status"], "failed")
        self.assertEqual(tree["members"], {"succeeded": ["lower"], "failed": ["upper"], "skipped": []})
        self.assertIsNone(self.engine.manager.devices["upper"]._owner)
        for target in (self.spot, self.tree):
            self.assertEqual((await target.snapshot())["control"]["mode"], "idle")

    async def test_reconnect_can_stop_a_pinned_session_after_the_layout_is_deleted(self):
        key = self.tree.display_id
        revision = (await self.engine.display_catalog())["revision"]
        session = await self.engine.start_display(key, revision=revision, effect="3D: Spin")
        await self.wait_for(self.tree, lambda s: s["mode"] == "stream")
        await self.tree.remove()
        async with self.engine.events() as events:
            snapshot = await anext(events)
        self.assertNotIn(key, [row["id"] for row in snapshot["live_displays"]])
        run, = snapshot["active_runs"]
        self.assertEqual(run["guard"], session["session_id"])
        self.assertEqual(run["owner_target_id"], key)
        self.assertEqual((await self.engine.light_inventory())["active_runs"], [run])
        result, = await self.engine.stop_effects([{"target_id": key, "if_control": run["guard"]}])
        self.assertEqual(result["status"], "stopped")
        self.assertFalse((await self.engine.snapshot())["active_runs"])

    async def test_batch_signals_every_worker_before_first_restore_and_drains_cancellation(self):
        targets = []
        for target in (self.upper, self.lower):
            run = (await target.command({"effect": "3D: Spin"}))["control"]
            targets.append({"target_id": target.display_id, "if_control": run["guard"]})
        entered, release = threading.Event(), threading.Event()
        devices = self.engine.manager.ordered_devices()[:2]
        writes = []

        def hold(*args, **kwargs):
            writes.append([d._stream_pacer.stopped for d in devices])
            entered.set()
            if not release.wait(4):
                raise TimeoutError()

        with patch.object(self.outputs[0], "set_rgb", side_effect=hold):
            stop = asyncio.create_task(self.engine.stop_effects(targets))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                self.assertEqual(writes, [[True, True]])
                stop.cancel()
                await asyncio.sleep(0)
                self.assertFalse(stop.done())
                again = await self.engine.stop_effects(targets)
                self.assertEqual([row["status"] for row in again], ["stale", "stale"])
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await stop
        self.assertFalse((await self.engine.snapshot())["active_runs"])
