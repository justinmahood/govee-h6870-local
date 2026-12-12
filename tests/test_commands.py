"""The same light command must be safe for both strands and groups."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine.device_manager import DeviceManager
from govee_h6870.engine.groups import GroupCommandError


class TestCommands(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("govee_h6870.engine.device_manager.time.sleep"))
        clients = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        self.clients = [Mock(), Mock()]
        for client in self.clients:
            client.get_status.return_value = {"onOff": 1}
        clients.side_effect = self.clients
        self.manager = DeviceManager({}, self.folder)
        self.addCleanup(self.manager.close_all)
        self.left, self.right = [self.manager._add_device(f"192.0.2.{i}") for i in (1, 2)]
        pair = self.manager.create_group(name="pair", member_ids=[self.left.id, self.right.id])
        self.group = self.manager.groups[pair["id"]]

    def assert_rejected(self, cmd):
        def saved():
            return {p.name: p.read_bytes() for p in self.folder.glob("*.json")}

        for target in (self.left, self.group):
            with self.subTest(target=target.id, cmd=cmd):
                for client in self.clients:
                    client.reset_mock()
                before = target.to_dict()
                files = saved()
                with patch.object(self.manager, "broadcast") as publish:
                    with self.assertRaises(ValueError):
                        target.apply_command(cmd)
                    publish.assert_not_called()
                for client in self.clients:
                    self.assertEqual(client.mock_calls, [])
                self.assertEqual(saved(), files)
                self.assertEqual(target.to_dict(), before)

    def test_invalid_effect_cannot_write_brightness_or_preferences(self):
        self.assert_rejected({"brightness": 14, "sync_source": "off", "front_yaw_deg": 90,
                              "speed": 2, "stream_fps": 20, "effect": "no such effect"})

    def test_reject_malformed_fields_before_any_action(self):
        for bad in ({"rgb": [0, 1]}, {"rgb": [256, -1, 2]}, {"custom_colors": ["#0000ff", "bad"]},
                    {"kelvin": None}, {"music_sensitivity": float("inf")}, {"speed": True},
                    {"stream_fps": []}, {"music_smoothing": {}}, {"sync_source": "bad"},
                    {"music_visualizer": "bad"}, {"palette": []}, {"palette": "bad"},
                    {"on": "false"}, {"scene": {}}, {"effect": True}, {"stop_effect": "false"},
                    {"kelvin": 3200, "rgb": [0, 0, 0]}, {"scene": "Classic Christmas", "stop_effect": True},
                    {"effect": "3D: Rings", "scene": "Classic Christmas"}, {"brightnes": 55}, {"on": False, "effect": "no such effect"}):
            self.assert_rejected({"brightness": 14, **bad})
        for invalid in (None, [], "on"):
            self.assert_rejected(invalid)

    def test_normalization_preserves_input_and_limits(self):
        for target in (self.left, self.group):
            cmd = {"custom_colors": ["#FF100a", (1, 2, 3)], "sync_source": " OFF ",
                   "brightness": "110", "speed": -1, "music_smoothing": 99, "music_sensitivity": 2}
            target.apply_command(cmd)
            self.assertEqual(target.custom_colors, [[255, 16, 10], [1, 2, 3]])
            self.assertEqual(cmd["custom_colors"][0], "#FF100a")
            self.assertEqual(target.sync_source, "off")
            self.assertEqual((target.brightness, target.speed), (100, 0))
            self.assertEqual((target.music_smoothing, target.music_sensitivity), (95, 10))

    def test_stop_effect_restores_last_white_or_explicit_color(self):
        for target in (self.left, self.group):
            target.apply_command({"kelvin": 3300})
            target.apply_command({"effect": "Classic Christmas"})
            self.assertEqual(target.mode, "scene")
            target.apply_command({"effect": "Off"})
            self.assertEqual(target.mode, "white")
            self.assertEqual(self.left.mode, "white")
            self.clients[0].set_color.assert_called_with(0, 0, 0, kelvin=3300)
            target.apply_command({"stop_effect": True, "rgb": [22, 33, 44]})
            self.assertEqual(target.mode, "color")
            self.clients[0].set_color.assert_called_with(22, 33, 44, kelvin=0)

    def test_explicit_scene_and_stream_preset_with_same_label(self):
        scene = self.manager.catalog.find("Classic Christmas")
        preset = self.manager.preset_store.save({
            "name": scene["label"], "category": "stream",
            "layers": [{"generator": "helix", "params": {}}],
        })
        for target in (self.left, self.group):
            with patch.object(target, "_start_stream") as start:
                target.apply_command({"effect": preset.id})
                start.assert_called_once_with(preset.name)
                target.apply_command({"scene": scene["label"]})
                self.assertEqual(target.mode, "scene")
                self.assertEqual(self.left.mode, "scene")

    def test_legacy_source_flags_and_explicit_sync_source(self):
        for target in (self.left, self.group):
            target.apply_command({"ddp_enabled": True})
            self.assertEqual(target.sync_source, "wled_ddp")
            target.apply_command({"music_sync_enabled": True, "ddp_enabled": False})
            self.assertEqual(target.sync_source, "sendspin")
            target.apply_command({"ddp_enabled": True, "sync_source": "off"})
            self.assertEqual(target.sync_source, "off")

    def test_group_reports_partial_write_and_retries_only_on_next_request(self):
        self.clients[0].set_brightness.side_effect = OSError("no route")
        original = self.left.brightness
        with self.assertRaises(GroupCommandError) as caught:
            self.group.apply_command({"brightness": 44, "kelvin": 3300})
        self.assertEqual(caught.exception.members, {
            "succeeded": [self.right.id], "failed": [self.left.id], "skipped": [],
        })
        self.assertEqual(self.left.brightness, original)
        self.assertEqual(self.right.brightness, 44)
        self.clients[0].set_brightness.assert_called_once_with(44)
        self.clients[1].set_color.assert_called_once_with(0, 0, 0, kelvin=3300)
        self.assertEqual((self.group.mode, self.group.kelvin), ("white", 3300))
        self.clients[0].set_brightness.side_effect = None
        self.group.apply_command({"brightness": 47})
        self.assertEqual((self.left.brightness, self.right.brightness), (47, 47))

    def test_group_all_failed_cannot_launch_worker_or_replace_solid(self):
        self.group.apply_command({"kelvin": 3200, "brightness": 41})
        for client in self.clients:
            client.set_brightness.side_effect = OSError("disconnected")
        with self.assertRaises(GroupCommandError) as caught:
            self.group.apply_command({"effect": "3D: Rings", "brightness": 55})
        self.assertEqual(caught.exception.members["failed"], [self.left.id, self.right.id])
        self.assertEqual((self.group.mode, self.group.brightness), ("white", 41))
        self.assertIsNone(self.group._stream_thread)

    def test_group_skipped_closed_or_missing_members(self):
        self.left.close()
        self.group.member_ids.append("missing")
        with self.assertRaises(GroupCommandError) as caught:
            self.group.apply_command({"on": False})
        self.assertEqual(caught.exception.members, {
            "succeeded": [self.right.id], "failed": [], "skipped": [self.left.id, "missing"],
        })
        self.clients[0].set_power.assert_not_called()
        self.clients[1].set_power.assert_called_once_with(False)

    def test_failed_scene_replacement_retires_old_worker_and_preserves_manual_mode(self):
        self.group.apply_command({"kelvin": 3200})
        self.group.apply_command({"effect": "3D: Rings"})
        worker = self.group._stream_thread
        self.assertTrue(worker.is_alive())
        for client in self.clients:
            client.send_pt_real.side_effect = OSError("scene upload failed")
        with self.assertRaises(GroupCommandError):
            self.group.apply_command({"scene": "Classic Christmas"})
        self.assertFalse(worker.is_alive())
        self.assertEqual((self.group.mode, self.group.kelvin, self.group.effect), ("white", 3200, ""))
        self.assertEqual(self.group.to_storage_dict()["state"]["mode"], "white")
