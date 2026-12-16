"""Virtual devices use the normal engine lifecycle without LAN hardware."""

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
from wavefront.effects.audio import AudioState
from wavefront.engine.config import EngineConfig
from wavefront.engine.device_manager import DeviceManager, ManagedDevice
from wavefront.outputs import VirtualDriver
from wavefront.protocol import SceneCatalog, map_250_to_243


class TestVirtualDriver(unittest.TestCase):
    def test_power_brightness_and_display_order(self):
        driver = VirtualDriver(2, reverse=True)
        self.assertEqual(driver.capabilities, DeviceCapabilities(2))
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 2)
        driver.ensure_stream(50)
        pixels = [(255, 0, 0), (0, 101, 0)]
        driver.write_frame(pixels)
        pixels.clear()
        self.assertEqual(driver.last_frame, ((0, 51, 0), (128, 0, 0)))
        driver.set_brightness(100)
        self.assertEqual(driver.last_frame, ((0, 101, 0), (255, 0, 0)))
        with self.assertRaises(ValueError):
            driver.write_frame([(0, 0, 0)])
        driver.set_power(False)
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 2)
        with self.assertRaises(ValueError):
            driver.write_frame([(0, 0, 0)] * 2)
        driver.set_power(True)
        self.assertEqual(driver.last_frame[0], (0, 101, 0))
        driver.set_rgb((100, 0, 40), brightness=25)
        self.assertEqual(driver.last_frame, ((25, 0, 10),) * 2)
        driver.close()
        driver.close()
        with self.assertRaises(OSError):
            driver.ensure_stream(80)

    def test_invalid_size_and_unsupported_operations(self):
        for size in (True, 0, -1, 2.5):
            with self.assertRaises(ValueError):
                VirtualDriver(size)
        driver = VirtualDriver(1)
        with self.assertRaises(ValueError):
            driver.set_brightness(101)
        with self.assertRaises(ValueError):
            driver.set_white(3200)
        with self.assertRaises(ValueError):
            driver.play_scene({}, speed=10, colors=[])
        with self.assertRaises(ValueError):
            driver.prepare_calibration(30)

    def test_pixels_are_copied_and_invalid_writes_are_atomic(self):
        driver = VirtualDriver(2)
        rgb = [12, 24, 36]
        driver.set_rgb(rgb)
        rgb[0] = 99
        self.assertEqual(driver.last_frame, ((12, 24, 36),) * 2)
        driver.ensure_stream(100)
        pixels = [[20, 40, 60], [4, 8, 12]]
        driver.write_frame(pixels)
        pixels[0][0] = 99
        expected = ((20, 40, 60), (4, 8, 12))
        self.assertEqual(driver.last_frame, expected)
        for bad in (None, "rgb", (1, 2), (1, 2, 3, 4), (256, 0, 0), (-1, 0, 0), (True, 0, 0), (1.5, 0, 0)):
            with self.subTest(pixel=bad):
                with self.assertRaises(ValueError):
                    driver.set_rgb(bad, brightness=25)
                with self.assertRaises(ValueError):
                    driver.write_frame([(0, 0, 0), bad])
                self.assertEqual(driver.last_frame, expected)
        driver.set_brightness(50)
        self.assertEqual(driver.last_frame, ((10, 20, 30), (2, 4, 6)))

    def test_stream_lifecycle_and_closed_driver(self):
        driver = VirtualDriver(2)
        with self.assertRaises(AttributeError):
            driver.capabilities = DeviceCapabilities(3)
        frame = [(100, 0, 0), (0, 100, 0)]
        driver.ensure_stream(100)
        driver.write_frame(frame)
        for level in (0, -1, True, 50.0, 101):
            for change in (driver.set_brightness, driver.ensure_stream):
                with self.assertRaises(ValueError):
                    change(level)
            with self.assertRaises(ValueError):
                driver.ensure_stream(level, force=True)
        driver.ensure_stream(50)
        self.assertEqual(driver.last_frame, tuple(frame))
        driver.ensure_stream(50, force=True)
        driver.reverse = True
        driver.stop_stream()
        self.assertEqual(driver.last_frame, ((0, 50, 0), (50, 0, 0)))
        with self.assertRaises(ValueError):
            driver.write_frame(frame)
        driver.ensure_stream(100)
        driver.set_rgb(frame[0])
        with self.assertRaises(ValueError):
            driver.write_frame(frame)
        with self.assertRaises(ValueError):
            driver.read_status()
        with self.assertRaises(ValueError):
            driver.update_address("192.0.2.1")
        with self.assertRaises(ValueError):
            driver.write_calibration(frame, arm=True, rearm=False, pattern=False)
        driver.close()
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 2)
        for change, args in ((driver.set_power, (True,)), (driver.set_brightness, (50,)),
                             (driver.set_rgb, (frame[0],)), (driver.ensure_stream, (50,)),
                             (driver.write_frame, (frame,)), (driver.stop_stream, ())):
            with self.assertRaises(OSError):
                change(*args)

    def test_concurrent_snapshots_never_mix_color_and_brightness(self):
        driver = VirtualDriver(2)
        start = threading.Barrier(2)
        pattern = ((0, 100, 0), (0, 0, 100))
        valid = {((0, 0, 0),) * 2, ((100, 0, 0),) * 2, ((0, 0, 25),) * 2,
                 ((0, 0, 100),) * 2, pattern, pattern[::-1]}

        def write():
            start.wait(timeout=2)
            for i in range(5000):
                driver.set_rgb((100, 0, 0), brightness=100)
                driver.set_rgb((0, 0, 100), brightness=25)
                driver.set_brightness(100)
                driver.ensure_stream(100)
                driver.write_frame(pattern)
                driver.reverse = bool(i % 2)
                driver.set_power(False)

        with ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(write)
            start.wait(timeout=2)
            for _ in range(10000):
                self.assertIn(driver.last_frame, valid)
            writer.result(timeout=5)

    def test_real_engine_stream_and_restore(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        lan = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        driver = VirtualDriver(37)
        dev = ManagedDevice("demo", "", "Demo", SceneCatalog(), directory, Mock(), sku="virtual", driver=driver)
        self.addCleanup(dev.close)
        dev.apply_command({"rgb": [10, 20, 30], "brightness": 50})
        dev.apply_command({"on": False})
        self.assertEqual(driver.last_frame, ((0, 0, 0),) * 37)
        dev.apply_command({"on": True})
        for cmd in ({"kelvin": 3000}, {"scene": "Classic Christmas"}):
            with self.assertRaises(ValueError):
                dev.apply_command(cmd)
            self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        dev.push_external_ddp_frame([(64, 0, 0)] * 36 + [(0, 0, 80)])
        self.assertEqual(driver.last_frame[0], (32, 0, 0))
        dev.update_config(reverse=True)
        self.assertEqual(driver.last_frame[0], (0, 0, 40))
        dev.release_realtime_source("ddp")
        self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        dev.render_and_push_music(AudioState(loudness=0.8, playing=True), "sendspin", time.monotonic())
        self.assertEqual(dev.mode, "music")
        dev.release_realtime_source("sendspin")
        self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        wrote = threading.Event()
        original = driver.write_frame

        def record(frame):
            original(frame)
            wrote.set()

        with patch.object(driver, "write_frame", side_effect=record):
            dev.apply_command({"effect": "3D: Rings"})
            self.assertTrue(wrote.wait(2))
            self.assertEqual(len(driver.last_frame), 37)
            dev.apply_command({"stop_effect": True})
        self.assertEqual(driver.last_frame, ((5, 10, 15),) * 37)
        lan.assert_not_called()


class TestVirtualInventory(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lan = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        self.lan.return_value.get_status.return_value = {"onOff": 1}
        self.demo = {"driver": "virtual", "device_id": "demo", "pixel_count": 37}

    def start(self, devices=()):
        manager = DeviceManager({"devices": devices, "auto_discover": False}, self.directory)
        self.addCleanup(manager.close_all)
        manager.initialize_devices()
        return manager

    def test_seed_merge_mixed_restart_and_removal(self):
        options = self.directory / "options.json"
        options.write_text(json.dumps({"devices": [self.demo]}))
        cfg = EngineConfig.from_sources(options_file=options, env={"H6870_IP": "192.0.2.1"})
        manager = self.start(cfg.devices)
        virtual, physical = manager.ordered_devices()
        self.lan.assert_called_once_with("192.0.2.1")
        self.assertEqual(virtual.id, "demo")
        virtual.apply_command({"rgb": [99, 0, 0]})
        other = manager.add_virtual_device({"device_id": "second", "pixel_count": 12})
        manager.update_device(other.id, {"reverse": True})
        manager.reorder_devices([other.id, physical.id, virtual.id])
        manager.close_all()

        rows = read_inventory(self.directory).devices
        self.assertNotIn("ip", rows[0])
        self.assertNotIn("driver", rows[1])
        self.assertNotIn("capabilities", rows[2])
        manager = self.start([{**self.demo, "name": "Seed name"}])
        self.assertEqual(list(manager.devices), [other.id, physical.id, virtual.id])
        self.assertTrue(manager.devices[other.id].reverse)
        self.assertEqual(manager.devices["demo"].name, "Seed name")
        self.assertEqual(manager.devices["demo"].virtual_frame(), ((0, 0, 0),) * 37)
        manager.remove_device("second")
        manager.close_all()
        self.assertNotIn("second", self.start().devices)

    def test_factory_output_is_closed_if_strand_construction_or_persistence_fails(self):
        manager = self.start()
        with patch("wavefront.engine.device_manager.ManagedDevice", side_effect=ValueError("strand")):
            with self.assertRaisesRegex(ValueError, "strand"):
                manager._add_device("192.0.2.1")
        self.lan.return_value.close.assert_called_once()
        driver = VirtualDriver(37)
        with (
            patch("wavefront.engine.builtin_drivers.VirtualDriver", return_value=driver),
            patch.object(manager, "_save_inventory", side_effect=OSError("storage full")),
            self.assertRaisesRegex(OSError, "storage full"),
        ):
            manager.add_virtual_device(self.demo)
        with self.assertRaisesRegex(OSError, "closed"):
            driver.set_power(True)
        self.assertFalse(manager.devices)
        self.assertFalse(manager.ordered_devices())

    def test_builtins_share_factory_path_and_rediscovery_reuses_the_driver(self):
        manager = self.start()
        with patch.object(manager._drivers, "_create", wraps=manager._drivers._create) as create:
            virtual = manager.add_virtual_device(self.demo)
            strand = manager._add_device("192.0.2.7", hardware_id="AA:01")
            again = manager._add_device("192.0.2.8", hardware_id="AA:01")
        self.assertIs(strand, again)
        self.assertEqual((strand.ip, virtual.driver_type), ("192.0.2.8", "virtual"))
        self.assertEqual([call.args[0].driver for call in create.call_args_list], ["virtual", "h6870"])
        self.lan.assert_called_once_with("192.0.2.7")

    def test_preflight_rejects_bad_seeds_before_any_lan_io(self):
        physical = {"ip": "192.0.2.1"}
        for invalid in ({"name": ""}, {"name": False}, {"name": []}, {"name": 0},
                        {"reverse": 0}, {"top_down": "false"}, {"turns": 99}, {"turns": True}):
            for seed in (self.demo, {"ip": "192.0.2.2"}):
                with self.subTest(seed=seed, invalid=invalid), self.assertRaises(ValueError):
                    self.start([physical, {**seed, **invalid}])
        for bad in ({"ip": ["192.0.2.2"]}, {"ip": "invalid"}, {"ip": "192.0.2.2", "device_id": []},
                    {"driver": "h6870", "ip": "192.0.2.2", "pixel_count": 37},
                    {**self.demo, "device_id": "_tree"}, {**self.demo, "device_id": "灯"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.start([physical, bad])
        for pair in ([{**physical, "device_id": "demo"}, self.demo],
                     [self.demo, {**physical, "device_id": "DEMO"}],
                     [physical, {**self.demo, "device_id": "h6870_2021"}]):
            with self.assertRaisesRegex(ValueError, "Duplicate device ID"):
                self.start(pair)
        saved = self.directory / "devices.json"
        saved.write_text(json.dumps([{**physical, "device_id": "demo"}]))
        with self.assertRaisesRegex(ValueError, "Duplicate device ID"):
            self.start([self.demo])
        self.lan.assert_not_called()

    def test_saved_identity_wins_over_seed_name_and_geometry_overrides(self):
        path = self.directory / "devices.json"
        path.write_text(json.dumps([self.demo, {"ip": "192.0.2.7", "device_id": "original"}]))
        seed = {"ip": " 192.0.2.7 ", "device_id": "new", "name": "Desk", "reverse": True, "turns": 4}
        manager = self.start([seed])
        self.assertEqual(list(manager.devices), ["demo", "original"])
        strand = manager.devices["original"]
        self.assertEqual((strand.name, strand.reverse, strand.turns), ("Desk", True, 4))
        self.assertEqual(seed["device_id"], "new")
        self.lan.assert_called_once_with("192.0.2.7")

    def test_malformed_saved_row_fails_before_opening_drivers(self):
        path = self.directory / "devices.json"
        path.write_text(json.dumps([{"ip": "192.0.2.7"}, None]))
        with self.assertRaisesRegex(ValueError, "device object"):
            self.start()
        self.lan.assert_not_called()

    def test_incomplete_config_is_not_silently_dropped(self):
        data = {"devices": [{"device_id": "demo", "pixel_count": 37}]}
        options = self.directory / "options.json"
        options.write_text(json.dumps(data))
        for cfg in (EngineConfig.from_mapping(data), EngineConfig.from_sources(options_file=options, env={})):
            with self.assertRaisesRegex(ValueError, "virtual"):
                self.start(cfg.devices)
        manager = self.start()
        with self.assertRaises(ValueError):
            manager.add_virtual_device({**self.demo, "driver": "h6870"})
        self.assertEqual(manager.add_virtual_device({**self.demo, "name": None}).name, "demo")
        self.lan.assert_not_called()

    def test_conflicting_and_invalid_seeds_never_register_lan_clients(self):
        for seed in ({"driver": "unknown", "ip": "192.0.2.1"}, {**self.demo, "ip": "192.0.2.1"},
                     {**self.demo, "device_id": ""}, {**self.demo, "pixel_count": True}):
            with self.assertRaises(ValueError):
                self.start([seed])
        with self.assertRaises(ValueError):
            self.start([self.demo, self.demo])
        self.lan.assert_not_called()


class TestMixedDisplay(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("wavefront._h6870_output.time.sleep"))
        lan = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        self.client = lan.return_value
        self.client.get_status.return_value = {"onOff": 1}
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manager = DeviceManager({}, directory)
        self.addCleanup(self.manager.close_all)
        self.virtual = self.manager.add_virtual_device({"device_id": "desk", "pixel_count": 37})
        self.real = self.manager._add_device("192.0.2.1")
        pair = self.manager.register_display(name="Pair", member_ids=[self.virtual.id, self.real.id])
        self.display = pair
        self.frame = [(i % 256, i // 256, 0) for i in range(287)]

    def test_one_render_drives_37_virtual_and_250_physical_pixels(self):
        wrote = threading.Event()
        delivered = threading.Event()
        self.client.razer_colors.side_effect = lambda _: wrote.set()
        push = self.virtual.push_display_frame

        def record(*args, **kwargs):
            accepted = push(*args, **kwargs)
            if accepted:
                delivered.set()
            return accepted

        self.enterContext(patch.object(self.virtual, "push_display_frame", side_effect=record))
        rendered = []

        def build(points, *_):
            rendered.append(len(points))
            return lambda _: self.frame

        with patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"probe": build}):
            self.display.apply_command({"effect": "probe"})
            self.assertTrue(wrote.wait(2))
            self.assertTrue(delivered.wait(2))
            self.assertTrue(self.virtual.has_lease(self.display.display_id))
            self.assertEqual(rendered, [287])
            self.assertEqual(self.virtual.virtual_frame(), tuple(self.frame[:37]))
            self.client.razer_colors.assert_called_with(map_250_to_243(self.frame[37:]))
            self.display.apply_command({"stop_effect": True})
        self.assertEqual(self.display.led_count, 287)
        self.assertEqual(self.display.to_dict()["led_count"], 287)
        self.assertEqual(self.display.to_dict()["razer_count"], 0)
        info = self.display.get_map_info()
        self.assertEqual([p["strand_index"] for p in info["leds"]], [0] * 37 + [1] * 250)
        with self.assertRaises(ValueError):
            self.display.calibration_members()

    def test_reorder_and_interleave_match_designer_slices(self):
        self.display.update_config(member_ids=[self.real.id, self.virtual.id], arrangement="interleaved")
        points = self.display.points_3d
        render = self.display.render_points()
        self.assertEqual(render[:4], [points[0], points[250], points[1], points[251]])
        self.assertEqual(render[74:], points[37:250])
        physical = self.display.to_physical_frame(self.frame)
        self.display.push_designer_frame(physical)
        self.assertEqual(self.virtual.virtual_frame(), tuple(self.frame[1:74:2]))
        self.client.razer_colors.assert_called_with(map_250_to_243(self.frame[:74:2] + self.frame[74:]))

    def test_layout_retains_one_member_order_across_a_concurrent_edit(self):
        self.display.update_config(arrangement="interleaved")
        layout = self.display.layout_snapshot()
        points = layout.base_render_points()
        self.display.update_config(member_ids=[self.real.id, self.virtual.id], arrangement="stacked")
        self.assertEqual(layout.base_render_points(), points)
        physical = layout.to_physical_frame(self.frame)
        self.assertEqual(physical[:37], self.frame[:74:2])
        self.assertEqual(self.display.to_physical_frame(self.frame), self.frame)
        self.display.push_designer_frame(physical, layout=layout)
        self.client.razer_colors.assert_not_called()

    def test_short_strand_failure_recovery_and_removal_during_stream(self):
        failed, recovered, resized = threading.Event(), threading.Event(), threading.Event()
        original = self.display._on_runtime_change
        push = self.virtual.push_display_frame

        def observe(display):
            if display.to_dict()["failed_stream_members"] == [self.virtual.id]:
                failed.set()
            elif failed.is_set():
                recovered.set()
            original(display)

        def build(points, *_):
            return lambda _: self.frame[:len(points)]

        def record(frame):
            if frame == map_250_to_243(self.frame[:250]):
                resized.set()

        self.client.razer_colors.side_effect = record
        def lose_connection(*args, **kwargs):
            if self.virtual._owner is None:
                return push(*args, **kwargs)
            raise OSError("offline")

        with (
            patch.object(self.display, "_on_runtime_change", observe),
            patch.object(self.virtual, "push_display_frame", side_effect=lose_connection) as send,
            patch.dict("wavefront.engine.display_runtime.STREAM_EFFECTS", {"probe": build}),
        ):
            self.display.apply_command({"effect": "probe"})
            self.assertTrue(failed.wait(2))
            send.side_effect = push
            self.assertTrue(recovered.wait(2))
            self.assertEqual(self.virtual.virtual_frame(), tuple(self.frame[:37]))
            self.assertEqual(self.display.to_dict()["failed_stream_members"], [])
            self.assertGreater(self.client.razer_colors.call_count, 1)
            for write in self.client.razer_colors.call_args_list:
                self.assertEqual(write.args[0], map_250_to_243(self.frame[37:]))
            self.manager.remove_device(self.virtual.id)
            self.assertIsNone(self.display._stream_thread)
            self.display.apply_command({"effect": "probe"})
            self.assertTrue(resized.wait(2))
            self.assertEqual(self.display.led_count, 250)
            self.display.apply_command({"stop_effect": True})

    def test_music_resizes_across_interleaved_membership_edits(self):
        audio = AudioState(loudness=0.8, playing=True)
        for ids in ([self.virtual.id, self.real.id], [self.real.id], [self.real.id, self.virtual.id]):
            self.display.update_config(member_ids=ids, arrangement="interleaved")
            for effect in ("Beat Scroll", "3D Sparkle Twinkle"):
                self.display.music_visualizer = effect
                claimed = self.display.render_and_push_music(audio, "sendspin", time.monotonic(),
                                                           exclude={self.virtual.id})
                self.assertEqual(claimed, {self.real.id})
                self.display.release_music_source("sendspin")

    def test_member_disappearing_mid_render_does_not_change_music_scatter(self):
        self.display.update_config(arrangement="interleaved")
        renderer = self.display._music_engine_for("sendspin")

        def remove_during_render(*args, **kwargs):
            self.manager.devices.pop(self.virtual.id)
            return self.frame

        with patch.dict(self.manager.devices), patch.object(renderer, "render", side_effect=remove_during_render):
            self.display.render_and_push_music(AudioState(playing=True), "sendspin", 1.0, exclude={self.virtual.id})
        self.client.razer_colors.assert_called_with(map_250_to_243(self.frame[1:74:2] + self.frame[74:]))

    def test_skipped_music_member_still_reserves_its_pixels(self):
        renderer = self.display._music_engine_for("sendspin")
        with patch.object(renderer, "render", return_value=self.frame) as render:
            claimed = self.display.render_and_push_music(AudioState(playing=True), "sendspin", 1.0,
                                                       exclude={self.virtual.id})
        self.assertEqual(claimed, {self.real.id})
        self.assertEqual(len(render.call_args.args[2]), 287)
        self.client.razer_colors.assert_called_with(map_250_to_243(self.frame[37:]))
        self.assertEqual(self.virtual.virtual_frame(), ((0, 0, 0),) * 37)
