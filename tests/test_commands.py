"""The same light command must be safe for both strands and groups."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from govee_h6870.engine.device_manager import DeviceManager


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
                    {"brightness": 50.5}, {"brightness": float("nan")}, {"rgb": [1.5, 2, 3]},
                    {"rgb": [True, 2, 3]}, {"ddp_enabled": 1}, {"music_sync_enabled": 0},
                    {"scene": "Classic Christmas", "kelvin": 3000}, {"effect": "3D: Rings", "rgb": [1, 2, 3]},
                    {"scene": "3D: Rings"}, {"front_yaw_deg": None}, {"front_yaw_deg": "bad"}, {"front_yaw_deg": {}},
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
            target.apply_command({"stop_effect": True, "kelvin": 3500})
            self.assertEqual(target.mode, "white")
            self.clients[0].set_color.assert_called_with(0, 0, 0, kelvin=3500)

    def test_explicit_scene_and_stream_preset_with_same_label(self):
        scene = self.manager.catalog.find("Classic Christmas")
        preset = self.manager.preset_store.save({
            "name": scene["label"], "category": "stream",
            "layers": [{"generator": "helix", "params": {}}],
        })
        for target in (self.left, self.group):
            with patch.object(target, "_start_stream") as start:
                target.apply_command({"effect": preset.id})
                start.assert_called_once_with(preset.name, preset=preset)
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

    def test_explicit_scene_and_palette_limits_before_mutation(self):
        preset = self.manager.preset_store.save({"name": "Glow Test", "layers": [{"generator": "helix"}]})
        self.assert_rejected({"scene": preset.name, "brightness": 14})
        for count in (16, 256):
            self.assert_rejected({"scene": "Christmas Stripe B", "custom_colors": ["#ff0000"] * count,
                                  "brightness": 14})
        self.group.apply_command({"custom_colors": ["#ff0000"] * 15})
        self.assertEqual(len(self.group.custom_colors), 15)

    def test_rejection_preserves_running_worker_and_group_leases(self):
        import threading

        for target in (self.left, self.group):
            wrote = threading.Event()
            self.clients[0].razer_colors.side_effect = lambda *_: wrote.set()
            target.apply_command({"effect": "3D: Rings"})
            self.assertTrue(wrote.wait(2))
            worker = target._stream_thread
            with self.assertRaises(ValueError):
                target.apply_command({"on": False, "scene": "3D: Rings", "brightness": 1})
            self.assertTrue(worker.is_alive())
            self.assertIs(target._stream_thread, worker)
            if target is self.group:
                self.assertTrue(self.left.has_lease(self.group._source_id()))
            target.apply_command({"stop_effect": True})

    def test_preset_removed_during_dispatch_uses_validated_snapshot(self):
        store = self.manager.preset_store
        for target in (self.left, self.group):
            preset = store.save({"name": "Cached Glow", "category": "stream", "layers": [{"generator": "helix"}]})
            self.clients[0].set_brightness.side_effect = lambda _: store.delete(preset.id)
            target.apply_command({"effect": preset.name, "brightness": 42})
            self.assertIsNone(store.get(preset.id))
            self.assertTrue(target._stream_thread.is_alive())
            self.clients[0].set_brightness.side_effect = None
            target.apply_command({"stop_effect": True})
