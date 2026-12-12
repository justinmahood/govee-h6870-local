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
        async with maintain_devices(self.manager, readback_delay=0.02):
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

        task = asyncio.create_task(run())
        try:
            async with asyncio.timeout(2):
                while self.manager.request_readback is not None or not entered.is_set():
                    await asyncio.sleep(0.005)
            self.assertFalse(task.done())
        finally:
            release.set()
            await task
        self.assertTrue(finished.is_set())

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
