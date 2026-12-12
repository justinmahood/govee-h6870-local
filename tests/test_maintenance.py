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
        transport = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        transport.return_value.get_status.return_value = {"onOff": 1}
        self.manager = DeviceManager({}, Path(tmp))
        self.addCleanup(self.manager.close_all)
        self.first = self.manager._add_device("192.0.2.1")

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
        self.first.poll_status_once.assert_called_once_with(after_command=True)
        other.poll_status_once.assert_called_once_with(after_command=True)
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
        fresh.poll_status_once.assert_called_once_with(after_command=True)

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
