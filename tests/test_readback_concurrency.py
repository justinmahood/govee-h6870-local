"""Exercise actual read ordering with simulated independent and shared transports."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine import DeviceCapabilities, DeviceManager, DriverRegistry
from govee_h6870.engine.maintenance import _READBACK_WORKERS, maintain_devices


class TestReadbackConcurrency(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        make = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        self.lan = make.return_value
        self.lan.get_status.return_value = {"onOff": 1, "brightness": 10}
        self.outputs = {}

        def create(cfg):
            driver = Mock(pixel_count=2, reverse=False, capabilities=DeviceCapabilities(2, status_readback=True))
            driver.read_status.return_value = {"on": True, "brightness": 10}
            self.outputs[cfg.device_id] = driver
            return driver

        registry = DriverRegistry()
        registry.register("panel", create)
        self.manager = DeviceManager({}, self.folder, drivers=registry)
        self.addCleanup(self.manager.close_all)
        self.strand = self.manager.add_device({"ip": "192.0.2.1"})
        self.panel = self.manager.add_device({"driver": "panel", "device_id": "wall"})
        self.output = self.outputs["wall"]
        self.lan.reset_mock()
        self.output.reset_mock()

    async def wait_for(self, event):
        self.assertTrue(await asyncio.to_thread(event.wait, 2))

    async def test_saturated_readbacks_leave_a_single_host_worker_free(self):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        full, expired = asyncio.Event(), asyncio.Event()
        release = threading.Event()
        lock = threading.Lock()
        readers = set()

        def slow(**kwargs):
            with lock:
                readers.add(threading.get_ident())
                if len(readers) == _READBACK_WORKERS:
                    loop.call_soon_threadsafe(full.set)
            release.wait(5)
            return True

        for i in range(_READBACK_WORKERS + 2):
            self.manager.add_device({"driver": "panel", "device_id": f"extra_{i}"})
        for device in self.manager.ordered_devices():
            device.poll_status_once = slow
        self.strand.expire_source = lambda: loop.call_soon_threadsafe(expired.set)
        async with maintain_devices(self.manager, status_interval=0.01, lease_interval=0.01, readback_delay=0):
            try:
                async with asyncio.timeout(2):
                    await full.wait()
                    expired.clear()
                    await asyncio.to_thread(self.panel.apply_command, {"brightness": 45})
                    await expired.wait()
                self.assertEqual(len(readers), _READBACK_WORKERS)
                self.output.set_brightness.assert_called_once_with(45)
            finally:
                release.set()

    async def test_shutdown_drains_periodic_and_command_reads_through_two_cancellations(self):
        polling, probing, release_poll, release_probe, poll_done = (threading.Event() for _ in range(5))

        def poll():
            polling.set()
            release_poll.wait(5)
            poll_done.set()

        def probe(**kwargs):
            if kwargs.get("after_command"):
                probing.set()
                release_probe.wait(5)
            return False

        self.strand.poll_status_once = poll
        self.panel.poll_status_once = probe

        async def run():
            async with maintain_devices(self.manager, status_interval=0.01, readback_delay=0):
                self.manager.request_readback(self.panel)
                await asyncio.Event().wait()

        task = asyncio.create_task(run())
        try:
            await self.wait_for(polling)
            await self.wait_for(probing)
            task.cancel()
            await asyncio.sleep(0)
            release_poll.set()
            await self.wait_for(poll_done)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            self.assertIsNotNone(self.manager.request_readback)
        finally:
            release_poll.set()
            release_probe.set()
            if not task.cancelling():
                task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNone(self.manager.request_readback)

    async def test_one_driver_failure_isolated_in_both_task_groups(self):
        failed, passed = set(), set()
        lock = threading.Lock()
        complete = threading.Event()

        def visit(broken, **kwargs):
            with lock:
                (failed if broken else passed).add(bool(kwargs.get("after_command")))
                if len(failed) == len(passed) == 2:
                    complete.set()
            if broken:
                raise RuntimeError("offline")
            return True

        self.strand.poll_status_once = lambda **kw: visit(True, **kw)
        self.panel.poll_status_once = lambda **kw: visit(False, **kw)
        with self.assertLogs("govee_h6870.engine.maintenance", "ERROR") as logs:
            async with maintain_devices(self.manager, status_interval=0.01, readback_delay=0):
                self.manager.request_readback(self.strand)
                self.manager.request_readback(self.panel)
                await self.wait_for(complete)
        self.assertGreaterEqual(len(logs.output), 2)
        self.assertTrue(all(self.strand.id in line for line in logs.output))

    async def test_busy_driver_coalesces_newer_edits_while_a_peer_progresses(self):
        entered, release, peer, finished = (threading.Event() for _ in range(4))

        def read():
            if not entered.is_set():
                entered.set()
                release.wait(5)
                return {"on": False}
            finished.set()
            return {"on": True, "brightness": 50}

        self.output.read_status.side_effect = read
        self.strand.poll_status_once = lambda **kwargs: peer.set() or True
        with patch.object(self.panel, "poll_status_once", wraps=self.panel.poll_status_once) as poll:
            async with maintain_devices(self.manager, readback_delay=0):
                self.panel.apply_command({"brightness": 30})
                first = self.panel._readback_generation
                try:
                    await self.wait_for(entered)
                    self.panel.apply_command({"brightness": 40})
                    self.panel.apply_command({"brightness": 50})
                    self.manager.request_readback(self.strand)
                    await self.wait_for(peer)
                    poll.assert_called_once()
                finally:
                    release.set()
                await self.wait_for(finished)
        self.assertEqual([c.kwargs["expected_generation"] for c in poll.call_args_list], [first, first + 2])
        self.assertEqual(self.panel.reported_state, {"on": True, "brightness": 50})

    async def test_probe_releases_original_lock_and_discards_superseded_retry(self):
        first, peer = threading.Event(), threading.Event()

        def superseded(**kwargs):
            # Advance the generation before the new enqueue callback reaches the loop.
            self.panel._readback.queue("brightness", on=True)
            self.panel._readback_lock = threading.Lock()
            first.set()
            return False

        self.panel.poll_status_once = Mock(side_effect=superseded)
        self.strand.poll_status_once = lambda **kwargs: peer.set() or True
        with patch("govee_h6870.engine.maintenance._READBACK_RETRY_DELAYS", (0,)):
            async with maintain_devices(self.manager, readback_delay=0.02):
                self.manager.request_readback(self.panel)
                await self.wait_for(first)
                self.manager.request_readback(self.strand)
                await self.wait_for(peer)
        self.panel.poll_status_once.assert_called_once()

    async def test_dhcp_rebind_waits_for_active_read_then_probes_new_address(self):
        old, new = self.strand.ip, "192.0.2.20"
        self.manager._add_device(old, hardware_id="AA:01")
        self.lan.ip = old
        entered, waiting, release = (threading.Event() for _ in range(3))
        addresses = []
        update = self.strand._set_address

        def rebind(ip):
            waiting.set()
            update(ip)

        def read(**kwargs):
            addresses.append(self.lan.ip)
            if self.lan.ip == old:
                entered.set()
                release.wait(5)
                return {"onOff": 1, "brightness": 15}
            return {"onOff": 1, "brightness": 80}

        self.lan.get_status.side_effect = read
        with patch.object(self.strand, "_set_address", rebind):
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(asyncio.to_thread(self.strand.poll_status_once))
                try:
                    await self.wait_for(entered)
                    moved = tasks.create_task(asyncio.to_thread(self.manager._add_device, new, hardware_id="AA:01"))
                    await self.wait_for(waiting)
                    await asyncio.wait_for(asyncio.to_thread(self.panel.poll_status_once), 2)
                    self.assertEqual((self.lan.ip, self.strand.ip), (old, old))
                finally:
                    release.set()
        self.assertIs(moved.result(), self.strand)
        self.assertEqual(addresses, [old, new])
        self.assertEqual(self.strand.ip, new)
        self.assertEqual(self.strand.reported_state["brightness"], 80)

    async def test_scan_blocks_lan_across_managers_but_independent_commands_still_settle(self):
        scanning, waiting, release, confirmed = (threading.Event() for _ in range(4))
        other = DeviceManager({}, self.folder / "other")
        self.addCleanup(other.close_all)
        poll = self.strand.poll_status_once

        def scan(timeout):
            scanning.set()
            release.wait(5)
            return []

        def poll_lan(**kwargs):
            waiting.set()
            return poll(**kwargs)

        def on_change(device):
            if device.reported_state["brightness"] == 50:
                confirmed.set()

        self.lan.get_status.return_value = {"onOff": 1, "brightness": 50}
        self.output.read_status.return_value = {"on": True, "brightness": 50}
        with (
            patch("govee_h6870.engine.builtin_drivers.discover", side_effect=scan),
            patch.object(self.strand, "poll_status_once", poll_lan),
            patch.object(self.panel, "_on_change", on_change),
        ):
            async with maintain_devices(self.manager, readback_delay=0):
                task = asyncio.create_task(asyncio.to_thread(other.run_discovery))
                try:
                    await self.wait_for(scanning)
                    self.strand.apply_command({"brightness": 50})
                    await self.wait_for(waiting)
                    self.panel.apply_command({"brightness": 50})
                    await self.wait_for(confirmed)
                    self.lan.get_status.assert_not_called()
                    self.output.read_status.assert_called_once()
                finally:
                    release.set()
                    await task
        self.lan.get_status.assert_called_once()
        self.assertEqual(self.strand.reported_state["brightness"], 50)

    async def test_periodic_reads_keep_shared_port_order_while_other_drivers_progress(self):
        entered, release, panel_read = (threading.Event() for _ in range(3))
        second = self.manager.add_device({"ip": "192.0.2.2"})
        self.lan.reset_mock()

        def read_lan(**kwargs):
            entered.set()
            release.wait(5)
            return {"onOff": 1, "brightness": 30}

        self.lan.get_status.side_effect = read_lan
        self.output.read_status.side_effect = lambda: panel_read.set() or {"on": True}
        with patch.object(second, "poll_status_once", wraps=second.poll_status_once) as later:
            async with maintain_devices(self.manager, status_interval=0.01):
                try:
                    await self.wait_for(entered)
                    await self.wait_for(panel_read)
                    self.lan.get_status.assert_called_once()
                    later.assert_not_called()
                finally:
                    release.set()
                async with asyncio.timeout(2):
                    while second.reported_state.get("brightness") != 30:
                        await asyncio.sleep(0.005)

    async def test_per_device_reads_are_ordered_and_writes_supersede_blocked_probes(self):
        other = self.manager.add_device({"driver": "panel", "device_id": "desk"})
        entered, release, waiting = (threading.Event() for _ in range(3))

        def read():
            if not entered.is_set():
                entered.set()
                release.wait(5)
                return {"on": False}
            return {"on": True, "brightness": 75}

        def next_probe():
            waiting.set()
            return self.panel.poll_status_once(after_command=True)

        self.output.read_status.side_effect = read
        async with asyncio.TaskGroup() as tasks:
            first = tasks.create_task(asyncio.to_thread(self.panel.poll_status_once))
            try:
                await self.wait_for(entered)
                async with asyncio.timeout(2):
                    await asyncio.to_thread(other.poll_status_once)
                    await asyncio.to_thread(self.panel.apply_command, {"brightness": 75})
                last = tasks.create_task(asyncio.to_thread(next_probe))
                await self.wait_for(waiting)
                self.assertTrue(self.panel._readback_lock.locked())
                self.output.read_status.assert_called_once()
                self.output.set_brightness.assert_called_once_with(75)
            finally:
                release.set()
        self.assertIsNone(first.result())
        self.assertTrue(last.result())
        self.assertEqual(self.panel.reported_state, {"on": True, "brightness": 75})
