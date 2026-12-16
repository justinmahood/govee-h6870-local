"""Persistent identity and status observations for a local strand."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine.inventory import read_inventory
from govee_h6870.devices import DeviceCapabilities
from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.outputs import H6870Output
from govee_h6870.protocol.lan import GoveeDevice


class TestStrandHealth(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.transport = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        self.client = self.transport.return_value
        self.client.get_status.return_value = {"onOff": 1, "brightness": 67}
        self.options = {"auto_discover": False}
        self.manager = self.start()

    def start(self):
        manager = DeviceManager(self.options, self.directory)
        manager.initialize_devices()
        self.addCleanup(manager.close_all)
        return manager

    def test_no_readback_means_available_without_a_fabricated_observation(self):
        with patch.object(H6870Output, "capabilities", DeviceCapabilities(250)):
            dev = self.manager._add_device("192.0.2.7")
            dev.poll_status_once()
            self.assertTrue(dev.to_dict()["reachable"])
            self.assertIsNone(dev.last_seen)
            self.assertEqual(dev.reported_state, {})
            self.client.get_status.assert_not_called()

    def test_initial_white_is_normalized_without_altering_reported_state(self):
        self.client.get_status.return_value = {"onOff": 1, "colorTemInKelvin": 7000}
        for i, bounds in enumerate((None, (1800, 5000)), start=1):
            caps = DeviceCapabilities(250, kelvin_range=bounds, status_readback=True)
            with patch.object(H6870Output, "capabilities", caps):
                dev = self.manager._add_device(f"192.0.2.{i}")
                self.assertEqual(dev.reported_state["kelvin"], 7000)
                self.assertEqual(dev.mode, "white" if bounds else "color")
                if bounds:
                    self.assertEqual(dev.kelvin, 5000)
                self.client.set_color.assert_not_called()

    def test_restart_preserves_entity_map_and_policy_with_static_seed(self):
        dev = self.manager._add_device("192.0.2.7", "named_tree")
        dev.apply_command({"sync_source": "off"})
        dev.map_file.write_text(json.dumps({"leds": [{"x": 0, "y": 0, "z": 0}] * 250}))
        self.options["devices"] = [{"ip": dev.ip, "name": "Renamed"}]
        restored, = self.start().ordered_devices()
        self.assertEqual((restored.id, restored.name, restored.sync_source), ("named_tree", "Renamed", "off"))
        self.assertTrue(restored.has_camera_map)
        self.assertFalse(restored.can_accept_source("ddp"))

    def test_legacy_inventory_adopts_discovery_identity_across_address_change(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = self.directory / "devices.json"
        path.write_text(json.dumps([{"ip": "192.0.2.7", "name": "Original"}]))
        manager = self.start()
        old, = manager.ordered_devices()
        for ip in (old.ip, "192.0.2.9"):
            found = GoveeDevice(ip=ip, sku="H6870", device_id="AA:01")
            with patch("govee_h6870.engine.builtin_drivers.discover", return_value=[found]):
                manager.run_discovery()
        self.assertTrue(old.reachable)
        self.assertEqual(self.client.get_status.call_count, 2)
        restored, = self.start().ordered_devices()
        self.assertEqual((restored.id, restored.ip, restored.name), (old.id, "192.0.2.9", "Original"))
        self.assertEqual(read_inventory(self.directory).devices[0]["hardware_id"], "AA:01")

    def test_missing_replies_and_recovery_preserve_last_observation(self):
        self.client.get_status.return_value = None
        dev = self.manager._add_device("192.0.2.7")
        self.assertFalse(dev.reachable)
        self.assertIsNone(dev.last_seen)
        self.assertEqual(dev.reported_state, {})
        self.client.get_status.return_value = {"onOff": 0, "brightness": 67}
        dev.poll_status_once()
        seen = dev.last_seen
        self.assertTrue(dev.reachable)
        dev.apply_command({"brightness": 82})
        self.assertEqual(dev.reported_state, {"on": False, "brightness": 67})
        self.client.get_status.return_value = None
        for _ in range(2):
            dev.poll_status_once()
            self.assertTrue(dev.reachable)
        dev.poll_status_once()
        self.assertFalse(dev.reachable)
        self.assertEqual(dev.last_seen, seen)
        self.client.get_status.return_value = {"onOff": 1, "brightness": 82}
        dev.poll_status_once()
        self.assertTrue(dev.reachable)
        self.assertEqual(dev.reported_state, {"on": True, "brightness": 82})

    def test_readback_during_scene_preserves_owner_and_ignores_invalid_status(self):
        dev = self.manager._add_device("192.0.2.7")
        scene = dev.apply_command({"scene": "Classic Christmas"})["effect"]
        self.client.get_status.return_value = {"onOff": 1, "colorTemInKelvin": 3000}
        dev.poll_status_once()
        self.assertEqual((dev.mode, dev.effect), ("scene", scene))
        last = dev.reported_state
        self.client.get_status.return_value = {"onOff": 1, "brightness": "invalid"}
        dev.poll_status_once()
        self.assertEqual(dev.reported_state, last)

    def test_idle_poll_refreshes_timestamp_without_event(self):
        dev = self.manager._add_device("192.0.2.7")
        dev._readback.last_seen = "previous reply"
        with patch.object(dev, "_on_change") as notify:
            dev.poll_status_once()
            self.assertNotEqual(dev.last_seen, "previous reply")
            notify.assert_not_called()
            self.client.get_status.return_value = None
            for _ in range(3):
                dev.poll_status_once(after_command=True)
            self.assertTrue(dev.reachable)
            notify.assert_not_called()

    def test_external_power_off_requires_stream_rearm(self):
        dev = self.manager._add_device("192.0.2.7")
        dev.mode = "stream"
        dev._output.ensure_stream(dev.brightness)
        self.client.razer_arm.reset_mock()
        self.client.get_status.return_value = {"onOff": 0}
        dev.poll_status_once()
        dev.apply_command({"on": True})
        self.client.razer_arm.assert_called_once_with(True)

    def test_superseded_poll_skips_io_after_waiting_for_the_reply_port(self):
        dev = self.manager._add_device("192.0.2.7")
        self.client.reset_mock()
        for after_command, address_changed in ((False, False), (True, False), (False, True)):
            with (
                self.subTest(after_command=after_command, address_changed=address_changed),
                patch.object(dev, "_readback_lock") as port,
                patch.object(dev, "_on_change") as changed,
            ):
                # A write completes while this reader waits for another strand.
                port.__enter__.side_effect = lambda: dev.apply_command({"brightness": 40})
                dev.poll_status_once(after_command=after_command, address_changed=address_changed)
                self.client.get_status.assert_not_called()
                self.assertEqual(changed.call_count, 1 + int(address_changed))
                self.assertEqual(dev._readback.missed_polls, 0)

    def test_scheduled_reply_superseded_by_partial_write_does_not_change_health(self):
        dev = self.manager._add_device("192.0.2.7")
        previous = dev.reported_state
        self.client.set_color.side_effect = OSError("color failed")

        def overlapping_write(**kwargs):
            with self.assertRaises(OSError):
                dev.apply_command({"brightness": 21, "rgb": [1, 2, 3]})
            return reply

        self.client.get_status.side_effect = overlapping_write
        with patch("govee_h6870._h6870_output.time.sleep"), patch.object(dev, "_on_change") as changed:
            for reply in (None, {"onOff": 0}):
                changed.reset_mock()
                dev.poll_status_once(address_changed=True)
                self.assertEqual(changed.call_count, 2)
                self.assertEqual(dev.brightness, 21)
                self.assertEqual(dev._readback.missed_polls, 0)
                self.assertIs(dev.reported_state, previous)

    def test_readbacks_follow_fields_in_the_burst_and_forget_completed_edits(self):
        dev = self.manager._add_device("192.0.2.7")
        with patch("govee_h6870._h6870_output.time.sleep"):
            dev.apply_command({"rgb": [20, 40, 60]})
            dev.apply_command({"brightness": 51})
        self.client.get_status.return_value = {"onOff": 1, "brightness": 51, "colorTemInKelvin": 3500}
        self.assertIs(dev.poll_status_once(after_command=True), False)
        self.assertIs(dev.poll_status_once(after_command=True, final_attempt=True), False)
        # The external white setting is unrelated to the new brightness edit.
        dev.apply_command({"brightness": 51})
        self.assertIs(dev.poll_status_once(after_command=True), True)
        self.assertEqual(dev.reported_state["kelvin"], 3500)

    def test_confirmed_white_after_early_off_reply_keeps_next_rgb_edit_fast(self):
        # Replay the H6870's two wake-up replies before the next display edit.
        self.client.get_status.return_value = {"onOff": 0}
        dev = self.manager._add_device("192.0.2.7")
        with patch("govee_h6870._h6870_output.time") as clock:
            clock.monotonic.return_value = 0.0
            dev.apply_command({"kelvin": 3200, "brightness": 16})
            clock.sleep.assert_called_once_with(0.45)
            self.client.set_color.assert_called_once_with(0, 0, 0, kelvin=3200)
            clock.monotonic.return_value = 0.66
            self.client.get_status.return_value = {"onOff": 0, "brightness": 16}
            self.assertIs(dev.poll_status_once(after_command=True), False)
            self.assertFalse(dev.reported_state["on"])
            clock.monotonic.return_value = 1.04
            self.client.get_status.return_value = {"onOff": 1, "brightness": 16, "colorTemInKelvin": 3200}
            self.assertIs(dev.poll_status_once(after_command=True), True)
            self.assertTrue(dev.reported_state["on"])
            clock.sleep.reset_mock()
            self.client.reset_mock()
            clock.monotonic.return_value = 1.2
            dev.apply_command({"rgb": [55, 90, 105], "brightness": 20})
            clock.sleep.assert_called_once_with(0.03)
            self.client.set_power.assert_called_once_with(True)
            self.client.set_brightness.assert_called_once_with(20)
            self.client.set_color.assert_called_once_with(55, 90, 105, kelvin=0)
            self.client.get_status.assert_not_called()

    def test_stream_checks_power_and_brightness_and_mapper_skips_reads(self):
        dev = self.manager._add_device("192.0.2.7")
        with patch.object(dev, "_start_stream"):
            dev.apply_command({"effect": "3D: Rings"})
        for power, brightness, match in ((0, 67, False), (1, 70, False), (1, 67, True)):
            self.client.get_status.return_value = {"onOff": power, "brightness": brightness, "colorTemInKelvin": 3000}
            self.assertIs(dev.poll_status_once(after_command=True), match)
        dev.mode = "mapper"
        self.client.reset_mock()
        self.assertIsNone(dev.poll_status_once(after_command=True))
        self.client.get_status.assert_not_called()

    def test_scene_replay_and_missing_preset_restore_request_readbacks(self):
        dev = self.manager._add_device("192.0.2.7")
        scene = next(item for item in self.manager.catalog.scenes if item["customizable"])
        with patch.object(self.manager, "request_readback") as read, patch("govee_h6870._h6870_output.time.sleep"):
            dev.apply_command({"scene": scene["label"]})
            read.reset_mock()
            dev.apply_command({"speed": 70})
            read.assert_called_once_with(dev)
            read.reset_mock()
            dev._restore_saved_state({"mode": "stream", "on": True, "effect": "Removed"})
            read.assert_called_once_with(dev)

    def test_command_confirmation_compares_only_observable_fields_for_the_mode(self):
        dev = self.manager._add_device("192.0.2.7")

        def confirm(**data):
            self.client.get_status.return_value = data
            return dev.poll_status_once(after_command=True)

        with patch("govee_h6870._h6870_output.time.sleep"):
            dev.apply_command({"kelvin": 3200, "brightness": 16})
            self.assertIs(confirm(onOff=0, brightness=16), False)
            self.assertIs(confirm(onOff=1, brightness=16, colorTemInKelvin=0), False)
            self.assertIs(confirm(onOff=1, brightness=18, colorTemInKelvin=3200), False)
            self.assertIs(confirm(onOff=1, colorTemInKelvin=3200, color=dict(r=0, g=0, b=0)), True)
            self.assertIs(confirm(onOff=1), True)
            dev.apply_command({"scene": "Classic Christmas"})
            self.assertIs(confirm(onOff=1, colorTemInKelvin=4000), True)
            dev.apply_command({"on": False})
            self.assertIs(confirm(onOff=1), False)
            self.assertIs(confirm(onOff=0, brightness=99), True)
            self.assertIs(confirm(onOff=0, brightness="invalid"), False)
            self.assertEqual(dev.reported_state, {"on": False, "brightness": 99})

    def test_corrupt_inventory_error_names_file(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = self.directory / "devices.json"
        for invalid in ("{", "{}"):
            path.write_text(invalid)
            with self.assertRaises(ValueError) as error:
                self.start()
            self.assertIn(str(path), str(error.exception))
