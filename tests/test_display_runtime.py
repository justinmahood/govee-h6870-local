"""Display preferences, runtime activity and worker lifecycle across inventory edits."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from wavefront.engine.inventory import read_inventory
from wavefront.devices import DeviceCapabilities
from wavefront.effects.audio import AudioState, DEFAULT_VISUALIZER
from wavefront.engine.device_manager import DeviceManager
from wavefront.engine.display_definition import DisplayDefinition, OutputMap, _sanitize_offsets
from wavefront.outputs import H6870Output


class TestDisplayRuntime(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        clients = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        self.enterContext(patch("wavefront._h6870_output.time.sleep"))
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
        self.display_id = self.manager.register_display(name="pair", member_ids=self.ids).display_id
        self.display = self.manager.displays[self.display_id]

    def seed_display_preferences(self, rows):
        devices = read_inventory(self.folder).devices
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.folder / "devices.json").write_text(json.dumps(devices))
        (self.folder / "displays.json").write_text(json.dumps({"version": 2, "displays": [], "assemblies": rows}))

    def start(self):
        manager = DeviceManager({"auto_discover": False}, self.folder)
        self.addCleanup(manager.close_all)
        manager.initialize_devices()
        return manager

    def test_restart_during_stream_keeps_white_setting_and_preferences_without_replaying(self):
        self.display.apply_command({"kelvin": 3200, "brightness": 48})
        self.display.apply_command({"speed": 77})
        self.display.apply_command({"effect": "3D: Rings", "speed": 31})
        self.assertEqual(self.display.to_dict()["speed"], 31)
        self.display.apply_command({"stream_fps": 25})
        self.assertEqual(self.display.mode, "stream")
        self.manager.close_all()
        restored = self.start().displays[self.display_id]
        self.assertEqual((restored.mode, restored.effect, restored.kelvin), ("white", "", 3200))
        self.assertEqual((restored.speed, restored.stream_fps, restored.brightness), (77, 25, 48))
        self.assertIsNone(restored._stream_thread)
        for client in self.clients[-2:]:
            client.set_power.assert_not_called()
            client.razer_colors.assert_not_called()

    def test_rgb_only_restart_keeps_saved_temperature_until_members_support_white(self):
        warm = DeviceCapabilities(250, kelvin_range=(1400, 4000))
        with patch.object(H6870Output, "capabilities", warm):
            self.display.apply_command({"kelvin": 1600})
            self.manager.close_all()
        with patch.object(H6870Output, "capabilities", DeviceCapabilities(250)):
            restored = self.start().displays[self.display_id]
            self.assertEqual((restored.mode, restored.kelvin), ("color", 1600))
            with self.assertRaisesRegex(ValueError, "white temperature"):
                restored.apply_command({"kelvin": 1800})
        with patch.object(H6870Output, "capabilities", warm):
            restored.apply_command({"on": True})
            self.assertEqual((restored.mode, restored.kelvin), ("white", 1600))

    def test_saved_kelvin_without_a_shared_range_preserves_valid_preferences_only(self):
        self.manager.close_all()
        cases = [(1600, 1600), (12000, 12000), ("12500", 12500), (9800.0, 9800)]
        cases.extend((value, 2700) for value in (
            0, -500, True, "bad", None, 3200.5, float("inf"), float("nan"), 1e308,
        ))
        rows = [
            {"id": f"{kind}_{i}", "name": kind, "device_ids": members, "arrangement": "stacked",
             "offsets": {}, "state": {"kelvin": value}}
            for kind, members in (("rgb", self.ids), ("empty", ["gone"]))
            for i, (value, _) in enumerate(cases)
        ]
        self.seed_display_preferences(rows)
        with patch.object(H6870Output, "capabilities", DeviceCapabilities(250)):
            displays = {d.id: d for d in self.start().ordered_displays()}
            for kind in ("rgb", "empty"):
                for i, (value, expected) in enumerate(cases):
                    with self.subTest(kind=kind, value=value):
                        display = displays[f"{kind}_{i}"]
                        self.assertEqual(display.kelvin, expected)
                        self.assertEqual(display.to_storage_dict()["state"]["kelvin"], expected)

    def test_reload_uses_registered_members_temperature_limits(self):
        caps = DeviceCapabilities(250, kelvin_range=(1800, 5000))
        with patch.object(H6870Output, "capabilities", caps):
            self.display.apply_command({"kelvin": 1800})
            self.manager.close_all()
            restored = self.start().displays[self.display_id]
            self.assertEqual((restored.mode, restored.kelvin), ("white", 1800))
            for client in self.clients[-2:]:
                client.set_color.assert_not_called()

    def test_calibration_metadata_matches_solver_layout_requirements(self):
        for caps in (DeviceCapabilities(250, 100), DeviceCapabilities(37, 243)):
            with patch.object(self.left._output, "capabilities", caps):
                self.assertEqual(self.display.to_dict()["capabilities"]["calibration_pixel_count"], 0)
                with self.assertRaisesRegex(ValueError, "calibration"):
                    self.display.calibration_members()

    def test_missing_second_member_clears_the_remaining_calibration_layout(self):
        self.display.commit_edit(self.display.plan_edit([self.left.id, "missing"]))
        self.assertEqual(self.display.to_dict()["capabilities"]["calibration_pixel_count"], 0)

    def test_display_definition_is_published_only_after_a_successful_layout_save(self):
        original = self.display.definition
        edit = {"name": "Tree", "member_ids": self.ids[::-1], "arrangement": "side_by_side",
                "offsets": {self.left.id: [1, 0, 0]}}
        with patch("wavefront.engine.inventory.InventoryStore.save", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.manager.update_display(self.display_id, edit)
        self.assertIs(self.display.definition, original)
        self.manager.update_display(self.display_id, edit)
        stored = dict(edit)
        stored["device_ids"] = stored.pop("member_ids")
        self.assertEqual(original.device_ids, tuple(self.ids))
        self.assertEqual(self.display.definition.storage_fields(), stored)
        self.assertEqual(self.display.layout_snapshot().devices, [self.right, self.left])
        self.display.to_storage_dict()["offsets"][self.left.id][0] = 7
        self.display.to_dict()["offsets"][self.left.id][0] = 9
        self.display.offsets[self.left.id][0] = 8
        self.display.member_ids.append("extra")
        self.assertEqual(self.display.definition.storage_fields(), stored)
        with self.assertRaises(TypeError):
            self.display.definition.offsets["extra"] = (0.0, 0.0, 0.0)
        with self.assertRaises(TypeError):
            self.display.definition.map_meta["extra"] = 1
        self.manager.close_all()
        restored = self.start().displays[self.display_id]
        self.assertEqual(restored.definition.storage_fields(), stored)
        self.assertEqual(restored.points_3d, self.display.definition.layout([self.right, self.left]).points_3d())

    def test_explicit_geometry_gathers_device_slots_in_sample_order(self):
        points = tuple((i, 0.0, 1.0) for i in range(4))
        geometry = OutputMap("cloud", ("b1", "a1", "a0", "b0"), points)
        definition = DisplayDefinition.bind("Tree", geometry, {"a": ("a0", "a1"), "b": ("b0", "b1")})
        self.assertEqual(definition.device_ids, ("b", "a"))
        self.assertTrue(definition.complete)
        with patch.object(H6870Output, "capabilities", DeviceCapabilities(2)):
            layout = definition.layout([self.right, self.left])
            self.assertEqual(layout.base_render_points(), list(points))
            frame = [(i, 0, 0) for i in range(4)]
            self.assertEqual(layout.to_physical_frame(frame), [frame[i] for i in (3, 0, 2, 1)])
        for outputs, missing in (({"a": ("a0", "a1")}, (0, 3)),
                                 ({"a": ("a0", "a1", "a2"), "b": ("b0", "b1")}, ())):
            partial = DisplayDefinition.bind("Tree", geometry, outputs)
            self.assertEqual(partial.missing, missing)
            self.assertFalse(partial.complete)
            self.assertEqual(partial.storage_fields(), definition.storage_fields())
            with self.assertRaises(ValueError):
                partial.layout([]).to_physical_frame(frame)

    def test_sanitize_offsets_rejects_non_finite_and_bool_values(self):
        sanitized = _sanitize_offsets({
            "valid": [25, -25, 1.2346],
            "nan": [float("nan"), 0, 0],
            "pos_inf": [0, float("inf"), 0],
            "neg_inf": [0, 0, float("-inf")],
            "str_nan": ["nan", 0, 0],
            "bool_true": [True, 0, 0],
            "bool_false": [0, False, 0],
        })
        self.assertEqual(sanitized, {"valid": (20.0, -20.0, 1.235)})

    def test_display_definition_layout_falls_back_when_devices_are_reordered(self):
        total = self.left.capabilities.pixel_count + self.right.capabilities.pixel_count
        joint = [(float(i), 1.0, 2.0) for i in range(total)]
        meta = {"method": "test", "observed_views": [2] * total}
        assembly = DisplayDefinition.build(
            "pair", self.ids, "joint_camera_map", None, (joint, meta),
        )
        joint[0] = (99.0, 99.0, 99.0)
        meta["observed_views"][0] = 99
        self.assertEqual(assembly.joint_points[0], (0.0, 1.0, 2.0))
        self.assertEqual(assembly.map_meta["observed_views"][0], 2)
        self.assertEqual(assembly.layout([self.left, self.right]).points_3d(), list(assembly.joint_points))
        reordered = assembly.layout([self.right, self.left])
        self.assertIsNone(reordered.joint_points)
        fallback = DisplayDefinition.build("pair", self.ids[::-1], "stacked", None, (None, {}))
        self.assertEqual(reordered.points_3d(), fallback.layout([self.right, self.left]).points_3d())

    def test_solve_releases_display_lock_and_cannot_overwrite_a_new_scan(self):
        entered, release = threading.Event(), threading.Event()

        def triangulate(captures, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            self.assertEqual([c["angle_deg"] for c in captures], [0])
            return {}

        self.display.mapper_add_capture(0, [])
        with patch("wavefront.engine.display_runtime.triangulate_captures", triangulate), ThreadPoolExecutor(1) as pool:
            solve = pool.submit(self.display.mapper_solve)
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(self.display._state_lock.acquire(blocking=False))
                try:
                    self.display.mapper_reset()
                finally:
                    self.display._state_lock.release()
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, "changed during solve"):
                solve.result(timeout=2)
        self.assertFalse(self.display.map_file.exists())

    def test_music_and_stream_failure_cannot_restore_unsupported_white(self):
        self.display.apply_command({"kelvin": 3100})
        self.manager.push_display_audio(AudioState(playing=True), "sendspin", time.monotonic())
        self.assertEqual(self.display.mode, "music")
        with patch.object(self.left._output, "capabilities", DeviceCapabilities(250)):
            self.manager.release_source("sendspin")
            self.assertEqual((self.display.mode, self.display.effect), ("color", ""))

        def fail(_elapsed):
            raise ValueError("renderer failed")

        self.display.apply_command({"kelvin": 3100})
        with (
            patch.object(self.left._output, "capabilities", DeviceCapabilities(250)),
            patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"probe": lambda *_: fail}),
        ):
            self.display.apply_command({"effect": "probe"})
            self.display._stream_thread.join(2)
            self.assertFalse(self.display._stream_thread.is_alive())
            self.assertEqual((self.display.mode, self.display.effect), ("color", ""))

    def test_saved_solid_reaches_members_only_on_explicit_power_on(self):
        self.display.apply_command({"kelvin": 3200, "brightness": 48})
        self.manager.close_all()
        restored = self.start().displays[self.display_id]
        for client in self.clients[-2:]:
            client.set_color.assert_not_called()
        restored.apply_command({"on": True})
        for client in self.clients[-2:]:
            client.set_color.assert_called_with(0, 0, 0, kelvin=3200)

    def test_white_power_cycle_before_and_after_restart(self):
        self.display.apply_command({"kelvin": 3300})
        self.display.apply_command({"on": False})
        self.display.apply_command({"on": True})
        self.assertEqual((self.display.mode, self.left.mode), ("white", "white"))
        self.display.apply_command({"on": False})
        self.manager.close_all()
        restored = self.start().displays[self.display_id]
        restored.apply_command({"on": True})
        self.assertEqual(restored.mode, "white")
        for client in self.clients[-2:]:
            client.set_color.assert_called_with(0, 0, 0, kelvin=3300)

    def test_stop_after_restart_cannot_infer_an_active_scene_from_storage(self):
        self.display.apply_command({"kelvin": 4100})
        self.display.apply_command({"scene": "Classic Christmas"})
        self.manager.close_all()
        restored = self.start().displays[self.display_id]
        self.assertEqual(restored.mode, "scene")
        for client in self.clients[-2:]:
            client.reset_mock()
        restored.apply_command({"stop_effect": True})
        self.assertEqual((restored.mode, restored.kelvin), ("scene", 4100))
        for client in self.clients[-2:]:
            client.set_color.assert_not_called()
            client.set_power.assert_not_called()

    def test_music_and_speech_publish_without_saving_transient_state(self):
        with patch.object(self.manager, "_save_displays", wraps=self.manager._save_displays) as save:
            with patch.object(self.manager, "broadcast") as publish:
                self.display.arm_speech("santa")
                self.manager.push_display_audio(AudioState(playing=True), "sendspin", time.monotonic())
                self.assertTrue(any(args[0] == "live_display_update" for args, _ in publish.call_args_list))
            self.assertEqual(self.display.mode, "music")
            save.assert_not_called()
            self.display.apply_command({"speed": 80})
            state = read_inventory(self.folder).displays[0]["state"]
            self.assertEqual((state["on"], state["mode"], state["effect"]), (False, "off", ""))
            self.assertEqual(state["speed"], 80)
            self.manager.release_source("sendspin")
            save.assert_called_once()

    def test_transient_activity_and_bad_settings_do_not_block_later_displays(self):
        row = read_inventory(self.folder).displays[0]
        rows = [{**row, "id": mode, "state": {"on": True, "mode": mode, "effect": "stale", "speed": 65}}
                for mode in ("stream", "music", "mapper", "ddp", "designer", "unknown")]
        rows += [
            {**row, "id": "bad", "state": {"brightness": "bad", "rgb": [1, None, 3], "custom_colors": 1,
                                            "stream_fps": float("inf"), "speed": 70}},
            {**row, "id": "null", "state": {"mode": "scene", "on": True, "effect": None,
                                              "brightness": True, "rgb": [True, False, True], "music_visualizer": None}},
            {**row, "id": "last", "state": {"on": True, "mode": "color", "rgb": [4, 5, 6]}},
        ]
        self.seed_display_preferences(rows)
        displays = {d.id: d for d in self.start().ordered_displays()}
        for entry in rows[:6]:
            current = displays[entry["id"]]
            self.assertEqual((current.on, current.mode, current.effect, current.speed), (False, "off", "", 65))
        self.assertEqual((displays["bad"].brightness, displays["bad"].stream_fps, displays["bad"].speed), (100, 30, 70))
        self.assertEqual(displays["last"].rgb, [4, 5, 6])
        bad = displays["null"]
        self.assertEqual((bad.mode, bad.on, bad.effect), ("off", False, ""))
        self.assertEqual((bad.brightness, bad.rgb, bad.music_visualizer), (100, [255, 180, 100], DEFAULT_VISUALIZER))

    def test_brightness_preserves_worker_and_removal_requires_explicit_restart(self):
        self.display.update_config(offsets={mid: [1, 2, 3] for mid in self.ids})
        wrote = threading.Event()
        self.clients[1].razer_colors.side_effect = lambda *_: wrote.set()
        self.display.apply_command({"effect": "3D: Rings"})
        self.assertTrue(wrote.wait(2))
        original = self.display._stream_thread
        self.display.apply_command({"on": True, "brightness": 51})
        self.assertIs(self.display._stream_thread, original)
        for client in self.clients:
            client.set_brightness.assert_called_with(51)
        self.manager.remove_device(self.left.id)
        wrote.clear()
        removed_writes = self.clients[0].razer_colors.call_count
        self.assertIsNone(self.display._stream_thread)
        self.assertNotEqual(self.display.mode, "stream")
        self.assertIsNone(self.right._owner)
        self.display.apply_command({"effect": "3D: Rings"})
        self.assertTrue(wrote.wait(2))
        self.assertEqual(self.clients[0].razer_colors.call_count, removed_writes)
        self.assertEqual(len(self.clients[1].razer_colors.call_args.args[0]), 243)
        self.assertEqual(self.right.brightness, 51)
        self.clients[1].set_brightness.assert_called_with(51)
        self.assertEqual(read_inventory(self.folder).displays[0]["state"]["brightness"], 51)
        self.assertFalse(original.is_alive())
        self.assertEqual(self.display.member_ids, [self.right.id])
        self.assertEqual(list(self.display.offsets), [self.right.id])
        self.assertEqual(self.display.mode, "stream")
        self.assertTrue(self.display._stream_thread.is_alive())
        self.manager.remove_device(self.right.id)
        self.assertTrue(self.display._closed)
        self.assertEqual(self.manager.assembly_states(), [])
        self.assertEqual(read_inventory(self.folder).displays, [])

    def test_renamed_preset_cannot_abort_removal_or_resurrect_empty_display(self):
        store = self.manager.preset_store
        preset = store.save({"name": "My Glow", "category": "stream", "layers": [{"generator": "helix"}]})
        self.display.apply_command({"kelvin": 3100})
        self.display.apply_command({"effect": preset.name})
        store.save({**preset.to_dict(), "name": "Holiday Glow"})
        solo = self.manager.register_display(name="solo", member_ids=[self.left.id])
        removed = solo
        close = removed.close

        def check_close():
            self.assertNotIn(removed, self.manager.ordered_displays())
            self.assertEqual([r["id"] for r in read_inventory(self.folder).displays], [self.display.id])
            close()

        with patch.object(removed, "close", side_effect=check_close):
            self.manager.remove_device(self.left.id)
        self.assertEqual((self.display.mode, self.display.effect), ("white", ""))
        self.assertEqual(read_inventory(self.folder).displays[0]["device_ids"], [self.right.id])

    def test_live_brightness_survives_release_and_member_removal(self):
        self.left.push_external_ddp_frame([(1, 2, 3)] * 250)
        self.left.apply_command({"brightness": 32})
        self.left.release_realtime_source("ddp")
        self.assertEqual(self.left.brightness, 32)
        self.display.apply_command({"effect": "3D: Rings", "brightness": 51})
        self.right.apply_command({"brightness": 21})
        self.manager.remove_device(self.left.id)
        self.assertEqual(self.right.brightness, 21)

    def test_disarm_and_manual_member_override_only_publish_runtime(self):
        self.display.arm_speech()
        self.manager.push_display_audio(AudioState(playing=True), "sendspin", time.monotonic())
        with patch.object(self.manager, "_save_displays") as save, patch.object(self.manager, "broadcast") as publish:
            self.display.disarm_speech()
            save.assert_not_called()
            self.assertEqual(sum(c.args[0] == "live_display_update" and c.args[1]["display"]["id"] == self.display.display_id
                                 for c in publish.call_args_list), 1)
        self.manager.release_source("sendspin")
        self.display.apply_command({"effect": "3D: Rings"})
        with patch.object(self.manager, "_save_displays") as save, patch.object(self.manager, "broadcast") as publish:
            self.left.apply_command({"on": False})
            self.right.apply_command({"on": False})
            self.display._stream_thread.join(2)
            self.assertEqual(self.display.mode, "off")
            self.assertTrue(any(c.args[0] == "live_display_update" for c in publish.call_args_list))
            save.assert_not_called()

    def test_only_full_display_ids_can_edit_an_assembly(self):
        for key in (self.display.id, "display:missing", None):
            for name, op in (
                ("getitem", lambda k=key: self.manager.displays[k]),
                ("update_display", lambda k=key: self.manager.update_display(k, {})),
                ("remove_display", lambda k=key: self.manager.remove_display(k)),
            ):
                with self.subTest(op=name, key=key):
                    with self.assertRaises(KeyError) as ctx:
                        op()
                    self.assertEqual(ctx.exception.args, (key,))

    def test_light_state_preserves_white_when_members_turn_off_and_dim_wake_respects_capabilities(self):
        self.display.apply_command({"kelvin": 3200, "brightness": 60})
        self.left.apply_command({"on": False})
        partial = self.display.light_state([self.left, self.right])
        self.assertTrue(partial["on"])
        self.assertTrue(partial["mixed_power"])
        self.assertEqual(partial["kelvin"], 3200)
        self.assertIsNone(partial["rgb"])
        self.assertFalse(partial["mixed_color"])

        self.right.apply_command({"on": False})
        all_off = self.display.light_state([self.left, self.right])
        self.assertFalse(all_off["on"])
        self.assertFalse(all_off["mixed_power"])
        self.assertEqual(all_off["kelvin"], 3200)
        self.assertIsNone(all_off["rgb"])
        self.assertFalse(all_off["mixed_color"])

        # Dimming from off on an RGB-only display must reconcile white -> color.
        self.display.apply_command({"on": False})
        with patch.object(H6870Output, "capabilities", DeviceCapabilities(250)):
            self.display.apply_command({"on": True, "brightness": 50})
            self.assertEqual((self.display.on, self.display.mode), (True, "color"))
