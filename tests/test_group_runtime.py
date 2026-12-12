"""Group preferences, runtime activity and worker lifecycle across inventory edits."""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from govee_h6870.effects.audio import AudioState
from govee_h6870.engine.device_manager import DeviceManager


class TestGroupRuntime(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.folder / "groups.json"
        clients = self.enterContext(patch("govee_h6870.engine.device_manager.GoveeLanClient"))
        self.enterContext(patch("govee_h6870.engine.device_manager.time.sleep"))
        self.clients = []

        def new_client(*args, **kwargs):
            client = Mock()
            client.get_status.return_value = {"onOff": 1}
            self.clients.append(client)
            return client

        clients.side_effect = new_client
        self.manager = self.start()
        self.left, self.right = [self.manager._add_device(f"192.0.2.{i}") for i in (1, 2)]
        self.ids = [self.left.id, self.right.id]
        self.gid = self.manager.create_group(name="pair", member_ids=self.ids)["id"]
        self.group = self.manager.groups[self.gid]

    def start(self):
        manager = DeviceManager({"auto_discover": False}, self.folder)
        self.addCleanup(manager.close_all)
        manager.initialize_devices()
        return manager

    def test_restart_during_stream_keeps_white_setting_and_preferences_without_replaying(self):
        self.group.apply_command({"kelvin": 3200, "brightness": 48})
        self.group.apply_command({"effect": "3D: Rings", "speed": 77})
        self.group.apply_command({"stream_fps": 25})
        self.assertEqual(self.group.mode, "stream")
        self.manager.close_all()
        restored = self.start().groups[self.gid]
        self.assertEqual((restored.mode, restored.effect, restored.kelvin), ("white", "", 3200))
        self.assertEqual((restored.speed, restored.stream_fps, restored.brightness), (77, 25, 48))
        self.assertIsNone(restored._stream_thread)
        for client in self.clients[-2:]:
            client.set_power.assert_not_called()
            client.razer_colors.assert_not_called()

    def test_stop_after_restarting_in_scene_restores_previous_white(self):
        self.group.apply_command({"kelvin": 4100})
        self.group.apply_command({"scene": "Classic Christmas"})
        self.manager.close_all()
        restored = self.start().groups[self.gid]
        self.assertEqual(restored.mode, "scene")
        restored.apply_command({"stop_effect": True})
        self.assertEqual((restored.mode, restored.kelvin), ("white", 4100))
        for client in self.clients[-2:]:
            client.set_color.assert_called_with(0, 0, 0, kelvin=4100)

    def test_music_and_speech_publish_without_saving_transient_state(self):
        with patch.object(self.manager, "_save_groups", wraps=self.manager._save_groups) as save:
            with patch.object(self.manager, "broadcast") as publish:
                self.group.arm_speech("santa")
                self.manager.push_music_audio_groups(AudioState(playing=True), "sendspin", time.monotonic())
                self.assertTrue(any(args[0] == "group_update" for args, _ in publish.call_args_list))
            self.assertEqual(self.group.mode, "music")
            save.assert_not_called()
            self.group.apply_command({"speed": 80})
            state = json.loads(self.file.read_text())[0]["state"]
            self.assertEqual((state["on"], state["mode"], state["effect"]), (False, "off", ""))
            self.assertEqual(state["speed"], 80)
            self.manager.release_source("sendspin")
            save.assert_called_once()

    def test_legacy_activity_and_bad_settings_do_not_block_later_groups(self):
        row = json.loads(self.file.read_text())[0]
        rows = [{**row, "id": mode, "state": {"on": True, "mode": mode, "effect": "stale", "speed": 65}}
                for mode in ("stream", "music", "mapper", "ddp", "designer", "unknown")]
        rows += [
            {**row, "id": "malformed", "member_ids": 123},
            {**row, "id": "bad", "state": {"brightness": "bad", "rgb": [1, None, 3], "custom_colors": 1,
                                            "stream_fps": float("inf"), "speed": 70}},
            {**row, "id": "last", "state": {"on": True, "mode": "color", "rgb": [4, 5, 6]}},
        ]
        self.file.write_text(json.dumps(rows))
        groups = self.start().groups
        for entry in rows[:6]:
            current = groups[entry["id"]]
            self.assertEqual((current.on, current.mode, current.effect, current.speed), (False, "off", "", 65))
        self.assertEqual((groups["bad"].brightness, groups["bad"].stream_fps, groups["bad"].speed), (100, 30, 70))
        self.assertEqual(groups["last"].rgb, [4, 5, 6])

    def test_brightness_preserves_worker_and_removal_rebuilds_only_for_remaining_members(self):
        self.group.update_config(offsets={mid: [1, 2, 3] for mid in self.ids})
        wrote = threading.Event()
        self.clients[1].razer_colors.side_effect = lambda *_: wrote.set()
        self.group.apply_command({"effect": "3D: Rings"})
        self.assertTrue(wrote.wait(2))
        original = self.group._stream_thread
        self.group.apply_command({"on": True, "brightness": 51})
        self.assertIs(self.group._stream_thread, original)
        self.manager.remove_device(self.left.id)
        self.assertFalse(original.is_alive())
        self.assertEqual(self.group.member_ids, [self.right.id])
        self.assertEqual(list(self.group.offsets), [self.right.id])
        self.assertEqual(self.group.mode, "stream")
        self.assertTrue(self.group._stream_thread.is_alive())
        self.manager.remove_device(self.right.id)
        self.assertTrue(self.group._closed)
        self.assertEqual(self.manager.list_groups(), [])
        self.assertEqual(json.loads(self.file.read_text()), [])
