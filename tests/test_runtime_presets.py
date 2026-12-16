"""Headless preset persistence, application and notification contracts."""

import asyncio
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from wavefront.engine import EngineConfig, EngineRuntime
from wavefront.engine.config import atomic_write_json
from wavefront.rendering.audio import AudioState, DEFAULT_VISUALIZER
from wavefront.rendering.composer import ComposedEffectRenderer


class TestRuntimePresets(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.config = EngineConfig(
            data_dir=Path(directory), auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 4}],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config))
        self.desk = self.engine.devices["desk"]
        self.room = await self.engine.assemble_display(name="Room", member_ids=["desk"])
        self.draft = {"name": "Evening Wave", "layers": [{"generator": "wave"}]}

    async def test_detached_results_catalog_and_events(self):
        async with self.engine.events() as events, asyncio.timeout(3):
            await anext(events)
            change = await self.engine.save_preset(self.draft)
            saved = change["preset"]
            self.assertEqual(saved["id"], "evening_wave")
            self.draft["layers"].clear()
            change["presets"][0]["layers"].clear()
            catalog = await self.engine.preset_catalog()
            self.assertEqual(catalog["presets"], [saved])
            self.assertTrue(saved["layers"])
            self.assertEqual(await anext(events), {"type": "presets_update", **catalog})
            self.assertIn(saved["name"], catalog["music_visualizers"])
            self.assertIn(saved["name"], catalog["stream_effects"])
            self.assertIn(saved["name"], (await anext(events))["display"]["effects"])
            self.assertIn(saved["name"], (await anext(events))["live_displays"][0]["music_visualizers"])
            catalog["presets"][0]["layers"].clear()
        await self.engine.stop()
        async with EngineRuntime(self.config) as restored:
            self.assertEqual(await restored.list_presets(), [saved])
            change = await restored.delete_preset(saved["id"])
            self.assertEqual(change, {"preset": saved, "presets": []})
            with self.assertRaises(KeyError):
                await restored.delete_preset(saved["id"])
        async with EngineRuntime(self.config) as third:
            self.assertEqual(await third.list_presets(), [])

    async def test_reset_only_selections_that_disappear(self):
        for target in (self.desk, self.room):
            with self.subTest(target=target.id):
                preset = (await self.engine.save_preset(self.draft))["preset"]
                name = preset["name"]
                await target.command({"effect": name, "music_visualizer": name})
                await self.engine.save_preset({**preset, "category": "stream"})
                state = await target.snapshot()
                self.assertEqual(state["effect"], name)
                self.assertNotEqual(state["music_visualizer"], name)
                await self.engine.save_preset({**preset, "name": "Renamed"})
                self.assertNotEqual((await target.snapshot())["effect"], name)
                await target.command({"effect": "Renamed", "music_visualizer": "Renamed"})
                await self.engine.delete_preset(preset["id"])
                state = await target.snapshot()
                self.assertNotEqual(state["mode"], "stream")
                self.assertNotEqual(state["music_visualizer"], "Renamed")

    async def test_deleting_custom_visualizer_resets_offline_explicit_output_map(self):
        preset = (await self.engine.save_preset(self.draft))["preset"]
        catalog = await self.engine.display_catalog()
        device = catalog["devices"][0]
        saved = await self.engine.save_display(
            {"name": "Mapped Desk", "kind": "cloud", "outputs": device["outputs"], "points": device["points"]},
            revision=catalog["revision"],
        )
        key = saved["display_id"]
        await self.engine.display_target(key).command({"music_visualizer": preset["name"]})
        await self.desk.remove()
        self.assertNotIn(key, self.engine.live_displays)
        display = self.engine.manager.displays[key]
        self.assertFalse(display.live)
        self.assertEqual(display.music_visualizer, preset["name"])
        await self.engine.delete_preset(preset["id"])
        self.assertEqual(display.music_visualizer, DEFAULT_VISUALIZER)
        await self.engine.add_device({"driver": "virtual", "device_id": "desk", "pixel_count": 4})
        self.assertEqual((await self.engine.display_target(key).snapshot())["music_visualizer"], DEFAULT_VISUALIZER)

    async def test_generated_ids_never_overwrite_existing_presets(self):
        async def create(name):
            return (await self.engine.save_preset({**self.draft, "name": name}))["preset"]

        first = await create("Glow")
        original = {**first, "name": "Midnight"}
        await self.engine.save_preset(original)
        await self.desk.command({"effect": "Midnight", "music_visualizer": "Midnight"})
        second = await create("Glow")
        self.assertEqual(second["id"], "glow_2")
        self.assertEqual(self.engine.manager.preset_store.find_by_name("Glow").id, second["id"])
        state = await self.desk.snapshot()
        self.assertEqual((state["effect"], state["music_visualizer"]), ("Midnight", "Midnight"))
        for pair in (("Tree-Glow", "Tree Glow"), ("夜", "日"), ("a" * 49, "a" * 48 + "b")):
            a, b = await asyncio.gather(*(create(name) for name in pair))
            self.assertNotEqual(a["id"], b["id"])
            self.assertLessEqual(max(len(a["id"]), len(b["id"])), 48)
        with self.assertRaises(ValueError):
            await create("GLOW")
        for invalid in (None, " ", "!!!"):
            with self.assertRaises(ValueError):
                await self.engine.save_preset({**self.draft, "id": invalid})
        saved = await self.engine.list_presets()
        self.assertEqual(saved[:2], [original, second])
        await self.engine.stop()
        async with EngineRuntime(self.config) as restored:
            self.assertEqual(await restored.list_presets(), saved)

    async def test_preempted_display_cannot_resume_an_unavailable_preset(self):
        manager = self.engine.manager
        display = manager.displays[self.room.display_id]
        for action in ("delete", "rename", "music"):
            with self.subTest(action=action):
                name = "Preset " + action
                preset = (await self.engine.save_preset({**self.draft, "name": name}))["preset"]
                await self.room.command({"effect": name, "music_visualizer": name})
                worker = display._stream_thread
                async with asyncio.timeout(2):
                    while manager.devices["desk"]._owner != display.display_id:
                        await asyncio.sleep(0.01)
                await asyncio.to_thread(manager.push_music_audio, AudioState(playing=True), "sendspin", time.monotonic())
                self.assertEqual((await self.room.snapshot())["mode"], "music")
                if action == "delete":
                    await self.engine.delete_preset(preset["id"])
                elif action == "rename":
                    await self.engine.save_preset({**preset, "name": "Renamed"})
                else:
                    await self.engine.save_preset({**preset, "category": "music"})
                self.assertFalse(worker.is_alive())
                self.assertIsNone(display._stream_thread)
                expected = name if action == "music" else DEFAULT_VISUALIZER
                self.assertEqual(display.music_visualizer, expected)
                for target in (self.room, self.desk):
                    state = await target.snapshot()
                    self.assertEqual(state["mode"], "music")
                    self.assertTrue(state["effect"].endswith(": " + expected), state["effect"])
                self.assertTrue(display._music_sessions["sendspin"][1].endswith(": " + expected))
                if action != "music":
                    await self.engine.save_preset({**self.draft, "name": name})
                await asyncio.to_thread(manager.release_source, "sendspin")
                self.assertIsNone(display._stream_thread)
                # The display was initially off. Neither the deleted preset
                # nor the music that preempted it may leave the lamp on.
                self.assertEqual((await self.room.snapshot())["mode"], "off")
                self.assertIsNone(manager.devices["desk"]._owner)

    async def test_power_on_and_live_lease_do_not_restore_reused_name(self):
        device = self.engine.manager.devices["desk"]
        for action in ("off", "designer"):
            with self.subTest(action=action):
                preset = (await self.engine.save_preset({**self.draft, "name": "Wave " + action}))["preset"]
                await self.desk.command({"effect": preset["name"]})
                if action == "off":
                    await self.desk.command({"on": False})
                else:
                    await asyncio.to_thread(device.push_designer_frame, [(1, 2, 3)] * 4)
                    self.assertEqual(device._baseline["effect"], "")
                await self.engine.delete_preset(preset["id"])
                await self.engine.save_preset(preset)
                if action == "off":
                    await self.desk.command({"on": True})
                else:
                    await asyncio.to_thread(device.release_realtime_source, "designer")
                self.assertEqual((await self.desk.snapshot())["mode"], "color")

    async def test_leased_member_label_does_not_select_a_local_effect(self):
        await self.room.command({"effect": "3D: Rings"})
        device = self.engine.manager.devices["desk"]
        async with asyncio.timeout(2):
            while device._owner is None:
                await asyncio.sleep(0.01)
        name = (await self.desk.snapshot())["effect"]
        same_label = (await self.engine.save_preset({**self.draft, "name": name}))["preset"]
        with patch.object(device, "apply_command", side_effect=AssertionError("leased member")):
            await self.engine.delete_preset(same_label["id"])
        self.assertEqual(device.effect, name)

    async def test_playback_pins_preset_until_next_start(self):
        preset = (await self.engine.save_preset(self.draft))["preset"]
        seen = []
        changed = threading.Event()
        render = ComposedEffectRenderer.render

        def observe(renderer, *args, **kwargs):
            seen.append(renderer.preset.layers[0].generator)
            changed.set()
            return render(renderer, *args, **kwargs)

        with patch.object(ComposedEffectRenderer, "render", observe):
            await self.room.command({"effect": preset["name"]})
            self.assertTrue(await asyncio.to_thread(changed.wait, 2))
            await self.engine.save_preset({**preset, "layers": [{"generator": "gradient"}]})
            changed.clear()
            self.assertTrue(await asyncio.to_thread(changed.wait, 2))
            self.assertEqual(set(seen), {"wave"})
            await self.room.command({"stop_effect": True})
            changed.clear()
            await self.room.command({"effect": preset["name"]})
            self.assertTrue(await asyncio.to_thread(changed.wait, 2))
            self.assertEqual(seen[-1], "gradient")

    async def test_validation_and_foreign_loop(self):
        for layer in ({"opacity": "inf"}, {"modulators": [{"lfo_hz": "nan"}]}, {"params": {"speed": "nan"}}):
            with self.subTest(layer=layer), self.assertRaises(ValueError):
                await self.engine.save_preset({**self.draft, "layers": [layer]})
        for pid in ("", "   "):
            with self.assertRaises(ValueError):
                await self.engine.delete_preset(pid)
        for op in (self.engine.list_presets(), self.engine.preset_catalog(),
                   self.engine.save_preset(self.draft), self.engine.delete_preset("missing")):
            with self.assertRaisesRegex(RuntimeError, "loop"):
                await asyncio.to_thread(asyncio.run, op)

    async def test_invalid_input_and_storage_failure_leave_catalog_and_selection_intact(self):
        for bad in (None, [], {"name": 23}, {"id": []}, {"layers": [{"opacity": {}}]},
                    {"layers": [{"color_offset": "nan"}]}, {"layers": []}, {"name": "Off"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await self.engine.save_preset({**self.draft, **bad} if isinstance(bad, dict) else bad)
        saved = (await self.engine.save_preset(self.draft))["preset"]
        await self.desk.command({"music_visualizer": saved["name"]})
        with (patch("wavefront.engine.presets.atomic_write_json", side_effect=OSError("full")),
              patch.object(self.engine.manager, "broadcast") as publish):
            with self.assertRaises(OSError):
                await self.engine.save_preset({**saved, "name": "Other"})
            with self.assertRaises(OSError):
                await self.engine.delete_preset(saved["id"])
            publish.assert_not_called()
        self.assertEqual(await self.engine.list_presets(), [saved])
        self.assertEqual((await self.desk.snapshot())["music_visualizer"], saved["name"])

    async def test_reusing_a_name_waits_for_cleanup_without_blocking_reads(self):
        saved = (await self.engine.save_preset(self.draft))["preset"]
        await self.desk.command({"music_visualizer": saved["name"]})
        manager = self.engine.manager
        cleanup = manager.on_preset_deleted
        entered, release = threading.Event(), threading.Event()

        def delayed_cleanup(name):
            entered.set()
            if not release.wait(4):
                raise TimeoutError("cleanup is blocked")
            cleanup(name)

        with patch.object(manager, "on_preset_deleted", delayed_cleanup):
            deleting = asyncio.create_task(self.engine.delete_preset(saved["id"]))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                saving = asyncio.create_task(self.engine.save_preset(self.draft))
                self.assertEqual(await asyncio.wait_for(self.engine.list_presets(), 1), [])
                self.assertFalse(saving.done())
            finally:
                release.set()
            self.assertEqual((await deleting)["presets"], [])
            self.assertEqual((await saving)["presets"], [saved])
        self.assertNotEqual((await self.desk.snapshot())["music_visualizer"], saved["name"])

    async def test_cancelled_save_is_drained_before_shutdown(self):
        entered, release = threading.Event(), threading.Event()

        def delayed_write(path, data):
            entered.set()
            if not release.wait(4):
                raise TimeoutError("write is blocked")
            atomic_write_json(path, data)

        with patch("wavefront.engine.presets.atomic_write_json", delayed_write):
            saving = asyncio.create_task(self.engine.save_preset(self.draft))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                self.draft["name"] = "Changed"
                saving.cancel()
                stop = asyncio.create_task(self.engine.stop())
                await asyncio.sleep(0)
                self.assertFalse(stop.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await saving
            await stop
        async with EngineRuntime(self.config) as restored:
            self.assertEqual((await restored.list_presets())[0]["name"], "Evening Wave")
        for op in (self.engine.list_presets(), self.engine.preset_catalog(),
                   self.engine.save_preset(None), self.engine.delete_preset(None)):
            with self.assertRaises(RuntimeError):
                await op
