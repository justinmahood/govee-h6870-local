"""Maintenance must work without a web application or real LAN clients."""

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine import DeviceManager
from govee_h6870.engine.maintenance import maintain_devices


class TestMaintenance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        transport = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        self.client = transport.return_value
        self.client.get_status.return_value = {"onOff": 1}
        self.manager = DeviceManager({}, Path(tmp))
        self.addCleanup(self.manager.close_all)
        self.first = self.manager._add_device("192.0.2.1")
        self.client.reset_mock()

    async def test_speech_expiry_skips_idle_groups_and_isolates_failures(self):
        for name in ("idle", "broken", "healthy"):
            self.manager.create_group(name=name, member_ids=[self.first.id])
        idle, broken, healthy = self.manager.ordered_groups()
        broken.arm_speech()
        healthy.arm_speech()
        healthy._speech_override["hard_expires_at"] = 0
        expired = threading.Event()
        with (
            patch.object(idle, "prepare_speech") as unused,
            patch.object(broken, "prepare_speech", side_effect=OSError("offline")),
            patch.object(healthy, "_on_runtime_change", side_effect=lambda _: expired.set()),
            self.assertLogs("govee_h6870.engine.maintenance", "ERROR") as logged,
        ):
            async with maintain_devices(self.manager, lease_interval=0.01):
                self.assertTrue(await asyncio.to_thread(expired.wait, 2))
        unused.assert_not_called()
        self.assertIsNone(healthy._speech_override)
        self.assertIn(broken.id, logged.output[0])

    async def test_group_color_settles_after_two_partial_replies_without_rewriting(self):
        with patch("govee_h6870.engine.builtin_drivers.GoveeLanClient") as transport:
            second_client = transport.return_value
            second_client.get_status.return_value = {"onOff": 1}
            second = self.manager._add_device("192.0.2.2")
        group = self.manager.create_group(name="Pair", member_ids=[self.first.id, second.id])
        rgb = {"r": 55, "g": 90, "b": 105}
        second_client.reset_mock()
        second_client.get_status.return_value = {"onOff": 1, "brightness": 20, "colorTemInKelvin": 0, "color": rgb}
        self.client.get_status.side_effect = [
            {"onOff": 1, "brightness": 20, "colorTemInKelvin": 3200, "color": rgb},
            {"onOff": 1, "brightness": 20, "colorTemInKelvin": 0, "color": dict(r=0, g=0, b=0)},
            {"onOff": 1, "brightness": 20, "colorTemInKelvin": 0, "color": rgb},
        ]
        reports = []
        with patch.object(self.first, "_on_change", lambda dev: reports.append(dev.reported_state)):
            async with maintain_devices(self.manager):
                await asyncio.to_thread(
                    self.manager.groups[group["id"]].apply_command, {"brightness": 20, "rgb": [55, 90, 105]},
                )
                async with asyncio.timeout(4):
                    while len([r for r in reports if "kelvin" in r]) < 3:
                        await asyncio.sleep(0.01)
        self.assertEqual([r["kelvin"] for r in reports if "kelvin" in r], [3200, 0, 0])
        self.assertEqual(self.first.reported_state["rgb"], [55, 90, 105])
        self.assertEqual(second.reported_state, self.first.reported_state)
        second_client.get_status.assert_called_once()
        second_client.set_color.assert_called_once_with(55, 90, 105, kelvin=0)
        self.assertEqual(self.client.get_status.call_count, 3)
        self.client.set_brightness.assert_called_once_with(20)
        self.client.set_color.assert_called_once_with(55, 90, 105, kelvin=0)

    async def test_power_confirmation_stops_at_first_matching_read(self):
        self.client.get_status.side_effect = [{"onOff": 1}, {"onOff": 0}, {"onOff": 1}]
        with patch("govee_h6870.engine.maintenance._READBACK_RETRY_DELAYS", (0, 0)):
            async with maintain_devices(self.manager, readback_delay=0):
                await asyncio.to_thread(self.first.apply_command, {"on": False})
                async with asyncio.timeout(2):
                    while self.client.get_status.call_count < 2:
                        await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)
        self.assertEqual(self.client.get_status.call_count, 2)
        self.assertEqual(self.first.reported_state, {"on": False})
        self.client.set_power.assert_called_once_with(False)

    async def test_missed_reads_are_bounded_and_do_not_count_as_idle_misses(self):
        self.client.get_status.return_value = None
        for _ in range(2):
            self.first.poll_status_once()
        self.client.reset_mock()
        with patch("govee_h6870.engine.maintenance._READBACK_RETRY_DELAYS", (0, 0)):
            async with maintain_devices(self.manager, readback_delay=0):
                await asyncio.to_thread(self.first.apply_command, {"on": False})
                async with asyncio.timeout(2):
                    while self.client.get_status.call_count < 3:
                        await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)
        self.assertEqual(self.client.get_status.call_count, 3)
        self.assertTrue(self.first.reachable)
        self.assertEqual(self.first.reported_state, {"on": True})
        self.client.set_power.assert_called_once_with(False)
        self.first.poll_status_once()
        self.assertFalse(self.first.reachable)

    async def test_new_command_during_read_discards_old_reply_and_gets_fresh_budget(self):
        entered, release = threading.Event(), threading.Event()
        replies = iter([None, {"onOff": 1, "brightness": 42}, {"onOff": 1, "brightness": 90}])

        def read(**kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(3)
                return {"onOff": 1, "brightness": 1}
            return next(replies)

        self.client.get_status.side_effect = read
        reports = []
        with patch.object(self.first, "_on_change", lambda dev: reports.append(dev.reported_state)), \
                patch("govee_h6870.engine.maintenance._READBACK_RETRY_DELAYS", (0, 0)):
            async with maintain_devices(self.manager, readback_delay=0):
                await asyncio.to_thread(self.first.apply_command, {"brightness": 42})
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await asyncio.to_thread(self.first.apply_command, {"brightness": 90})
                finally:
                    release.set()
                async with asyncio.timeout(2):
                    while self.first.reported_state.get("brightness") != 90:
                        await asyncio.sleep(0.01)
        self.assertNotIn(1, [r.get("brightness") for r in reports])
        self.assertEqual(self.client.get_status.call_count, 4)

    async def test_pending_retry_does_not_delay_fresh_commands_or_shutdown(self):
        other = self.manager._add_device("192.0.2.2")
        ready = threading.Event()
        self.first.poll_status_once = Mock(return_value=False)
        other.poll_status_once = Mock(side_effect=lambda **kwargs: ready.set())
        with patch("govee_h6870.engine.maintenance._READBACK_RETRY_DELAYS", (60,)):
            async with asyncio.timeout(3), maintain_devices(self.manager, readback_delay=0):
                self.manager.request_readback(self.first)
                while not self.first.poll_status_once.called:
                    await asyncio.sleep(0.01)
                self.manager.request_readback(other)
                self.assertTrue(await asyncio.to_thread(ready.wait, 2))
                self.first.poll_status_once.return_value = True
                self.manager.request_readback(self.first)
                while self.first.poll_status_once.call_count < 2:
                    await asyncio.sleep(0.01)
                other.poll_status_once = Mock(return_value=False)
                self.manager.request_readback(other)
                while not other.poll_status_once.called:
                    await asyncio.sleep(0.01)

    async def test_worker_requests_coalesce_per_device_and_detach_on_exit(self):
        ready = threading.Event()
        self.first.poll_status_once = Mock()
        async with maintain_devices(self.manager, readback_delay=0.08):
            other = self.manager._add_device("192.0.2.2")
            other.poll_status_once = Mock(side_effect=lambda **kwargs: ready.set())

            def commands():
                for dev in (self.first, self.first, other):
                    dev.apply_command({"brightness": 62})

            await asyncio.to_thread(commands)
            self.assertTrue(await asyncio.to_thread(ready.wait, 2))
        self.first.poll_status_once.assert_called_once_with(
            after_command=True, final_attempt=False, expected_generation=self.first._readback_generation,
        )
        other.poll_status_once.assert_called_once_with(
            after_command=True, final_attempt=False, expected_generation=other._readback_generation,
        )
        self.assertIsNone(self.manager.request_readback)
        await asyncio.to_thread(commands)
        self.assertEqual(other.poll_status_once.call_count, 1)

    async def test_removed_device_does_not_receive_a_queued_readback(self):
        self.first.poll_status_once = Mock()
        async with maintain_devices(self.manager, readback_delay=0.01):
            self.manager.request_readback(self.first)
            self.manager.remove_device(self.first.id)
            fresh = self.manager._add_device("192.0.2.1")
            ready = threading.Event()
            fresh.poll_status_once = Mock(side_effect=lambda **kwargs: ready.set())
            self.manager.request_readback(fresh)
            self.assertTrue(await asyncio.to_thread(ready.wait, 2))
        self.first.poll_status_once.assert_not_called()
        fresh.poll_status_once.assert_called_once_with(
            after_command=True, final_attempt=False, expected_generation=fresh._readback_generation,
        )

    async def test_independent_timers_drain_before_shutdown(self):
        entered, release, finished, expired = (threading.Event() for _ in range(4))

        exiting = asyncio.Event()

        def slow_poll():
            entered.set()
            release.wait(3)
            finished.set()

        self.first.poll_status_once = slow_poll
        self.first.expire_source = expired.set

        async def run():
            async with maintain_devices(self.manager, lease_interval=0.01, status_interval=0.01):
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                expired.clear()
                self.assertTrue(await asyncio.to_thread(expired.wait, 2))
                exiting.set()

        task = asyncio.create_task(run())
        try:
            await asyncio.wait_for(exiting.wait(), 2)
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                with self.assertRaisesRegex(RuntimeError, "owner"):
                    async with maintain_devices(self.manager):
                        self.fail("Started a second owner while polling")
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(finished.is_set())
        self.assertIsNone(self.manager.request_readback)

        # Devices registered before either session must follow the new owner.
        ready = threading.Event()
        self.first.poll_status_once = Mock(side_effect=lambda **kwargs: ready.set())
        async with maintain_devices(self.manager, readback_delay=0):
            await asyncio.to_thread(self.first.apply_command, {"brightness": 42})
            self.assertTrue(await asyncio.to_thread(ready.wait, 2))

    async def test_loop_closure_during_post_is_harmless(self):
        loop = asyncio.get_running_loop()
        async with maintain_devices(self.manager):
            callback = self.manager.request_readback
            with patch.object(loop, "call_soon_threadsafe", side_effect=RuntimeError("Event loop is closed")), \
                    patch.object(loop, "is_closed", return_value=True):
                callback(self.first)
        with patch.object(loop, "call_soon_threadsafe") as post:
            callback(self.first)
            post.assert_not_called()

    async def test_invalid_intervals_do_not_acquire_ownership(self):
        for name in ("lease_interval", "status_interval", "readback_delay"):
            invalid = [True, False, -0.01, float("nan"), float("inf"), float("-inf")]
            if name != "readback_delay":
                invalid.append(0)
            for value in invalid:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    async with maintain_devices(self.manager, **{name: value}):
                        self.fail("Invalid timer started")
                self.assertIsNone(self.manager.request_readback)

    async def test_late_write_extends_only_its_own_settling_time(self):
        other = self.manager._add_device("192.0.2.2")
        order = []
        ready = threading.Event()
        self.first.poll_status_once = lambda **kwargs: (order.append("first"), ready.set())
        other.poll_status_once = lambda **kwargs: order.append("other")
        async with maintain_devices(self.manager, readback_delay=0.08):
            self.manager.request_readback(self.first)
            self.manager.request_readback(other)
            await asyncio.sleep(0.01)
            self.manager.request_readback(self.first)
            self.assertTrue(await asyncio.to_thread(ready.wait, 2))
        self.assertEqual(order, ["other", "first"])

    async def test_one_failing_strand_does_not_stop_other_leases(self):
        other = self.manager._add_device("192.0.2.2")
        expired = threading.Event()
        self.first.expire_source = Mock(side_effect=OSError("offline"))
        other.expire_source = expired.set
        with self.assertLogs("govee_h6870.engine.maintenance", level="ERROR"):
            async with maintain_devices(self.manager, lease_interval=0.01):
                with self.assertRaises(RuntimeError):
                    async with maintain_devices(self.manager):
                        self.fail("A second service took over the readback callback")
                self.assertTrue(await asyncio.to_thread(expired.wait, 2))
