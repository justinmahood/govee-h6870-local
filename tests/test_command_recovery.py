"""Replay the H6870 command misses using the real driver with a simulated LAN client."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import call, patch

from govee_h6870.engine import DeviceManager
from govee_h6870.engine.maintenance import maintain_devices


WHITE = dict(onOff=1, brightness=16, colorTemInKelvin=3200, color=dict(r=0, g=0, b=0))
RGB = dict(onOff=1, brightness=20, colorTemInKelvin=0, color=dict(r=55, g=90, b=105))
COMMAND = {"brightness": 20, "rgb": [55, 90, 105]}
OLD_COLOR = dict(WHITE, brightness=20)


class TestCommandRecovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("govee_h6870.outputs.time.sleep"))
        self.enterContext(patch("govee_h6870.engine.maintenance._READBACK_RETRY_DELAYS", (0, 0)))
        self.manager = DeviceManager({}, Path(tmp))
        self.addCleanup(self.manager.close_all)
        self.dev, self.client = self.add("192.0.2.1", WHITE)

    def add(self, ip, status):
        with patch("govee_h6870.engine.device_manager.GoveeLanClient") as make:
            client = make.return_value
            client.get_status.return_value = status
            dev = self.manager._add_device(ip)
            client.reset_mock()
            return dev, client

    async def wait_reads(self, count):
        async with asyncio.timeout(2):
            while self.client.get_status.call_count < count:
                await asyncio.sleep(0.005)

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

    def overlap(self, late, fresh, *, intervening=None, after_command=True):
        """Start in white and issue a return to white inside the RGB read."""
        self.dev.apply_command(COMMAND)
        previous = self.dev.reported_state
        seen = self.dev.last_seen

        def reply(**kwargs):
            if intervening:
                intervening()
            self.dev.apply_command({"kelvin": 3200, "brightness": 16})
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

    def test_late_confirmation_never_counts_as_a_fresh_miss(self):
        stale_rgb = dict(RGB, brightness=16)
        self.overlap(RGB, [RGB, None, stale_rgb])
        self.client.set_color.assert_not_called()

    def test_unrelated_or_incomplete_late_replies_cannot_establish_a_baseline(self):
        for index, (late, options) in enumerate((
            (None, {}),
            (dict(RGB, onOff=0), {}),
            (dict(RGB, brightness=18), {}),
            (dict(RGB, colorTemInKelvin=2700), {}),
            (dict(RGB, color=dict(r=1, g=2, b=3)), {}),
            (dict(onOff=1, brightness=20, color=RGB["color"]), {}),
            (RGB, {"intervening": lambda: self.dev.apply_command({"brightness": 15})}),
            (RGB, {"intervening": lambda: setattr(self.dev, "hardware_id", "replacement")}),
            (RGB, {"intervening": lambda: setattr(self.dev._command_check, "deadline", 0)}),
            (RGB, {"after_command": False}),
        ), start=2):
            with self.subTest(late=late, options=options):
                self.dev, self.client = self.add(f"192.0.2.{index}", WHITE)
                # Keep reporting even an unrelated third color to ensure a
                # late reply can't authorize a correction against it.
                fresh = {**RGB, **(late or {}), "brightness": 16, "onOff": 1}
                self.overlap(late, [fresh] * 3, **options)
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

    def test_no_brightness_recovery_for_idle_or_combined_edits(self):
        for cmd in ({"brightness": 14}, {"brightness": 14, "on": True}):
            if "on" in cmd:
                self.dev.push_external_ddp_frame([(12, 34, 56)] * 250)
            generation = self.failed_edit((WHITE,) * 3, cmd)
            self.client.reset_mock()
            self.dev._recover_command(generation, lambda: True)
            self.assertEqual(self.client.mock_calls, [])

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
        with patch("govee_h6870.engine.device_manager._RECOVERY_WINDOW", 0):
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
