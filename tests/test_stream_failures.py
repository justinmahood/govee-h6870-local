"""Failures in local stream workers must leave the published state usable."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine.device_manager import DeviceManager

EFFECT = "3D: Rings"


class TestStreamFailures(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("govee_h6870.engine.device_manager.time.sleep"))
        clients = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        self.clients = [Mock(), Mock()]
        for client in self.clients:
            client.get_status.return_value = {"onOff": 1}
        clients.side_effect = self.clients
        self.manager = DeviceManager({}, Path(directory))
        self.addCleanup(self.manager.close_all)
        self.left, self.right = [self.manager._add_device(f"192.0.2.{n}") for n in (1, 2)]
        gid = self.manager.create_group(name="pair", member_ids=[self.left.id, self.right.id])["id"]
        self.group = self.manager.groups[gid]

    def test_temporary_write_failure_retries_and_keeps_the_animation_running(self):
        recovered = threading.Event()

        def write(_pixels):
            if self.clients[0].razer_colors.call_count == 1:
                raise OSError("connection lost")
            recovered.set()

        self.clients[0].razer_colors.side_effect = write
        self.left.apply_command({"effect": EFFECT})
        self.assertTrue(recovered.wait(2))
        state = self.left.to_dict()
        self.assertEqual(state["mode"], "stream")
        self.assertEqual(state["stream_error_count"], 1)
        self.assertIn("connection lost", state["last_stream_error"])
        self.assertTrue(self.left._stream_thread.is_alive())

    def test_persistent_write_failure_stops_and_publishes_clear_state(self):
        self.left.apply_command({"kelvin": 3100})
        self.clients[0].razer_colors.side_effect = OSError("no route")
        with patch.object(self.manager, "broadcast") as publish:
            self.left.apply_command({"effect": EFFECT})
            self.left._stream_thread.join(2)
            state = publish.call_args.args[1]["device"]
        self.assertFalse(self.left._stream_thread.is_alive())
        self.assertEqual((state["mode"], state["effect"]), ("white", ""))
        self.assertEqual(state["stream_error_count"], 3)
        self.assertEqual(self.clients[0].razer_colors.call_count, 3)
        self.clients[0].razer_arm.assert_called_with(False)
        self.clients[0].razer_colors.side_effect = None
        self.left.apply_command({"effect": EFFECT})
        self.assertEqual(self.left.to_dict()["stream_error_count"], 0)

    def test_group_renderer_failure_releases_leases_and_restores_members(self):
        def render(_t):
            if self.clients[0].razer_colors.call_count:
                raise ValueError("bad renderer")
            return [(0, 1, 2)] * 500

        self.group.apply_command({"kelvin": 3200})
        with patch.dict("govee_h6870.engine.groups.STREAM_EFFECTS", {"probe": lambda *_: render}):
            self.group.apply_command({"effect": "probe"})
            self.group._stream_thread.join(2)
        self.assertFalse(self.group._stream_thread.is_alive())
        self.assertEqual((self.group.mode, self.group.effect), ("white", ""))
        self.assertIn("bad renderer", self.group.to_dict()["last_stream_error"])
        for dev in (self.left, self.right):
            self.assertIsNone(dev._owner)
            self.assertEqual(dev.mode, "white")

    def test_replaced_renderer_cannot_publish_a_late_failure(self):
        entered = threading.Event()
        stopped = threading.Event()

        def stalled(_elapsed):
            entered.set()
            stopped.wait(2)
            raise ValueError("retired renderer")

        with patch.dict("govee_h6870.engine.device_manager.STREAM_EFFECTS", {"old": lambda *_: stalled}):
            self.left.apply_command({"effect": "old"})
            self.assertTrue(entered.wait(1))
            pacer = self.left._stream_pacer
            stop = pacer.stop

            def signal_stop():
                stop()
                stopped.set()

            with patch.object(pacer, "stop", signal_stop):
                self.left.apply_command({"effect": EFFECT})
        self.assertEqual(self.left.effect, EFFECT)
        self.assertIsNone(self.left.to_dict()["last_stream_error"])
        self.assertTrue(self.left._stream_thread.is_alive())

    def test_group_keeps_healthy_strand_running_and_reports_recovery(self):
        failed, recovered = threading.Event(), threading.Event()
        self.clients[0].razer_colors.side_effect = OSError("unavailable")
        original = self.group._on_runtime_change

        def observe(group):
            if group.to_dict()["failed_stream_members"] == [self.left.id]:
                failed.set()
            elif failed.is_set():
                recovered.set()
            original(group)

        with patch.object(self.group, "_on_runtime_change", observe):
            self.group.apply_command({"effect": EFFECT})
            self.assertTrue(failed.wait(2))
            self.clients[0].razer_colors.side_effect = None
            self.assertTrue(recovered.wait(2))
            self.assertTrue(self.group._stream_thread.is_alive())
            self.assertGreater(self.clients[1].razer_colors.call_count, 1)
            self.assertEqual(self.group.to_dict()["failed_stream_members"], [])

    def test_all_members_failing_stops_worker(self):
        for client in self.clients:
            client.razer_colors.side_effect = OSError("offline")
        self.group.apply_command({"effect": EFFECT})
        self.group._stream_thread.join(2)
        self.assertFalse(self.group._stream_thread.is_alive())
        self.assertEqual((self.group.mode, self.group.effect), ("off", ""))
        self.assertEqual(self.group.to_dict()["failed_stream_members"], [self.left.id, self.right.id])
        self.assertTrue(all(dev._owner is None for dev in (self.left, self.right)))

    def test_failed_restore_cannot_leave_a_lease_after_group_worker_exits(self):
        def fail(_frame):
            for client in self.clients:
                client.set_brightness.side_effect = OSError("offline")
            raise OSError("offline")

        for client in self.clients:
            client.razer_colors.side_effect = fail
        self.group.apply_command({"effect": EFFECT})
        self.group._stream_thread.join(2)
        for dev in (self.left, self.right):
            self.assertIsNone(dev._owner)
            self.assertIsNone(dev._baseline)
            self.assertNotEqual(dev.mode, "stream")
