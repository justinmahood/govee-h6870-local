"""The same light command must be safe for both strands and displays."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from wavefront.devices import DeviceCapabilities
from wavefront.engine.animations import EffectStyle
from wavefront.engine.device_manager import DeviceManager
from wavefront.engine import DisplayCommandError


class TestCommands(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("wavefront._h6870_output.time.sleep"))
        clients = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        self.clients = [Mock(), Mock()]
        for client in self.clients:
            client.get_status.return_value = {"onOff": 1}
        clients.side_effect = self.clients
        self.manager = DeviceManager({}, self.folder)
        self.addCleanup(self.manager.close_all)
        self.left, self.right = [self.manager._add_device(f"192.0.2.{i}") for i in (1, 2)]
        pair = self.manager.register_display(name="pair", member_ids=[self.left.id, self.right.id])
        self.display = pair

    def assert_rejected(self, cmd):
        def saved():
            return {p.name: p.read_bytes() for p in self.folder.glob("*.json")}

        for target in (self.left, self.display):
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

    def test_snapshots_describe_logical_pixels_and_raw_calibration_addresses(self):
        expected = {"pixel_count": 250, "calibration_pixel_count": 243, "kelvin_range": [2000, 9000],
                    "onboard_scenes": True, "status_readback": True}
        self.assertEqual(self.left.to_dict()["capabilities"], expected)
        self.assertEqual(self.display.to_dict()["capabilities"],
                         {**expected, "pixel_count": 500, "calibration_pixel_count": 486})
        self.left.to_dict()["capabilities"]["kelvin_range"].clear()
        self.assertEqual(self.left.to_dict()["capabilities"], expected)

    def test_unsupported_commands_cannot_change_a_device_or_any_display_member(self):
        restricted = DeviceCapabilities(pixel_count=250)
        with patch.object(self.left._output, "capabilities", restricted):
            for target in (self.left, self.display):
                snapshot = target.to_dict()
                self.assertEqual(snapshot["effects"], snapshot["stream_effects"])
                self.assertEqual(snapshot["capabilities"]["calibration_pixel_count"], 0)
                self.assertIsNone(snapshot["capabilities"]["kelvin_range"])
            for command in ({"scene": "Classic Christmas"}, {"effect": "Classic Christmas"}, {"kelvin": 3000}):
                self.assert_rejected({"speed": 90, "brightness": 20, **command})
            for target in (self.left, self.display):
                with self.assertRaisesRegex(ValueError, "calibration"):
                    target.mapper_show_pattern("all", arm=True)
                with self.assertRaisesRegex(ValueError, "calibration"):
                    target.mapper_show_colors([], arm=True)
            self.left.poll_status_once()
            self.assertIsNone(self.left._owner)
            for client in self.clients:
                self.assertEqual(client.mock_calls, [])
            self.display.apply_command({"effect": "Off"})
            self.assertEqual(self.left.mode, "color")

    def test_white_temperature_uses_the_intersection_before_dispatch(self):
        with patch.object(self.left._output, "capabilities", DeviceCapabilities(250, kelvin_range=(1800, 5000))):
            self.assertEqual(self.display.to_dict()["capabilities"]["kelvin_range"], [2000, 5000])
            self.left.apply_command({"kelvin": 1000})
            self.assertEqual(self.left.kelvin, 1800)
            for kelvin, expected in [(1000, 2000), (9500, 5000)]:
                self.display.apply_command({"kelvin": kelvin})
                self.assertEqual(self.display.kelvin, expected)
                for client in self.clients:
                    client.set_color.assert_called_with(0, 0, 0, kelvin=expected)

    def test_saved_white_uses_one_supported_color_after_membership_changes(self):
        for left_range, right_range, expected in (
            ((2000, 9000), None, None),
            ((2000, 3000), (3200, 5000), None),
            ((2000, 9000), (1800, 5000), 5000),
        ):
            for cmd in ({"stop_effect": True}, {"effect": "Off"}, {"scene": None}, {"on": True}):
                with self.subTest(ranges=(left_range, right_range), cmd=cmd):
                    self.display.update_config(member_ids=[self.left.id])
                    self.display.apply_command({"rgb": [1, 2, 3]})
                    self.display.apply_command({"kelvin": 7000})
                    self.display.apply_command({"on": False} if "on" in cmd else {"scene": "Classic Christmas"})
                    with (
                        patch.object(self.left._output, "capabilities", DeviceCapabilities(250, kelvin_range=left_range)),
                        patch.object(self.right._output, "capabilities", DeviceCapabilities(250, kelvin_range=right_range)),
                    ):
                        self.display.update_config(member_ids=[self.left.id, self.right.id])
                        for client in self.clients:
                            client.reset_mock()
                        self.display.apply_command(cmd)
                        if "on" not in cmd:
                            # A changed binding never transfers scene Stop to new members.
                            self.clients[1].set_color.assert_not_called()
                            self.assertEqual(self.left.mode, "scene")
                            continue
                        mode = "white" if expected else "color"
                        for target in (self.display, self.left, self.right):
                            self.assertEqual((target.mode, target.effect), (mode, ""))
                            if expected:
                                self.assertEqual(target.kelvin, expected)
                            else:
                                self.assertEqual(target.rgb, [1, 2, 3])
                        for client in self.clients:
                            if expected:
                                client.set_color.assert_called_once_with(0, 0, 0, kelvin=expected)
                            else:
                                client.set_color.assert_called_once_with(1, 2, 3, kelvin=0)
                        self.assertEqual(self.display.to_storage_dict()["state"]["mode"], mode)

    def test_removing_running_preset_restores_each_member_after_adding_rgb_only_member(self):
        self.display.update_config(member_ids=[self.left.id])
        self.display.apply_command({"kelvin": 7000})
        store = self.manager.preset_store
        preset = store.save({"name": "Glow", "category": "stream", "layers": [{"generator": "helix"}]})
        self.display.apply_command({"effect": preset.name})
        with patch.object(self.right._output, "capabilities", DeviceCapabilities(250)):
            wrote = threading.Event()
            self.clients[1].razer_colors.side_effect = lambda *_: wrote.set()
            self.display.update_config(member_ids=[self.left.id, self.right.id])
            self.assertIsNone(self.display._stream_thread)
            self.assertFalse(wrote.is_set())
            self.clients[1].set_brightness.assert_not_called()
            self.display.apply_command({"effect": preset.name})
            self.assertTrue(wrote.wait(2))
            store.delete(preset.id)
            self.manager.on_preset_deleted(preset.name)
            self.assertIsNone(self.display._stream_thread)
            self.assertEqual((self.display.mode, self.display.effect), ("color", ""))
            self.assertEqual((self.left.mode, self.left.kelvin), ("white", 7000))
            self.assertEqual(self.right.mode, "color")
            self.clients[0].set_color.assert_called_with(0, 0, 0, kelvin=7000)
            self.clients[1].set_color.assert_called_with(*self.right.rgb, kelvin=0)

    def test_disjoint_white_is_rejected_before_any_display_write(self):
        with (
            patch.object(self.left._output, "capabilities", DeviceCapabilities(250, kelvin_range=(2000, 3000))),
            patch.object(self.right._output, "capabilities", DeviceCapabilities(250, kelvin_range=(3200, 5000))),
        ):
            before = self.display.to_dict()
            self.assertIsNone(before["capabilities"]["kelvin_range"])
            with self.assertRaisesRegex(ValueError, "white temperature"):
                self.display.apply_command({"kelvin": 3000, "brightness": 32})
            self.assertEqual(self.display.to_dict(), before)
            for client in self.clients:
                client.set_brightness.assert_not_called()
                client.set_color.assert_not_called()

    def test_unsupported_scene_refresh_saves_preferences_without_uploads(self):
        self.display.apply_command({"scene": "Christmas Stripe B"})
        for client in self.clients:
            client.reset_mock()
        with patch.object(self.left._output, "capabilities", DeviceCapabilities(250)):
            for target in (self.display, self.left):
                target.apply_command({"speed": 75})
                target.apply_command({"palette": "Aurora"})
                target.apply_command({"custom_colors": ["#112233"]})
                self.assertEqual((target.speed, target.palette, target.custom_colors), (75, "Aurora", [[17, 34, 51]]))
            for client in self.clients:
                self.assertEqual(client.mock_calls, [])

    def test_missing_members_report_skips_and_no_capabilities(self):
        self.display.apply_command({"kelvin": 4100})
        self.display.apply_command({"on": False})
        self.display.commit_edit(self.display.plan_edit(["gone1", "gone2"]))
        before = self.display.to_dict()
        self.assertIsNone(before["capabilities"])
        self.assertEqual(self.display.to_storage_dict()["state"]["last_solid_mode"], "white")
        with self.assertRaisesRegex(ValueError, "integer for kelvin"):
            self.display.apply_command({"kelvin": "invalid"})
        self.assertEqual(self.display.apply_command({"stop_effect": True}), before)
        for cmd in ({"kelvin": 3100}, {"scene": "Classic Christmas"}, {"on": True}):
            with self.subTest(cmd=cmd):
                with self.assertRaises(DisplayCommandError) as error:
                    self.display.apply_command(cmd)
                self.assertEqual(error.exception.members, {
                    "skipped": ["gone1", "gone2"], "failed": [], "succeeded": [],
                })
                self.assertEqual(self.display.to_dict(), before)

    def test_missing_scene_members_keep_preferences_without_attempting_an_upload(self):
        scene = next(item for item in self.manager.catalog.scenes if item["customizable"])
        self.display.apply_command({"scene": scene["label"]})
        self.display.commit_edit(self.display.plan_edit(["gone"]))
        with patch.object(self.display, "_dispatch_command") as dispatch:
            self.display.apply_command({"speed": 72})
            self.display.apply_command({"palette": "Aurora"})
            dispatch.assert_not_called()
        state = self.display.to_storage_dict()["state"]
        self.assertEqual((state["mode"], state["effect"]), ("scene", scene["label"]))
        self.assertEqual((state["speed"], state["palette"]), (72, "Aurora"))

    def test_single_strand_restores_only_supported_modes(self):
        dev, client = self.left, self.clients[0]
        dev.apply_command({"kelvin": 7000})
        dev.apply_command({"on": False})
        with patch.object(dev._output, "capabilities", DeviceCapabilities(250, kelvin_range=(1800, 5000))):
            dev.apply_command({"on": True})
            self.assertEqual((dev.mode, dev.kelvin), ("white", 5000))
            client.set_color.assert_called_with(0, 0, 0, kelvin=5000)
        for cmd in ({"kelvin": 7000}, {"scene": "Classic Christmas"}):
            for live in (False, True):
                dev.apply_command(cmd)
                if live:
                    dev.push_external_ddp_frame([(0, 0, 1)] * 250)
                else:
                    dev.apply_command({"on": False})
                client.reset_mock()
                with patch.object(dev._output, "capabilities", DeviceCapabilities(250)):
                    if live:
                        dev.release_realtime_source("ddp")
                    else:
                        dev.apply_command({"on": True})
                    self.assertIsNone(dev._owner)
                    self.assertEqual(dev.mode, "color")
                    client.set_color.assert_called_with(*dev.rgb, kelvin=0)
                    client.send_pt_real.assert_not_called()

    def test_invalid_saved_state_cannot_strand_a_live_owner(self):
        self.left.push_external_ddp_frame([(1, 2, 3)] * 250)
        with patch.object(self.left, "_restore_saved_state", side_effect=ValueError("invalid baseline")):
            with self.assertRaisesRegex(ValueError, "invalid baseline"):
                self.left.release_realtime_source("ddp")
        self.assertIsNone(self.left._owner)
        self.assertFalse(self.left.has_lease("ddp"))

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
        for target in (self.left, self.display):
            cmd = {"custom_colors": ["#FF100a", (1, 2, 3)], "sync_source": " OFF ",
                   "brightness": "110", "speed": -1, "music_smoothing": 99, "music_sensitivity": 2}
            target.apply_command(cmd)
            self.assertEqual(target.custom_colors, [[255, 16, 10], [1, 2, 3]])
            self.assertEqual(cmd["custom_colors"][0], "#FF100a")
            self.assertEqual(target.sync_source, "off")
            self.assertEqual((target.brightness, target.speed), (100, 0))
            self.assertEqual((target.music_smoothing, target.music_sensitivity), (95, 10))

    def test_stop_effect_restores_last_white_or_explicit_color(self):
        for target in (self.left, self.display):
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
        for target in (self.left, self.display):
            with patch.object(target, "_start_stream") as start:
                target.apply_command({"effect": preset.id})
                start.assert_called_once_with(preset.name, preset=preset, style=EffectStyle(),
                                              **({"wake": False} if target is self.display else {}))
                target.apply_command({"scene": scene["label"]})
                self.assertEqual(target.mode, "scene")
                self.assertEqual(self.left.mode, "scene")

    def test_legacy_source_flags_and_explicit_sync_source(self):
        for target in (self.left, self.display):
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
        self.display.apply_command({"custom_colors": ["#ff0000"] * 15})
        self.assertEqual(len(self.display.custom_colors), 15)

    def test_rejection_preserves_running_worker_and_display_leases(self):
        for target in (self.left, self.display):
            wrote = threading.Event()
            self.clients[0].razer_colors.side_effect = lambda *_: wrote.set()
            target.apply_command({"effect": "3D: Rings"})
            self.assertTrue(wrote.wait(2))
            worker = target._stream_thread
            with self.assertRaises(ValueError):
                target.apply_command({"on": False, "scene": "3D: Rings", "brightness": 1})
            self.assertTrue(worker.is_alive())
            self.assertIs(target._stream_thread, worker)
            if target is self.display:
                self.assertTrue(self.left.has_lease(self.display.display_id))
            target.apply_command({"stop_effect": True})

    def test_restricted_device_keeps_streams_and_leases_on_unsupported_commands(self):
        preset = self.manager.preset_store.save({
            "name": "Classic Christmas", "category": "stream", "layers": [{"generator": "helix"}],
        })
        with patch.object(self.left._output, "capabilities", DeviceCapabilities(250)):
            for target in (self.left, self.display):
                for effect in ("3D: Rings", preset.name):
                    with self.subTest(target=target.id, effect=effect):
                        wrote = threading.Event()
                        self.clients[0].razer_colors.side_effect = lambda *_: wrote.set()
                        target.apply_command({"effect": effect})
                        self.assertTrue(wrote.wait(2))
                        worker = target._stream_thread
                        for cmd in ({"kelvin": 3100}, {"scene": preset.name}):
                            with self.assertRaises(ValueError):
                                target.apply_command(cmd)
                        with self.assertRaisesRegex(ValueError, "calibration"):
                            target.mapper_show_pattern("all", arm=True)
                        with self.assertRaisesRegex(ValueError, "calibration"):
                            target.mapper_show_colors([], arm=True)
                        self.assertTrue(worker.is_alive())
                        self.assertIs(target._stream_thread, worker)
                        if target is self.display:
                            self.assertTrue(self.left.has_lease(self.display.display_id))
                        target.apply_command({"stop_effect": True})
        self.clients[0].send_pt_real.assert_not_called()

    def test_preset_removed_during_dispatch_uses_validated_snapshot(self):
        store = self.manager.preset_store
        for target in (self.left, self.display):
            preset = store.save({"name": "Cached Glow", "category": "stream", "layers": [{"generator": "helix"}]})
            self.clients[0].set_brightness.side_effect = lambda _: store.delete(preset.id)
            target.apply_command({"effect": preset.name, "brightness": 42})
            self.assertIsNone(store.get(preset.id))
            self.assertTrue(target._stream_thread.is_alive())
            self.clients[0].set_brightness.side_effect = None
            target.apply_command({"stop_effect": True})

    def test_stop_after_partial_native_scene_does_not_recall_failed_member(self):
        self.left.apply_command({"on": False})
        self.clients[0].set_brightness.side_effect = OSError("offline")
        with self.assertRaises(DisplayCommandError):
            self.display.apply_command({"scene": "Classic Christmas"})
        control = self.display.to_dict()["control"]
        self.assertEqual(control["failed_members"], [self.left.id])
        self.assertEqual(control["actions"], ["stop"])
        self.clients[0].set_brightness.side_effect = None
        for client in self.clients:
            client.reset_mock()
        self.display.apply_command({"stop_effect": True})
        self.assertFalse(self.left.on)
        self.assertEqual(self.clients[0].mock_calls, [])
        self.clients[1].set_color.assert_called_once()
        self.assertEqual(self.display.to_dict()["control"]["mode"], "idle")

    def test_display_reports_partial_write_and_retries_only_on_next_request(self):
        self.clients[0].set_brightness.side_effect = OSError("no route")
        original = self.left.brightness
        with self.assertRaises(DisplayCommandError) as caught:
            self.display.apply_command({"brightness": 44, "kelvin": 3300})
        self.assertEqual(caught.exception.members, {
            "succeeded": [self.right.id], "failed": [self.left.id], "skipped": [],
        })
        self.assertEqual(self.left.brightness, original)
        self.assertEqual(self.right.brightness, 44)
        self.clients[0].set_brightness.assert_called_once_with(44)
        self.clients[1].set_color.assert_called_once_with(0, 0, 0, kelvin=3300)
        self.assertEqual((self.display.mode, self.display.kelvin), ("white", 3300))
        self.clients[0].set_brightness.side_effect = None
        self.display.apply_command({"brightness": 47})
        self.assertEqual((self.left.brightness, self.right.brightness), (47, 47))

    def test_display_all_failed_cannot_launch_worker_or_replace_solid(self):
        self.display.apply_command({"kelvin": 3200, "brightness": 41})
        for client in self.clients:
            client.set_brightness.side_effect = OSError("disconnected")
        with self.assertRaises(DisplayCommandError) as caught:
            self.display.apply_command({"effect": "3D: Rings", "brightness": 55})
        self.assertEqual(caught.exception.members["failed"], [self.left.id, self.right.id])
        self.assertEqual((self.display.mode, self.display.brightness), ("white", 41))
        self.assertIsNone(self.display._stream_thread)

    def test_display_skipped_closed_or_missing_members(self):
        self.left.close()
        self.display.commit_edit(self.display.plan_edit([*self.display.member_ids, "missing"]))
        with self.assertRaises(DisplayCommandError) as caught:
            self.display.apply_command({"on": False})
        self.assertEqual(caught.exception.members, {
            "succeeded": [self.right.id], "failed": [], "skipped": [self.left.id, "missing"],
        })
        self.clients[0].set_power.assert_not_called()
        self.clients[1].set_power.assert_called_once_with(False)

    def test_failed_scene_replacement_retires_old_worker_and_preserves_manual_mode(self):
        self.display.apply_command({"kelvin": 3200})
        self.display.apply_command({"effect": "3D: Rings"})
        worker = self.display._stream_thread
        self.assertTrue(worker.is_alive())
        for client in self.clients:
            client.send_pt_real.side_effect = OSError("scene upload failed")
        with self.assertRaises(DisplayCommandError):
            self.display.apply_command({"scene": "Classic Christmas"})
        self.assertFalse(worker.is_alive())
        self.assertEqual((self.display.mode, self.display.kelvin, self.display.effect), ("white", 3200, ""))
        self.assertEqual(self.display.to_storage_dict()["state"]["mode"], "white")

    def test_failed_solid_scene_or_off_retires_stream_and_publishes_partial_write(self):
        for cmd, method in (({"rgb": [1, 2, 3]}, "set_color"), ({"kelvin": 3000}, "set_color"),
                            ({"scene": "Classic Christmas"}, "send_pt_real"), ({"on": False}, "set_power"),
                            ({"stop_effect": True}, "set_color")):
            with self.subTest(cmd=cmd):
                wrote = threading.Event()
                self.clients[0].razer_colors.side_effect = lambda *_: wrote.set()
                self.left.apply_command({"effect": "3D: Rings"})
                self.assertTrue(wrote.wait(2))
                worker = self.left._stream_thread
                with (
                    patch.object(self.clients[0], method, side_effect=OSError("unreachable")),
                    patch.object(self.manager, "broadcast") as publish,
                    self.assertRaises(OSError),
                ):
                    self.left.apply_command({"brightness": 57, **cmd})
                self.assertFalse(worker.is_alive())
                state = publish.call_args.args[1]["display"]
                self.assertEqual((state["mode"], state["effect"]), ("color", ""))
                self.assertEqual(state["brightness"], 57)

    def test_start_timeout_does_not_publish_unstarted_stream(self):
        self.left.apply_command({"on": False})
        with patch.object(self.left, "_start_stream", side_effect=TimeoutError("stopping")):
            with self.assertRaises(TimeoutError):
                self.left.apply_command({"effect": "3D: Rings"})
            self.assertEqual((self.left.on, self.left.mode, self.left.effect), (False, "off", ""))
            self.left._pre_off_mode, self.left._pre_off_effect = "stream", "3D: Rings"
            self.left.apply_command({"on": True})
            self.assertEqual((self.left.on, self.left.mode, self.left.effect), (True, "color", ""))

    def test_partial_brightness_failure_prevents_stream_start(self):
        wrote = threading.Event()
        self.clients[0].set_brightness.side_effect = OSError("no route")
        self.clients[1].razer_colors.side_effect = lambda *_: wrote.set()
        with (
            self.assertLogs("wavefront.engine.member_commands", level="WARNING") as logs,
            patch.object(self.manager, "broadcast") as publish,
            self.assertRaises(DisplayCommandError) as caught,
        ):
            self.display.apply_command({"effect": "3D: Rings", "brightness": 55})
        self.assertIn("no route", logs.output[0])
        self.assertIn(self.left.id, logs.output[0])
        self.assertEqual(caught.exception.members, {
            "succeeded": [self.right.id], "failed": [self.left.id], "skipped": [],
        })
        self.assertFalse(any(c.args[0] == "live_display_update" and c.args[1]["display"]["mode"] == "stream"
                             for c in publish.call_args_list))
        self.assertFalse(wrote.is_set())
        self.assertIsNone(self.display._stream_thread)

    def test_combined_brightness_and_scene_refresh_dispatches_once_per_member(self):
        scene = next(item for item in self.manager.catalog.scenes if item["customizable"])
        self.display.apply_command({"scene": scene["label"]})
        for fail_both in (False, True):
            for i, client in enumerate(self.clients):
                client.reset_mock()
                client.send_pt_real.side_effect = OSError("no route") if i == 0 or fail_both else None
            with self.assertRaises(DisplayCommandError) as caught:
                self.display.apply_command({"brightness": 45, "speed": 17, "custom_colors": ["#ff0123"]})
            self.assertEqual(caught.exception.members["succeeded"], [] if fail_both else [self.right.id])
            for client in self.clients:
                client.set_brightness.assert_called_once_with(45)
                client.send_pt_real.assert_called_once()

    def test_deleted_preset_cleanup_continues_after_strand_or_display_failure(self):
        store = self.manager.preset_store
        preset = store.save({"name": "Retired", "category": "both", "layers": [{"generator": "helix"}]})
        for dev in (self.left, self.right):
            dev.apply_command({"effect": preset.name, "music_visualizer": preset.name})
        self.clients[0].set_color.side_effect = OSError("no route")
        store.delete(preset.id)
        with self.assertLogs("wavefront.engine.device_manager", level="WARNING"):
            self.manager.on_preset_deleted(preset.name)
        for dev in (self.left, self.right):
            self.assertNotEqual(dev.music_visualizer, preset.name)
            self.assertEqual(dev.mode, "color")
        store.save(preset.to_dict())
        wrote = threading.Event()
        self.clients[0].razer_colors.side_effect = lambda *_: wrote.set()
        self.display.apply_command({"effect": preset.name})
        self.assertTrue(wrote.wait(2))
        store.delete(preset.id)
        with self.assertLogs("wavefront.engine.device_manager", level="WARNING"):
            self.manager.on_preset_deleted(preset.name)
        self.assertEqual(self.display.mode, "color")
        self.assertIsNone(self.display._stream_thread)
