"""Unit and HTTP/WebSocket E2E tests for the Visualizer & Animation Designer."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aiohttp import WSMsgType
from aiohttp.test_utils import AioHTTPTestCase
from govee_h6870.effects.audio import AudioState, MusicEffectEngine
from govee_h6870.effects.composer import (
    BLEND_MODES,
    GENERATOR_SCHEMA,
    MODULATOR_CURVES,
    MODULATOR_SOURCES,
    STARTER_TEMPLATES,
    ComposedEffectRenderer,
    EffectPreset,
    SyntheticAudioGenerator,
    designer_schema_dict,
)
from govee_h6870.effects.spatial import LED_COUNT, generate_cone_spiral
from govee_h6870.engine.presets import PresetStore
from govee_h6870.server import create_app


class TestComposerUnit(unittest.TestCase):
    def test_all_generators_and_blend_modes(self) -> None:
        pts = generate_cone_spiral(LED_COUNT)
        aud = AudioState(
            loudness=0.8,
            bass=0.85,
            mids=0.6,
            highs=0.75,
            spectrum=[0.7] * 16,
            peak_flash=0.9,
            downbeat_flash=0.95,
            album_colors=[(255, 60, 80), (40, 220, 255)],
            playing=True,
        )
        for gen_name, meta in GENERATOR_SCHEMA.items():
            axes = meta.get("axes") or [""]
            for axis in axes:
                for blend in BLEND_MODES:
                    preset = EffectPreset.from_dict(
                        {
                            "name": f"Test {gen_name}",
                            "category": "both",
                            "palette": "Aurora",
                            "layers": [
                                {"generator": "solid", "blend": "replace", "opacity": 0.4, "params": {"intensity": 0.3}},
                                {"generator": gen_name, "axis": axis, "blend": blend, "opacity": 0.9},
                            ],
                        }
                    )
                    rend = ComposedEffectRenderer(preset)
                    leds = rend.render(pts, 1.0, audio=aud)
                    leds = rend.render(pts, 1.05, audio=aud)
                    self.assertEqual(len(leds), LED_COUNT)
                    for r, g, b in leds:
                        self.assertTrue(0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255)

    def test_starter_templates_and_modulators(self) -> None:
        pts = generate_cone_spiral(LED_COUNT)
        synth = SyntheticAudioGenerator()
        synth.tap_downbeat()
        aud = synth.sample("beat_120", 0.5)
        self.assertGreaterEqual(len(STARTER_TEMPLATES), 6)
        for tpl in STARTER_TEMPLATES:
            preset = EffectPreset.from_dict(tpl)
            rend = ComposedEffectRenderer(preset)
            leds = rend.render(pts, 0.5, audio=aud)
            leds = rend.render(pts, 0.6, audio=aud)
            self.assertEqual(len(leds), LED_COUNT)
            self.assertGreater(sum(r + g + b for r, g, b in leds), 0, f"Template {preset.name} rendered black")

        # Verify all modulator sources and curves evaluate without error
        mods = [
            {"source": s, "target": "opacity", "min": 0.1, "max": 1.0, "curve": MODULATOR_CURVES[i % len(MODULATOR_CURVES)]}
            for i, s in enumerate(MODULATOR_SOURCES[:6])
        ]
        p = EffectPreset.from_dict(
            {"name": "Mod Test", "layers": [{"generator": "wave", "modulators": mods}]}
        )
        leds = ComposedEffectRenderer(p).render(pts, 1.2, audio=aud)
        self.assertEqual(len(leds), LED_COUNT)

    def test_synthetic_audio_modes(self) -> None:
        synth = SyntheticAudioGenerator()
        for mode in SyntheticAudioGenerator.MODES:
            synth.tap_beat()
            aud = synth.sample(mode, 1.25, bpm=128, manual={"bass": 0.9, "mids": 0.5, "highs": 0.2})
            self.assertEqual(len(aud.spectrum), 16)
            self.assertTrue(0.0 <= aud.loudness <= 1.0)
            self.assertTrue(0.0 <= aud.bass <= 1.0)

    def test_preset_store_crud_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = PresetStore(Path(tmp))
            self.assertEqual(store.list_dicts(), [])

            # Reject built-in name collision & empty layers
            with self.assertRaises(ValueError):
                store.save({"name": "Beat Scroll", "layers": [{"generator": "solid"}]})
            with self.assertRaises(ValueError):
                store.save({"name": "Empty", "layers": []})

            saved = store.save(
                {
                    "name": "Holiday Spark",
                    "category": "both",
                    "palette": "Christmas Classic",
                    "layers": [{"generator": "wave", "axis": "spiral"}],
                }
            )
            self.assertEqual(saved.id, "holiday_spark")
            self.assertIn("Holiday Spark", store.stream_names())
            self.assertIn("Holiday Spark", store.music_names())

            # Reload from disk
            reloaded = PresetStore(Path(tmp))
            self.assertIsNotNone(reloaded.find_by_name("Holiday Spark"))

            # Render via MusicEffectEngine with custom_preset
            eng = MusicEffectEngine()
            leds = eng.render(
                "Holiday Spark",
                AudioState(loudness=0.7, bass=0.8, playing=True),
                generate_cone_spiral(LED_COUNT),
                [],
                1.0,
                custom_preset=reloaded.find_by_name("Holiday Spark"),
            )
            self.assertEqual(len(leds), LED_COUNT)

            # Delete
            removed = store.delete(saved.id)
            self.assertIsNotNone(removed)
            self.assertEqual(store.list_dicts(), [])
            self.assertIn("generators", designer_schema_dict())


class TestDesignerServerE2E(AioHTTPTestCase):
    async def get_application(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._patcher = patch("govee_h6870.engine.builtin_drivers.GoveeLanClient")
        mock_cls = self._patcher.start()
        mock_inst = mock_cls.return_value
        mock_inst.get_status.return_value = {
            "onOff": 1,
            "brightness": 85,
            "color": {"r": 255, "g": 160, "b": 60},
            "colorTemInKelvin": 0,
        }
        opts = {
            "auto_discover": False,
            "ddp_port": 0,
            "artnet_port": 0,
            "sendspin_enabled": False,
            "wled_enabled": False,
            "devices": [{"ip": "127.0.0.1", "name": "Designer Tree"}],
        }
        return create_app(options=opts, data_dir=Path(self._tmpdir.name))

    async def tearDownAsync(self) -> None:
        await super().tearDownAsync()
        self._patcher.stop()
        self._tmpdir.cleanup()

    async def test_second_designer_disconnect_preserves_first_session(self):
        devices = (await (await self.client.get("/api/devices")).json())["devices"]
        path = "/api/devices/" + devices[0]["id"] + "/command"
        await self.client.post(path, json={"kelvin": 3400})

        async def start(ws):
            await ws.send_json({"type": "config", "send_to_tree": True})
            for _ in range(3):
                await asyncio.wait_for(ws.receive(), timeout=2)

        async def mode():
            return (await (await self.client.get("/api/devices")).json())["devices"][0]["mode"]

        async with self.client.ws_connect("/ws/designer") as first:
            await start(first)
            async with self.client.ws_connect("/ws/designer") as second:
                await start(second)
            self.assertEqual(await mode(), "designer")
        for _ in range(40):
            if await mode() == "white":
                break
            await asyncio.sleep(0.025)
        self.assertEqual(await mode(), "white")

    async def test_presets_crud_and_live_designer_ws_e2e(self) -> None:
        info = await (await self.client.get("/api/info")).json()
        dev_id = info["live_displays"][0]["local_id"]

        # 1. GET /api/presets returns schema + starter templates
        pres_resp = await (await self.client.get("/api/presets")).json()
        self.assertEqual(pres_resp["presets"], [])
        self.assertGreaterEqual(len(pres_resp["templates"]), 6)
        self.assertIn("wave", pres_resp["schema"]["generators"])

        # 2. Save a custom preset and verify WS presets_update + /api/info visibility
        async with self.client.ws_connect("/ws") as ws_main:
            snap = await ws_main.receive_json()
            self.assertEqual(snap["type"], "snapshot")

            draft = dict(STARTER_TEMPLATES[0])
            draft["id"] = ""
            draft["name"] = "E2E Aurora Beats"
            draft["category"] = "both"

            post_resp = await self.client.post("/api/presets", json=draft)
            self.assertEqual(post_resp.status, 200)
            saved = (await post_resp.json())["preset"]
            self.assertEqual(saved["id"], "e2e_aurora_beats")

            # Drain WS events until presets_update arrives
            saw_update = False
            for _ in range(4):
                ev = await asyncio.wait_for(ws_main.receive_json(), timeout=2.0)
                if ev.get("type") == "presets_update":
                    self.assertIn("E2E Aurora Beats", ev["stream_effects"])
                    self.assertIn("E2E Aurora Beats", ev["music_visualizers"])
                    saw_update = True
                    break
            self.assertTrue(saw_update)

        # 3. Trigger the custom preset as both stream effect and music visualizer
        info2 = await (await self.client.get("/api/info")).json()
        self.assertIn("E2E Aurora Beats", info2["stream_effects"])
        self.assertIn("E2E Aurora Beats", info2["music_visualizers"])

        cmd_r = await (
            await self.client.post(f"/api/devices/{dev_id}/command", json={"effect": "E2E Aurora Beats"})
        ).json()
        self.assertEqual(cmd_r["device"]["mode"], "stream")
        self.assertEqual(cmd_r["device"]["effect"], "E2E Aurora Beats")

        cmd_m = await (
            await self.client.post(f"/api/devices/{dev_id}/command", json={"music_visualizer": "E2E Aurora Beats"})
        ).json()
        self.assertEqual(cmd_m["device"]["music_visualizer"], "E2E Aurora Beats")

        # 4. E2E live preview over /ws/designer (even with sync_source="off"!)
        await self.client.post(f"/api/devices/{dev_id}/command", json={"sync_source": "off", "rgb": [10, 20, 200]})
        async with self.client.ws_connect("/ws/designer") as dws:
            await dws.send_json(
                {
                    "type": "config",
                    "preset": saved,
                    "device_id": dev_id,
                    "audio_mode": "beat_120",
                    "bpm": 124,
                    "send_to_tree": True,
                    "paused": False,
                    "speed": 60,
                }
            )
            await dws.send_json({"type": "tap_downbeat"})

            got_binary = False
            got_meter = False
            for _ in range(15):
                msg = await asyncio.wait_for(dws.receive(), timeout=2.0)
                if msg.type == WSMsgType.BINARY:
                    self.assertEqual(len(msg.data), LED_COUNT * 3)
                    self.assertGreater(sum(msg.data), 0)
                    got_binary = True
                elif msg.type == WSMsgType.TEXT:
                    data = msg.json()
                    if data.get("type") == "meter":
                        self.assertIn("bass", data)
                        got_meter = True
                if got_binary and got_meter:
                    break
            self.assertTrue(got_binary)
            self.assertTrue(got_meter)

            # Tree should be actively in designer mode
            mid_info = await (await self.client.get("/api/info")).json()
            self.assertEqual(mid_info["live_displays"][0]["mode"], "designer")

        # After closing /ws/designer, device cleanly restores prior color mode
        await asyncio.sleep(0.15)
        after_info = await (await self.client.get("/api/info")).json()
        self.assertEqual(after_info["live_displays"][0]["mode"], "color")
        self.assertEqual(after_info["live_displays"][0]["rgb"], [10, 20, 200])

        # 5. Delete preset cleans up store and resets active music_visualizer
        del_r = await self.client.delete(f"/api/presets/{saved['id']}")
        self.assertEqual(del_r.status, 200)
        final_info = await (await self.client.get("/api/info")).json()
        self.assertNotIn("E2E Aurora Beats", final_info["stream_effects"])
        self.assertEqual(final_info["live_displays"][0]["music_visualizer"], "Beat Scroll")


if __name__ == "__main__":
    unittest.main()
