"""Use real sessions and virtual drivers. No controller or external audio connection."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from aiohttp.test_utils import TestClient, TestServer

from wavefront.engine import AudioState, EngineConfig, EngineRuntime, LayoutConflictError
from wavefront.rendering.audio import RenderTuning, SpatialMusicRenderer
from wavefront.server import create_app


class TestTargetTuning(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            ddp_port=0, artnet_port=0, sendspin_enabled=False, wled_enabled=False,
            devices=[dict(driver="virtual", device_id=k, pixel_count=12) for k in ("a", "b")])
        self.members = ["device:a", "device:b"]

    async def test_music_assistant_and_direct_playback_use_tuning_without_reacquiring(self):
        async with EngineRuntime(self.config) as engine:
            tree = await engine.assemble_display(name="Tree", member_ids=["a", "b"])
            key = tree.display_id
            preview = await engine.compile_display(key)
            session = await engine.start_display(key, revision=preview.revision, effect="3D: Spin")
            await tree.command({"front_yaw_deg": -90})
            current = await engine.compile_display(key)
            self.assertEqual(preview.layout(), current.layout())
            self.assertNotEqual(preview.preview("3D: Spin"), current.preview("3D: Spin"))
            self.assertEqual((await engine.playback_status())["session_id"], session["session_id"])
            await engine.stop_playback(session["session_id"])
            await tree.command({"music_sensitivity": 10, "music_smoothing": 0})
            sample = AudioState(playing=True, loudness=0.4, bass=0.4, album_colors=[(255, 0, 0)])
            async with engine.target_audio_input(key, effect="Album Pulse") as channel:
                async def wait_for_level(low, high):
                    async with asyncio.timeout(3):
                        while True:
                            await channel.push(sample)
                            await asyncio.sleep(.03)
                            pixels = await engine.devices["a"].virtual_frame()
                            if all(low <= r <= high and not g and not b for r, g, b in pixels):
                                return

                await wait_for_level(55, 75)
                control = channel.status()["control"]
                await tree.command({"music_sensitivity": 280})
                await wait_for_level(250, 255)
                self.assertEqual(channel.status()["control"], control)
                self.assertEqual((await engine.devices["a"].snapshot())["music_sensitivity"], 100)

    async def test_space_independence_restart_and_live_wave(self):
        async with EngineRuntime(self.config) as engine:
            device = engine.devices["a"]
            await device.command({"music_sensitivity": 45, "music_smoothing": 64, "front_yaw_deg": -25})
            catalog = await engine.save_space(dict(name="Room", display_ids=self.members),
                                              revision=(await engine.space_catalog())["revision"])
            key, rev = catalog["space_id"], catalog["revision"]
            before = await engine.music_catalog()
            active = await engine.start_space(key, revision=rev)
            pinned = await engine.compile_space(key)
            current = engine._playback._sessions[active["session_id"]]
            settings = {"front_yaw_deg": 90, "music_sensitivity": 200, "music_smoothing": 0}
            await engine.tune_space(key, settings, revision=rev)
            self.assertEqual(before, await engine.music_catalog())
            after = await engine.compile_space(key)
            self.assertEqual(after.layout(), pinned.layout())
            self.assertNotEqual(pinned.preview("Wave · 1 m/s"), after.preview("Wave · 1 m/s"))
            with current._lock:
                self.assertEqual(current._bound.program.sample(.5, None), after.renderer("Wave · 1 m/s")(.5))
            self.assertEqual((await engine.playback_status())["session_id"], active["session_id"])
            with self.assertRaises(LayoutConflictError):
                await engine.tune_space(key, {"front_yaw_deg": 0}, revision="stale")
            self.assertEqual((await device.snapshot())["front_yaw_deg"], -25)
            await engine.stop_playback(active["session_id"])
        async with EngineRuntime(self.config) as engine:
            self.assertEqual((await engine.compile_display("device:a")).tuning(), RenderTuning(-25, 45, 64))
            self.assertEqual((await engine.compile_space(key)).tuning(), RenderTuning(90, 200, 0))
            self.assertEqual((await engine.compile_display("device:b")).tuning(), RenderTuning())

    async def test_api_requires_revision_and_rejects_mixed_changes(self):
        async with TestClient(TestServer(create_app(self.config))) as client:
            data = await (await client.get("/api/spaces")).json()
            self.assertTrue(data["playback_tuning"])
            created = await (await client.post("/api/spaces", json={
                "name": "Room", "display_ids": self.members, "revision": data["revision"]})).json()
            path = "/api/spaces/" + created["space_id"] + "/tuning"
            for values in ({"music_sensitivity": True}, {"music_smoothing": 96}, {"front_yaw_deg": -181},
                           {"music_sensitivity": 50, "on": False}, {}):
                result = await client.patch(path, json={"revision": created["revision"], **values})
                self.assertEqual(result.status, 400)
            result = await client.patch(path, json={"revision": data["revision"], "front_yaw_deg": 15})
            self.assertEqual(result.status, 409)
            result = await client.patch(path, json={"revision": created["revision"], "front_yaw_deg": 15})
            self.assertEqual(result.status, 200)
            self.assertEqual(await result.json(), dict(front_yaw_deg=15, music_sensitivity=100, music_smoothing=35))
            info = await (await client.get("/api/info")).json()
            self.assertEqual(info["light_targets"]["spaces"][0]["front_yaw_deg"], 15)

    def test_envelope_gain_decay_pulse_and_live_rotation(self):
        points = [(1., 0., 0.), (0., 1., .5), (-1., 0., 1.)]
        settings = RenderTuning(0, 100, 0)
        beat = AudioState(loudness=.5, bass=.5, playing=True, album_colors=[(255, 0, 0)])
        pulse = SpatialMusicRenderer(points, "Bass Pulse", tuning=lambda: settings)
        self.assertLess(pulse.render(beat, 0)[0][0], 50)
        settings = RenderTuning(0, 200, 0)
        pulse.observe(beat, .5)
        self.assertEqual(pulse.render(beat, .5)[0], (255, 0, 0))
        effect = SpatialMusicRenderer(points, "Album Pulse", tuning=lambda: settings)
        self.assertEqual(effect.render(beat, 1)[0][0], 255)
        settings = RenderTuning(0, 200, 95)
        quiet = AudioState(album_colors=[(255, 0, 0)])
        self.assertGreater(effect.render(quiet, 2)[0][0], 200)
        settings = RenderTuning(0, 200, 0)
        self.assertLess(effect.render(quiet, 3)[0][0], 65)
        quiet.album_colors = [(255, 0, 0), (0, 0, 255)]
        pixels = effect.render(quiet, 4)
        settings = RenderTuning(90, 200, 0)
        self.assertNotEqual(effect.render(quiet, 4), pixels)
