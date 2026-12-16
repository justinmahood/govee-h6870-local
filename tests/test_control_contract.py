"""Cross-client control invariants, using the real runtime and virtual drivers."""

import asyncio
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from wavefront.engine import DisplayCommandError, EngineRuntime, LayoutConflictError, RuntimeConfig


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

    async def test_late_writes_fence_only_pending_members_and_reconcile_once(self):
        revision = (await self.engine.display_catalog())["revision"]
        events = self.engine.manager.subscribe()
        self.addCleanup(self.engine.manager.unsubscribe, events)
        for count, portable in ((1, False), (2, False), (1, True)):
            with self.subTest(slow=count, portable=portable), ExitStack() as stack:
                release = threading.Event()
                writes = []
                for index, driver in enumerate(self.outputs[:2]):
                    def write(*args, i=index, original=driver.set_rgb, **kwargs):
                        writes.append(i)
                        if i < count:
                            self.assertTrue(release.wait(4))
                        return original(*args, **kwargs)

                    stack.enter_context(patch.object(driver, "set_rgb", side_effect=write))
                stack.enter_context(patch("wavefront.engine.member_commands.COMMAND_TIMEOUT", .15))
                color = {"rgb": [22, 55, 66]}
                try:
                    command = (self.engine.command_display(self.upper.display_id, color, revision=revision)
                               if portable else self.tree.command(color))
                    with self.assertRaises(DisplayCommandError) as error:
                        await asyncio.wait_for(command, 1)
                    expected = ["upper"] if count == 1 else ["upper", "lower"]
                    self.assertEqual(error.exception.members["pending"], expected)
                    self.assertFalse(error.exception.members["failed"])
                    self.assertTrue(error.exception.operation_id)
                    self.assertTrue((await self.upper.snapshot())["state_pending"])
                    with self.assertRaises(LayoutConflictError):
                        await asyncio.wait_for(self.upper.command({"on": False}), .5)
                    with self.assertRaises(LayoutConflictError):
                        await asyncio.wait_for(self.tree.command({"on": False}), .5)
                    await asyncio.wait_for(self.spot.command({"brightness": 31}), .5)
                finally:
                    release.set()
                async with asyncio.timeout(2):
                    while (event := await events.get())["type"] != "command_completed":
                        pass
                self.assertEqual(event["operation_id"], error.exception.operation_id)
                self.assertEqual(event["members"], {"succeeded": ["upper"] if portable else ["upper", "lower"],
                                                   "failed": [], "skipped": []})
                self.assertEqual(sorted(writes), [0] if portable else [0, 1])
                self.assertFalse((await self.upper.command({"on": False}))["on"])

    async def test_stop_during_handshake_tracks_late_release_and_suppresses_its_frame(self):
        await self.tree.command({"rgb": [7, 8, 9]})
        upper = self.outputs[0]
        entered, release = threading.Event(), threading.Event()
        ensure = upper.ensure_stream
        events = self.engine.manager.subscribe()
        self.addCleanup(self.engine.manager.unsubscribe, events)

        def hold(*args, **kwargs):
            entered.set()
            if not release.wait(4):
                raise TimeoutError()
            ensure(*args, **kwargs)

        with (patch.object(upper, "ensure_stream", side_effect=hold),
              patch.object(upper, "write_frame", wraps=upper.write_frame) as frames,
              patch.object(upper, "set_rgb", wraps=upper.set_rgb) as restores,
              patch("wavefront.engine.member_commands.COMMAND_TIMEOUT", .3)):
            try:
                await self.tree.command({"effect": "3D: Spin"})
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await self.wait_for(self.lower, lambda row: row["mode"] == "stream")
                with self.assertRaises(DisplayCommandError) as error:
                    await asyncio.wait_for(self.tree.command({"stop_effect": True}), 1)
                self.assertEqual(error.exception.members["pending"], ["upper"])
                self.assertEqual(error.exception.members["succeeded"], ["lower"])
                with self.assertRaises(LayoutConflictError):
                    await self.upper.command({"on": False})
            finally:
                release.set()
            async with asyncio.timeout(2):
                while (event := await events.get())["type"] != "command_completed":
                    pass
            self.assertEqual(event["operation_id"], error.exception.operation_id)
            self.assertEqual(event["members"]["succeeded"], ["upper", "lower"])
            frames.assert_not_called()
            restores.assert_called_once()
            self.assertEqual((await self.upper.virtual_frame())[0], (7, 8, 9))

    async def test_storage_retry_never_replays_light_commands_or_accepts_an_old_token(self):
        with patch.object(self.engine.manager, "_save_displays", side_effect=OSError("full")):
            first = await self.tree.command({"rgb": [1, 3, 5]})
            latest = await self.tree.command({"rgb": [8, 6, 4]})
        self.assertTrue(first["unsaved_preferences"])
        with ExitStack() as stack:
            calls = self.record(stack)
            with self.assertRaises(LayoutConflictError):
                await self.tree.command({"retry_save": first["unsaved_preferences"]})
            result = await self.tree.command({"retry_save": latest["unsaved_preferences"]})
            self.assertIsNone(result["unsaved_preferences"])
            self.assertEqual(result["rgb"], [8, 6, 4])
            self.assertEqual(calls, [])

    async def test_single_device_stops_back_to_manual_off_after_replacing_effect(self):
        await self.spot.command({"on": False})
        await self.spot.command({"on": True, "effect": "3D: Spin"})
        await self.spot.command({"effect": "3D: Rings"})
        await self.spot.command({"stop_effect": True})
        self.assertFalse((await self.spot.snapshot())["on"])
        device = self.engine.manager.devices["spot"]
        self.assertTrue(device._manual_off)
        self.assertEqual(device.virtual_frame(), ((0, 0, 0),))
        self.assertIsNone(device._baseline)

    async def test_first_delivery_refusal_releases_healthy_peer_without_retrying_refused_output(self):
        from wavefront.engine import StreamUnavailableError

        await self.tree.command({"rgb": [9, 8, 7]})
        upper, lower = self.outputs[:2]
        started = threading.Event()
        write = lower.write_frame

        def healthy(frame):
            write(frame)
            started.set()

        def refuse(*args, **kwargs):
            self.assertTrue(started.wait(2))
            raise StreamUnavailableError("bridge busy")

        with (patch.object(lower, "write_frame", side_effect=healthy),
              patch.object(upper, "ensure_stream", side_effect=refuse) as attempted,
              patch.object(upper, "set_rgb", wraps=upper.set_rgb) as unacquired,
              patch.object(lower, "set_rgb", wraps=lower.set_rgb) as restored):
            await self.tree.command({"effect": "3D: Spin"})
            state = await self.wait_for(self.tree, lambda s: s["control"]["mode"] == "idle")
            self.assertIn("upper", state["last_stream_error"])
            self.assertEqual(state["failed_stream_members"], ["upper"])
            attempted.assert_called_once()
            unacquired.assert_not_called()
            restored.assert_called_once()
        self.assertTrue(all(not d._owner for d in self.engine.manager.ordered_devices()))

    async def test_degraded_run_can_only_be_stopped_by_its_own_display(self):
        alias = await self.engine.assemble_display(name="Alias", member_ids=["upper", "lower"])
        await self.tree.command({"effect": "3D: Spin"})
        await self.wait_for(self.upper, lambda s: s["mode"] == "stream")
        with patch.object(self.outputs[0], "write_frame", side_effect=OSError("offline")):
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
            second = await target.command({"on": True, "effect": "3D: Spin"})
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

    async def test_routes_survive_live_edits_but_invalidate_only_after_topology_commit(self):
        catalog = await self.engine.display_catalog()
        revision = catalog["revision"]
        catalog["devices"][0]["points"].clear()
        catalog["items"].clear()
        await self.engine.command_display(self.tree.display_id, {"brightness": 35}, revision=revision)
        with (patch("wavefront.engine.displays._sources", side_effect=AssertionError("rebuilt geometry")),
              patch("wavefront.engine.displays.resolve_outputs", side_effect=AssertionError("rebuilt slots"))):
            await self.spot.command({"speed": 27})
            self.assertTrue((await self.engine.display_catalog())["items"])
            self.assertEqual(len((await self.engine.display_catalog())["devices"][0]["points"]), 250)
            await self.engine.command_display(self.tree.display_id, {"brightness": 41}, revision=revision)
            with patch.object(self.engine.manager, "_save_inventory", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    await self.upper.update_config({"reverse": True})
            await self.engine.command_display(self.tree.display_id, {"brightness": 45}, revision=revision)
        await self.upper.update_config({"reverse": True})
        with self.assertRaises(LayoutConflictError):
            await self.engine.command_display(self.tree.display_id, {"brightness": 10}, revision=revision)
        self.assertEqual((await self.upper.snapshot())["brightness"], 45)
        new = await self.engine.display_catalog()
        self.assertNotEqual(new["revision"], revision)
        await self.engine.command_display(self.tree.display_id, {"brightness": 15}, revision=new["revision"])

    async def test_direct_style_is_transient_and_counters_follow_the_current_run(self):
        for target in (self.tree, self.spot):
            await target.command({"speed": 7, "palette": "Winter Ice"})
            with patch.object(self.engine.manager, "_save_displays", side_effect=AssertionError("saved live edit")):
                start = await target.command({"effect": "3D: Spin", "speed": 81})
                guard = start["control"]["guard"]
                live = await target.command({"if_control": guard, "palette": "Christmas Classic"})
                self.assertEqual((live["speed"], live["palette"]), (81, "Christmas Classic"))
                state = await self.wait_for(target, lambda row: row["direct_delivery"] and
                                            all(m["frames"] >= 3 for m in row["direct_delivery"].values()))
                for metric in state["direct_delivery"].values():
                    self.assertGreater(metric["max_gap_ms"], 0)
                    self.assertGreaterEqual(metric["first_frame_ms"], 0)
                    self.assertEqual(metric["delivery_errors"], 0)
                stopped = await target.command({"stop_effect": True, "if_control": guard})
                self.assertEqual(stopped["direct_delivery"], {})
                self.assertEqual((stopped["speed"], stopped["palette"]), (7, "Winter Ice"))

    async def test_refused_standalone_does_not_write_or_restore_unacquired_hardware(self):
        from wavefront.engine import StreamUnavailableError

        await self.spot.command({"on": False})
        driver = self.outputs[2]
        with (patch.object(driver, "ensure_stream", side_effect=StreamUnavailableError("busy")) as acquire,
              patch.object(driver, "set_power", wraps=driver.set_power) as power,
              patch.object(driver, "set_rgb", wraps=driver.set_rgb) as solid,
              patch.object(driver, "write_frame", wraps=driver.write_frame) as write):
            await self.spot.command({"on": True, "effect": "3D: Spin"})
            state = await self.wait_for(self.spot, lambda row: row["control"]["mode"] == "idle")
            self.assertFalse(state["on"])
            self.assertTrue(self.engine.manager.devices["spot"]._manual_off)
            acquire.assert_called_once()
            for call in [power, solid, write]:
                call.assert_not_called()

    async def test_overlapping_direct_start_rejected_while_disjoint_output_can_start(self):
        tree = self.engine.manager.displays[self.tree.display_id]
        entered, release = threading.Event(), threading.Event()
        start = tree._start_stream

        def hold(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise TimeoutError()
            start(*args, **kwargs)

        with patch.object(tree, "_start_stream", side_effect=hold):
            run = asyncio.create_task(self.tree.command({"effect": "3D: Spin"}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                with self.assertRaises(LayoutConflictError):
                    await asyncio.wait_for(self.upper.command({"effect": "3D: Rings"}), 1)
                await asyncio.wait_for(self.spot.command({"effect": "3D: Rings"}), 1)
            finally:
                release.set()
            await run
        self.assertEqual(len((await self.engine.snapshot())["active_runs"]), 2)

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

    async def test_display_stop_restores_members_and_explicit_recall_applies_saved_solid(self):
        with self.assertRaises(ValueError):
            await self.tree.command({"recall_saved_solid": True})
        await self.tree.command({"rgb": [100, 50, 20], "brightness": 80})
        await self.upper.command({"rgb": [0, 100, 0], "brightness": 35})
        await self.lower.command({"rgb": [0, 0, 100], "brightness": 70})
        await self.lower.command({"on": False})
        started = await self.tree.command({"on": True, "effect": "3D: Spin"})
        guard = started["control"]["guard"]
        await self.wait_for(self.tree, lambda _: all(d.frame_source for d in
                            self.engine.manager.ordered_devices()[:2]))
        self.assertEqual((await self.upper.snapshot())["brightness"], 35)
        self.assertEqual((await self.lower.snapshot())["brightness"], 70)
        await self.tree.command({"stop_effect": True, "if_control": guard})
        self.assertEqual((await self.upper.virtual_frame())[0], (0, 35, 0))
        self.assertFalse((await self.lower.snapshot())["on"])
        self.assertTrue(self.engine.manager.devices["lower"]._manual_off)
        with self.assertRaises(LayoutConflictError):
            await self.tree.command({"recall_saved_solid": True, "if_control": guard})
        for cmd in ({"recall_saved_solid": True, "brightness": 25}, {"recall_saved_solid": 1}):
            with self.assertRaises(ValueError):
                await self.tree.command(cmd)
        with self.assertRaises(ValueError):
            await self.upper.command({"recall_saved_solid": True})
        await self.tree.command({"recall_saved_solid": True})
        for light in self.upper, self.lower:
            self.assertEqual((await light.virtual_frame())[0], (80, 40, 16))

    async def test_stalled_output_does_not_block_peer_catalog_commands_or_snapshots(self):
        revision = (await self.engine.display_catalog())["revision"]
        for live in (True, False):
            with self.subTest(live=live):
                await self.tree.command({"rgb": [12, 34, 56]})
                blocked, release, progressed = threading.Event(), threading.Event(), threading.Event()
                frames = []
                write = self.outputs[0].write_frame

                def stall(colors):
                    blocked.set()
                    if not release.wait(6):
                        raise AssertionError("unreleased output")
                    write(colors)

                def count(colors):
                    if blocked.is_set() and not release.is_set():
                        frames.append(tuple(colors))
                        if len(frames) >= 4:
                            progressed.set()

                with patch.object(self.outputs[0], "write_frame", side_effect=stall), \
                        patch.object(self.outputs[1], "write_frame", side_effect=count):
                    try:
                        if live:
                            await self.tree.command({"effect": "3D: Spin"})
                        else:
                            await self.engine.start_display(self.tree.display_id, revision=revision, effect="3D: Spin")
                        self.assertTrue(await asyncio.to_thread(blocked.wait, 1))
                        self.assertTrue(await asyncio.to_thread(progressed.wait, 1))
                        self.assertGreater(len(set(frames)), 1)
                        async with asyncio.timeout(2):
                            await self.tree.command({"speed": 73})
                            await self.engine.command_display(self.spot.display_id, {"brightness": 36}, revision=revision)
                            self.assertEqual((await self.spot.snapshot())["brightness"], 36)
                            snapshot = await self.engine.snapshot()
                            row = next(r for r in snapshot["live_displays"] if r["id"] == self.upper.display_id)
                            self.assertTrue(row["state_pending"])
                            self.assertTrue((await self.engine.control_snapshot()).devices[0].state_pending)
                            self.assertEqual((await self.engine.light_inventory())["display_states"]
                                             [self.tree.display_id]["speed"], 73)
                    finally:
                        release.set()
                await self.tree.command({"stop_effect": True})
                self.assertFalse((await self.upper.snapshot()).get("state_pending"))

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
            await target.command({"rgb": [1, 2, 3]})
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
