"""Exercise actual read ordering with simulated independent and shared transports."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine import DeviceCapabilities, DeviceManager, DriverRegistry
from govee_h6870.engine.maintenance import maintain_devices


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
