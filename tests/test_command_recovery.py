"""Replay the H6870 command misses using the real driver with a simulated LAN client."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import call, patch

from govee_h6870.engine import DeviceManager, EngineConfig, EngineRuntime
from govee_h6870.engine.maintenance import maintain_devices


WHITE = dict(onOff=1, brightness=16, colorTemInKelvin=3200, color=dict(r=0, g=0, b=0))
RGB = dict(onOff=1, brightness=20, colorTemInKelvin=0, color=dict(r=55, g=90, b=105))
COMMAND = {"brightness": 20, "rgb": [55, 90, 105]}
OLD_COLOR = dict(WHITE, brightness=20)


class TestCommandRecovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("govee_h6870._h6870_output.time.sleep"))
        self.enterContext(patch("govee_h6870.engine.maintenance._READBACK_RETRY_DELAYS", (0, 0)))
        self.manager = DeviceManager({}, Path(tmp))
        self.addCleanup(self.manager.close_all)
        self.dev, self.client = self.add("192.0.2.1", WHITE)

    def add(self, ip, status):
        with patch("govee_h6870.engine.builtin_drivers.GoveeLanClient") as make:
            client = make.return_value
            client.get_status.return_value = status
            dev = self.manager._add_device(ip)
            client.reset_mock()
            return dev, client

    async def wait_reads(self, count):
        async with asyncio.timeout(2):
            while self.client.get_status.call_count < count:
                await asyncio.sleep(0.005)

    async def test_delayed_enqueue_cannot_start_a_newer_commands_readback(self):
        marker, peer = self.add("192.0.2.2", WHITE)
        visited = threading.Event()
        peer.get_status.side_effect = lambda **kw: visited.set() or WHITE
        self.client.get_status.side_effect = [None, None, OLD_COLOR]
        callbacks = []
        async with maintain_devices(self.manager, readback_delay=0):
            with patch("govee_h6870.engine.maintenance.post_to_loop",
                       side_effect=lambda loop, callback: callbacks.append(callback)):
                await asyncio.to_thread(self.dev.apply_command, {"brightness": 17})
                await asyncio.to_thread(self.dev.apply_command, COMMAND)
            stale, current = callbacks
            stale()
            # This strand is queued behind the stale callback. Wait for it
            # before allowing the new command's own callback to run.
            marker.apply_command({"brightness": 16})
            self.assertTrue(await asyncio.to_thread(visited.wait, 2))
            self.client.get_status.assert_not_called()
            current()
            await self.wait_reads(3)
        self.assertEqual(self.client.get_status.call_count, 3)
        self.client.set_color.assert_called_once()

    async def test_failed_resend_consumes_budget_and_maintenance_continues(self):
        self.client.get_status.return_value = OLD_COLOR
        self.client.set_color.side_effect = [None, OSError("write failed")]
        with self.assertLogs("govee_h6870.engine.maintenance", "ERROR"):
            async with maintain_devices(self.manager, readback_delay=0):
                self.dev.apply_command(COMMAND)
                generation = self.dev._readback_generation
                async with asyncio.timeout(2):
                    while self.client.set_color.call_count < 2:
                        await asyncio.sleep(0.005)
                self.dev._recover_command(generation, lambda: True)
                self.assertEqual(self.dev._readback_generation, generation)
                self.client.get_status.return_value = dict(OLD_COLOR, brightness=30)
                self.dev.apply_command({"brightness": 30})
                await self.wait_reads(4)
        self.assertEqual(self.client.get_status.call_count, 4)
        self.assertEqual(self.client.set_color.call_count, 2)
        self.assertEqual(self.dev.reported_state["brightness"], 30)

    async def test_runtime_stop_blocks_recovery_while_draining_before_maintenance_exits(self):
        engine = EngineRuntime(EngineConfig(data_dir=self.manager.data_dir, auto_discover=False))
        await engine.start()
        self.addAsyncCleanup(engine.stop)
        with patch("govee_h6870.engine.builtin_drivers.GoveeLanClient") as make:
            client = make.return_value
            client.get_status.return_value = WHITE
            dev = engine.manager._add_device("192.0.2.3")
        client.reset_mock()
        client.get_status.return_value = OLD_COLOR
        attempted = threading.Event()
        recover = dev._recover_command

        def check(*args):
            recover(*args)
            attempted.set()

        async def drain():
            self.assertFalse(engine.running)
            self.assertTrue(await asyncio.to_thread(attempted.wait, 2))

        engine._resources.push_async_callback(drain)
        with patch.object(dev, "_recover_command", side_effect=check):
            dev.apply_command(COMMAND)
            await engine.stop()
        self.assertEqual(client.get_status.call_count, 3)
        client.set_color.assert_called_once()

    def test_idle_observation_cannot_supply_the_second_miss(self):
        self.dev.apply_command(COMMAND)
        self.client.get_status.side_effect = [None, OLD_COLOR, None, OLD_COLOR]
        for command in (True, False, True):
            self.dev.poll_status_once(after_command=command)
        self.dev.poll_status_once(after_command=True, final_attempt=True)
        self.dev._recover_command(self.dev._readback_generation, lambda: True)
        self.client.set_color.assert_called_once()

    def test_faulty_policy_cannot_hide_a_completed_write_or_rearm_recovery(self):
        for error in ("planning", "invalid plan", "observation"):
            with self.subTest(error=error):
                self.client.get_status.return_value = WHITE
                self.dev.poll_status_once()
                self.client.reset_mock()
                policy = self.dev._recovery

                def broken(edit, previous):
                    if error == "planning":
                        raise OSError("policy failed")
                    plan = policy(edit, previous)
                    if error == "invalid plan":
                        plan.deadline = float("nan")
                    else:
                        def fail(reply, **kwargs):
                            reply["on"] = False
                            raise ValueError("bad observation")
                        plan.observe = fail
                    return plan

                with (patch.object(self.dev, "_recovery", broken),
                      self.assertLogs("govee_h6870.engine.recovery", "ERROR")):
                    generation = self.failed_edit()
                self.dev._recover_command(generation, lambda: True)
                self.assertEqual(self.dev.brightness, 20)
                self.assertTrue(self.dev.reported_state["on"])
                self.client.set_color.assert_called_once()

    def test_ineligible_edits_never_repeat_color(self):
        for index, changes in enumerate((
            {"on": False, "mode": "off"}, {"mode": "scene"}, {"mode": "stream"},
            {"sku": "H6000"}, {"_driver_name": "custom"}, {"_driver_name": "virtual"},
            {"missing": "rgb"}, {"missing": "kelvin"},
        ), start=2):
            with self.subTest(changes=changes):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                for key, value in changes.items():
                    if key == "missing":
                        self.dev.reported_state.pop(value)
                    else:
                        setattr(self.dev, key, value)
                generation = self.failed_edit()
                self.dev._recover_command(generation, lambda: True)
                self.client.set_color.assert_called_once()

    def test_unchanged_white_with_missed_brightness_never_repeats_color(self):
        self.dev.apply_command({"kelvin": 3200, "brightness": 20})
        for index in range(3):
            self.assertFalse(self.dev.poll_status_once(after_command=True, final_attempt=index == 2))
        self.dev._recover_command(self.dev._readback_generation, lambda: True)
        self.client.set_color.assert_called_once()
        self.client.set_brightness.assert_called_once_with(20)

    async def test_group_only_resends_color_on_the_member_still_reporting_white(self):
        other, peer = self.add("192.0.2.2", WHITE)
        group = self.manager.create_group(name="Pair", member_ids=[self.dev.id, other.id])
        peer.get_status.return_value = RGB
        self.client.get_status.side_effect = [WHITE, OLD_COLOR, OLD_COLOR, RGB]
        async with maintain_devices(self.manager, readback_delay=0):
            await asyncio.to_thread(self.manager.groups[group["id"]].apply_command, COMMAND)
            await self.wait_reads(4)
        self.assertEqual(self.dev.reported_state, other.reported_state)
        self.assertEqual(self.dev.reported_state["rgb"], COMMAND["rgb"])
        self.assertEqual(self.client.set_color.call_args_list, [call(55, 90, 105, kelvin=0)] * 2)
        peer.set_color.assert_called_once_with(55, 90, 105, kelvin=0)
        for client in (self.client, peer):
            client.set_power.assert_called_once_with(True)
            client.set_brightness.assert_called_once_with(20)

    async def test_group_returns_to_rgb_before_white_confirmation_arrives(self):
        dev, client = self.add("192.0.2.2", RGB)
        group = self.manager.create_group(name="Single", member_ids=[dev.id])
        apply = self.manager.groups[group["id"]].apply_command
        white = dict(WHITE, brightness=15, colorTemInKelvin=3500)
        missed = dict(white, brightness=20)
        entered, release = threading.Event(), threading.Event()
        # First the controller changes only brightness. Its white confirmation
        # arrives after the next command, whose color packet is lost.
        replies = iter([dict(RGB, brightness=15), white, white, missed, missed, RGB])

        def reply(**kwargs):
            status = next(replies)
            if client.get_status.call_count == 2:
                entered.set()
                release.wait(3)
            return status

        client.get_status.side_effect = reply
        async with maintain_devices(self.manager, readback_delay=0):
            await asyncio.to_thread(apply, {"brightness": 15, "kelvin": 3500})
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await asyncio.to_thread(apply, COMMAND)
                self.assertEqual(dev.reported_state["kelvin"], 0)
            finally:
                release.set()
            async with asyncio.timeout(2):
                while client.get_status.call_count < 6:
                    await asyncio.sleep(0.005)
        self.assertEqual(client.set_color.call_args_list, [
            call(0, 0, 0, kelvin=3500), call(55, 90, 105, kelvin=0), call(55, 90, 105, kelvin=0),
        ])
        self.assertEqual(client.set_power.call_count, 2)
        self.assertEqual(client.set_brightness.call_args_list, [call(15), call(20)])
        self.assertEqual(dev.reported_state["rgb"], COMMAND["rgb"])
        self.assertEqual(dev.reported_state["kelvin"], 0)

    def overlap(self, late, fresh, *, before_read=None, intervening=None, after_command=True, target=None):
        """Start in white and issue a second command inside the RGB read."""
        self.dev.apply_command(COMMAND)
        if before_read:
            before_read()
        previous = self.dev.reported_state
        seen = self.dev.last_seen

        def reply(**kwargs):
            if intervening:
                intervening()
            self.dev.apply_command(target or {"kelvin": 3200, "brightness": 16})
            return late

        with patch.object(self.client, "get_status", side_effect=reply):
            self.assertIsNone(self.dev.poll_status_once(after_command=after_command))
        self.assertIs(self.dev.reported_state, previous)
        self.assertEqual(self.dev.last_seen, seen)
        self.client.reset_mock()
        generation = self.dev._readback_generation
        for index, status in enumerate(fresh):
            self.client.get_status.return_value = status
            if self.dev.poll_status_once(after_command=True, final_attempt=index == 2) is not False:
                return
        self.dev._recover_command(generation, lambda: True)

    def test_overlapping_edit_back_to_last_reported_white_retries_only_white(self):
        stale_rgb = dict(RGB, brightness=16)
        self.overlap(RGB, [RGB, stale_rgb, stale_rgb])
        self.client.set_color.assert_called_once_with(0, 0, 0, kelvin=3200)
        self.client.set_brightness.assert_not_called()
        self.client.set_power.assert_not_called()

    def test_confirmation_survives_partial_transition_or_preference_change(self):
        def partial():
            self.client.get_status.return_value = dict(RGB, colorTemInKelvin=3200)
            self.assertFalse(self.dev.poll_status_once(after_command=True))

        for index, prepare in enumerate((partial, lambda: self.dev.apply_command({"speed": 80})), start=2):
            with self.subTest(case=index):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                self.overlap(RGB, [dict(RGB, brightness=16)] * 3, before_read=prepare)
                self.client.set_color.assert_called_once_with(0, 0, 0, kelvin=3200)

    def test_verification_confirms_the_prior_color_without_restoring_its_retry(self):
        def recover():
            self.client.get_status.return_value = OLD_COLOR
            for index in range(3):
                self.assertFalse(self.dev.poll_status_once(after_command=True, final_attempt=index == 2))
            self.dev._recover_command(self.dev._readback_generation, lambda: True)
            self.assertEqual(self.client.set_color.call_count, 2)
            self.assertIsNone(self.dev._command_check)

        self.overlap(RGB, [dict(RGB, brightness=16)] * 3, before_read=recover)
        self.client.set_color.assert_called_once_with(0, 0, 0, kelvin=3200)

    def test_first_solid_after_scene_or_stream_can_confirm_the_next_edits_baseline(self):
        for index, mode in enumerate(("scene", "stream"), start=2):
            with self.subTest(mode=mode):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                self.dev.mode = mode
                self.overlap(RGB, [dict(RGB, brightness=16)] * 3)
                self.client.set_color.assert_called_once_with(0, 0, 0, kelvin=3200)

    def test_third_color_recovers_against_the_last_confirmed_color(self):
        for index, actual in enumerate((RGB, OLD_COLOR), start=2):
            with self.subTest(actual=actual):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                self.overlap(actual, [actual] * 3, target={"rgb": [1, 2, 3], "brightness": 20})
                self.client.set_color.assert_called_once_with(1, 2, 3, kelvin=0)

    def test_older_color_cannot_cross_intervening_writes_or_takeover(self):
        frame = [(1, 2, 3)] * 250

        def cycle_power():
            self.dev.apply_command({"on": False})
            self.dev.apply_command({"on": True})

        for index, action in enumerate((
            lambda: self.dev.apply_command({"rgb": [1, 2, 3]}),
            cycle_power,
            lambda: self.dev.apply_command({"scene": "Classic Christmas"}),
            lambda: self.dev.apply_command({"effect": "3D: Rings"}),
            lambda: self.dev.push_external_ddp_frame(frame),
            lambda: self.dev.push_music_frame(frame),
            lambda: self.dev.mapper_show_pattern("all", arm=True),
        ), start=2):
            with self.subTest(case=index):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                with patch.object(self.dev, "_start_stream"):
                    self.overlap(RGB, [dict(RGB, brightness=16)] * 3, intervening=action)
                self.client.set_color.assert_not_called()

    def test_no_op_solid_edit_does_not_resend(self):
        self.dev.apply_command({"kelvin": 3200})
        self.assertTrue(self.dev.poll_status_once(after_command=True))
        self.dev._recover_command(self.dev._readback_generation, lambda: True)
        self.client.set_color.assert_called_once_with(0, 0, 0, kelvin=3200)

    def test_late_confirmation_never_counts_as_a_fresh_miss(self):
        stale_rgb = dict(RGB, brightness=16)
        self.overlap(RGB, [RGB, None, stale_rgb])
        self.client.set_color.assert_not_called()

    def test_unrelated_or_incomplete_late_replies_cannot_establish_a_baseline(self):
        for index, (late, options) in enumerate((
            (None, {}),
            (dict(RGB, onOff=0), {}),
            (dict(RGB, brightness=18), {}),
            # A reply can mix the first color with the second brightness.
            (dict(RGB, brightness=16), {}),
            (dict(RGB, colorTemInKelvin=2700), {}),
            (dict(RGB, color=dict(r=1, g=2, b=3)), {}),
            (dict(onOff=1, brightness=20, color=RGB["color"]), {}),
            (RGB, {"intervening": lambda: self.dev.apply_command({"brightness": 15})}),
            (RGB, {"intervening": lambda: setattr(self.dev, "hardware_id", "replacement")}),
            (RGB, {"after_command": False}),
        ), start=2):
            with self.subTest(late=late, options=options):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                # Keep reporting even an unrelated third color to ensure a
                # late reply can't authorize a correction against it.
                fresh = {**RGB, **(late or {}), "brightness": 16, "onOff": 1}
                self.overlap(late, [fresh] * 3, **options)
                self.client.set_color.assert_not_called()

    def test_expired_prior_edit_cannot_establish_a_baseline(self):
        with patch("govee_h6870.engine.h6870_recovery.time") as clock:
            clock.monotonic.return_value = float("inf")
            self.overlap(RGB, [dict(RGB, brightness=16)] * 3)
        self.client.set_color.assert_not_called()

    def test_external_color_after_overlap_cancels_retry(self):
        stale_rgb = dict(RGB, brightness=16)
        external = dict(stale_rgb, color=dict(r=99, g=45, b=23))
        self.overlap(RGB, [stale_rgb, external, stale_rgb])
        self.client.set_color.assert_not_called()

    async def test_white_recovery_has_one_packet_budget_even_if_lost(self):
        self.dev, self.client = self.add("192.0.2.2", RGB)
        self.client.get_status.return_value = dict(RGB, brightness=15)
        async with maintain_devices(self.manager, readback_delay=0):
            self.dev.apply_command({"brightness": 15, "kelvin": 3500})
            await self.wait_reads(6)
            await asyncio.sleep(0.03)
        self.assertEqual(self.client.get_status.call_count, 6)
        self.assertEqual(self.client.set_color.call_args_list, [call(0, 0, 0, kelvin=3500)] * 2)
        self.client.set_power.assert_called_once_with(True)
        self.client.set_brightness.assert_called_once_with(15)
        self.assertEqual(self.dev.reported_state["kelvin"], 0)
        self.assertEqual(self.dev.kelvin, 3500)

    async def test_dropped_ddp_brightness_and_one_read_timeout_keep_frames_moving(self):
        frame = [(12, 34, 56)] * 250
        self.dev.push_external_ddp_frame(frame)
        self.client.reset_mock()
        entered, release = threading.Event(), threading.Event()
        replies = iter([WHITE, WHITE, dict(WHITE, brightness=14)])

        def reply(**kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(3)
                return None
            return next(replies)

        self.client.get_status.side_effect = reply
        async with maintain_devices(self.manager, readback_delay=0):
            self.dev.apply_command({"brightness": 14})
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await asyncio.sleep(0.04)
                await asyncio.wait_for(asyncio.to_thread(self.dev.push_external_ddp_frame, frame), 1)
                self.client.razer_colors.assert_called_once()
            finally:
                release.set()
            await self.wait_reads(4)
        self.assertEqual(self.dev.reported_state["brightness"], 14)
        self.assertEqual(self.dev.mode, "ddp")
        self.assertTrue(self.dev.has_lease("ddp"))
        self.assertEqual(self.client.set_brightness.call_args_list, [call(14), call(14)])
        self.client.set_color.assert_not_called()
        self.client.set_power.assert_not_called()
        self.client.razer_arm.assert_not_called()

    def test_ddp_does_not_replay_edits_on_ambiguous_readback(self):
        for index, replies in enumerate((
            (None, None, WHITE),
            (WHITE, WHITE, None),
            (WHITE, WHITE, dict(WHITE, onOff=0)),
            (WHITE, WHITE, dict(WHITE, brightness=15)),
            (WHITE, WHITE, dict(WHITE, brightness=14)),
            (WHITE, dict(WHITE, brightness=15), WHITE),
            (WHITE, dict(WHITE, colorTemInKelvin=3500), WHITE),
            (WHITE, dict(WHITE, color=RGB["color"]), WHITE),
        ), start=2):
            with self.subTest(replies=replies):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                self.dev.push_external_ddp_frame([(12, 34, 56)] * 250)
                generation = self.failed_edit(replies, {"brightness": 14})
                self.client.reset_mock()
                self.dev._recover_command(generation, lambda: True)
                self.assertEqual(self.client.mock_calls, [])

    def test_ddp_brightness_cannot_cross_lease_boundaries(self):
        frame = [(12, 34, 56)] * 250
        for index, change in enumerate(("release", "new stream", "takeover", "expired"), start=2):
            with self.subTest(change=change):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                self.dev.push_external_ddp_frame(frame)
                generation = self.failed_edit((WHITE,) * 3, {"brightness": 14})
                if change == "expired":
                    self.dev._arbiter.active_source(now=float("inf"))
                elif change == "takeover":
                    self.dev.push_music_frame(frame)
                    self.assertEqual(self.dev.mode, "music")
                else:
                    self.dev.release_realtime_source("ddp")
                    if change == "new stream":
                        self.dev.push_external_ddp_frame(frame)
                self.client.reset_mock()
                self.dev._recover_command(generation, lambda: True)
                self.assertEqual(self.client.mock_calls, [])

    def test_ddp_restart_before_expiry_tick_cannot_inherit_an_edit(self):
        frame = [(12, 34, 56)] * 250
        for index, edit_time in enumerate((102.9, 103.0), start=2):
            with (
                self.subTest(edit_time=edit_time),
                patch("govee_h6870.engine.device_manager.time") as clock,
                patch("govee_h6870.engine.arbiter.time", clock),
            ):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                clock.monotonic.return_value = 100.0
                self.dev.push_external_ddp_frame(frame)
                # Edit just before or exactly at TTL. No maintenance tick
                # or explicit release separates the two streams.
                clock.monotonic.return_value = edit_time
                generation = self.failed_edit((WHITE,) * 3, {"brightness": 14})
                self.assertEqual(self.dev._command_check is not None, edit_time < 103.0)
                clock.monotonic.return_value = 103.1
                self.dev.push_external_ddp_frame(frame)
                self.assertEqual(self.client.razer_colors.call_count, 2)
                self.assertTrue(self.dev.has_lease("ddp"))
                self.client.reset_mock()
                self.dev._recover_command(generation, lambda: True)
                self.assertEqual(self.client.mock_calls, [])

    def test_final_brightness_check_rejects_a_replaced_lease_with_the_same_name(self):
        self.dev.push_external_ddp_frame([(1, 2, 3)] * 250)
        generation = self.failed_edit((WHITE,) * 3, {"brightness": 14})
        # Exercise the dispatch guard independently of frame admission.
        self.dev._arbiter.release("ddp")
        self.assertTrue(self.dev._arbiter.try_acquire("ddp"))
        self.client.reset_mock()
        self.dev._recover_command(generation, lambda: True)
        self.assertEqual(self.client.mock_calls, [])

    async def test_ddp_repeated_loss_has_one_retry_and_restores_edited_brightness(self):
        self.dev.push_external_ddp_frame([(1, 2, 3)] * 250)
        self.client.reset_mock()
        # HA and WLED include on=True even when no power write is needed.
        async with maintain_devices(self.manager, readback_delay=0):
            self.dev.apply_command({"on": True, "brightness": 14})
            await self.wait_reads(6)
        self.assertEqual(self.client.get_status.call_count, 6)
        self.assertEqual(self.client.set_brightness.call_args_list, [call(14), call(14)])
        self.client.set_power.assert_not_called()
        self.client.set_color.assert_not_called()
        self.assertEqual(self.dev.reported_state["brightness"], 16)
        self.client.reset_mock()
        self.dev.release_realtime_source("ddp")
        self.assertEqual(self.dev.mode, "white")
        self.assertEqual(self.dev.brightness, 14)
        self.client.set_brightness.assert_called_once_with(14)

    async def test_group_brightness_only_retries_the_ddp_member(self):
        other, peer = self.add("192.0.2.2", WHITE)
        group = self.manager.create_group(name="Pair", member_ids=[self.dev.id, other.id])
        self.dev.push_external_ddp_frame([(1, 2, 3)] * 250)
        self.client.reset_mock()
        self.client.get_status.side_effect = [WHITE] * 3 + [dict(WHITE, brightness=14)]
        async with maintain_devices(self.manager, readback_delay=0):
            self.manager.groups[group["id"]].apply_command({"brightness": 14})
            await self.wait_reads(4)
        self.assertEqual(self.client.set_brightness.call_args_list, [call(14)] * 2)
        peer.set_brightness.assert_called_once_with(14)
        self.assertEqual(peer.get_status.call_count, 3)

    def test_no_brightness_recovery_for_other_modes(self):
        for index, mode in enumerate(("white", "scene", "stream", "music", "designer"), start=2):
            with self.subTest(mode=mode):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                self.dev.mode = mode
                generation = self.failed_edit((WHITE,) * 3, {"brightness": 14})
                self.client.reset_mock()
                self.dev._recover_command(generation, lambda: True)
                self.assertEqual(self.client.mock_calls, [])

    def test_ddp_rechecks_identity_deadline_and_shutdown(self):
        for index, change in enumerate(("identity", "address", "deadline", "stop", "close"), start=2):
            with self.subTest(change=change):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                self.dev.push_external_ddp_frame([(12, 34, 56)] * 250)
                generation = self.failed_edit((WHITE,) * 3, {"brightness": 14})
                if change == "identity":
                    self.dev.hardware_id = "replacement"
                elif change == "address":
                    self.dev.update_address("192.0.2.91")
                elif change == "deadline":
                    self.dev._command_check.deadline = 0
                elif change == "close":
                    self.dev.close()
                self.client.reset_mock()
                self.dev._recover_command(generation, lambda: change != "stop")
                self.assertEqual(self.client.mock_calls, [])

    def test_no_ddp_retry_for_unchanged_brightness_or_a_power_write(self):
        self.dev.push_external_ddp_frame([(12, 34, 56)] * 250)
        for on in (True, False):
            self.dev.reported_state["on"] = on
            cmd = {"brightness": 16} if on else {"on": True, "brightness": 14}
            generation = self.failed_edit((WHITE,) * 3, cmd)
            self.client.reset_mock()
            self.dev._recover_command(generation, lambda: True)
            self.assertEqual(self.client.mock_calls, [])

    def test_partial_previous_brightness_only_excludes_ddp_recovery(self):
        self.dev.reported_state.pop("brightness")
        generation = self.failed_edit()
        self.dev._recover_command(generation, lambda: True)
        self.assertEqual(self.client.set_color.call_count, 2)
        self.dev.push_external_ddp_frame([(1, 2, 3)] * 250)
        self.dev.reported_state.pop("brightness")
        self.client.reset_mock()
        generation = self.failed_edit((OLD_COLOR,) * 3, {"brightness": 14})
        self.dev._recover_command(generation, lambda: True)
        self.client.set_brightness.assert_called_once_with(14)

    def failed_edit(self, replies=(OLD_COLOR,) * 3, command=COMMAND):
        self.dev.apply_command(command)
        generation = self.dev._readback_generation
        for index, reply in enumerate(replies):
            self.client.get_status.return_value = reply
            if self.dev.poll_status_once(after_command=True, final_attempt=index == 2) is not False:
                break
        return generation

    def test_only_repeated_explicit_misses_including_the_final_reply_qualify(self):
        cases = (
            (None, None, OLD_COLOR),
            (OLD_COLOR, OLD_COLOR, None),
            (OLD_COLOR, OLD_COLOR, {"onOff": 1, "brightness": "invalid"}),
            (OLD_COLOR, OLD_COLOR, dict(OLD_COLOR, brightness=20.9)),
            (OLD_COLOR, OLD_COLOR, dict(OLD_COLOR, colorTemInKelvin=3200.9)),
            (OLD_COLOR, OLD_COLOR, dict(OLD_COLOR, onOff=True)),
            (OLD_COLOR, OLD_COLOR, dict(OLD_COLOR, color=dict(r=False, g=0, b=0))),
            (OLD_COLOR, OLD_COLOR, {"onOff": 1, "brightness": 20}),
            (OLD_COLOR, OLD_COLOR, WHITE),
            (OLD_COLOR, OLD_COLOR, RGB),
            (OLD_COLOR, dict(OLD_COLOR, onOff=0), OLD_COLOR),
            (OLD_COLOR, dict(OLD_COLOR, colorTemInKelvin=4200), OLD_COLOR),
        )
        for replies in cases:
            with self.subTest(replies=replies):
                self.client.get_status.return_value = WHITE
                self.dev.poll_status_once()
                self.client.reset_mock()
                generation = self.failed_edit(replies)
                self.dev._recover_command(generation, lambda: True)
                self.client.set_color.assert_called_once()

    def test_expiry_and_identity_change_cancel_recovery(self):
        with patch("govee_h6870.engine.h6870_recovery._RECOVERY_WINDOW", 0):
            generation = self.failed_edit()
        self.dev._recover_command(generation, lambda: True)
        self.client.set_color.assert_called_once()
        self.client.reset_mock()
        generation = self.failed_edit()
        self.dev.hardware_id = "replacement"
        self.dev._recover_command(generation, lambda: True)
        self.client.set_color.assert_called_once()

    def test_newer_command_owns_readback_and_repair_budget(self):
        old = self.failed_edit()
        new = self.failed_edit()
        self.client.reset_mock()
        self.dev._recover_command(old, lambda: True)
        self.assertIsNone(self.dev.poll_status_once(after_command=True, expected_generation=old))
        self.assertEqual(self.client.mock_calls, [])
        self.dev._recover_command(new, lambda: True)
        self.dev._recover_command(new, lambda: True)
        self.client.set_color.assert_called_once_with(55, 90, 105, kelvin=0)

    def test_recheck_after_final_poll_rejects_superseded_edits_and_takeover(self):
        for index, action in enumerate((
            lambda: self.dev.apply_command({"on": False}),
            lambda: self.dev.apply_command({"brightness": 25}),
            lambda: self.dev.apply_command({"kelvin": 3000}),
            lambda: self.dev.update_address("192.0.2.91"),
            lambda: self.dev.push_external_ddp_frame([(1, 2, 3)] * 250),
            lambda: self.dev.mapper_show_pattern("all", arm=True),
            lambda: self.manager.remove_device(self.dev.id),
        ), start=2):
            with self.subTest(case=index):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                generation = self.failed_edit()
                action()
                self.client.reset_mock()
                self.dev._recover_command(generation, lambda: True)
                self.assertEqual(self.client.mock_calls, [])

    async def test_shutdown_during_final_read_cannot_send_a_late_packet(self):
        entered, release = threading.Event(), threading.Event()

        def reply(**kwargs):
            if self.client.get_status.call_count == 3:
                entered.set()
                release.wait(3)
            return OLD_COLOR

        self.client.get_status.side_effect = reply
        exiting = asyncio.Event()

        async def run():
            async with maintain_devices(self.manager, readback_delay=0):
                self.dev.apply_command(COMMAND)
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                exiting.set()

        task = asyncio.create_task(run())
        try:
            await asyncio.wait_for(exiting.wait(), 2)
            self.assertFalse(task.done())
        finally:
            release.set()
            await task
        self.client.set_color.assert_called_once()
