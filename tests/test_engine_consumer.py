"""Run the same public contracts against each installed engine, offline."""

import asyncio
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

if find_spec("govee_h6870") is None:
    import govee_h6870_engine as engine
    from govee_h6870_control import SceneCatalog
    from govee_h6870_rendering.audio_features import AudioState
    from govee_h6870_rendering.geometry import generate_cone_spiral
    from govee_h6870_rendering.spatial import STREAM_EFFECTS
else:
    from govee_h6870 import engine
    from govee_h6870.protocol import SceneCatalog
    from govee_h6870.rendering.audio_features import AudioState
    from govee_h6870.rendering.geometry import generate_cone_spiral
    from govee_h6870.rendering.spatial import STREAM_EFFECTS


class TestEngineConsumer(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = engine.EngineConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())),
            auto_discover=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 12}],
        )

    async def test_inventory_subscription_and_restart(self):
        async with engine.EngineRuntime(self.config) as runtime:
            self.assertEqual((await runtime.scene_catalog())["scenes"], SceneCatalog().summary_list())
            async with runtime.events() as events, asyncio.timeout(5):
                self.assertEqual((await anext(events))["type"], "snapshot")
                desk = runtime.devices["desk"]
                await desk.command({"rgb": [10, 20, 30], "brightness": 100})
                self.assertEqual(await anext(events), {"type": "device_update", "device": await desk.snapshot()})
                shelf = await runtime.add_device({"driver": "virtual", "device_id": "shelf", "pixel_count": 5})
                self.assertEqual(await anext(events), {"type": "device_update", "device": await shelf.snapshot()})
                group = await runtime.create_group(
                    name="Room", member_ids=["desk", "shelf"], arrangement="interleaved",
                )
                self.assertEqual((await anext(events))["type"], "groups_update")
            await group.command({"rgb": [20, 40, 60], "brightness": 50})
            for name, size in (("desk", 12), ("shelf", 5)):
                self.assertEqual(await runtime.devices[name].virtual_frame(), ((10, 20, 30),) * size)
            saved = await runtime.save_preset({"name": "Wave demo", "layers": [{"generator": "wave"}]})
        self.assertFalse(runtime.running)
        with self.assertRaises(engine.EngineNotRunningError):
            await desk.snapshot()
        async with engine.EngineRuntime(self.config) as restarted:
            room = restarted.groups[group.id]
            self.assertEqual((await room.snapshot())["member_ids"], ["desk", "shelf"])
            self.assertEqual(await restarted.list_presets(), [saved["preset"]])
            async with restarted.designer() as preview, asyncio.timeout(5):
                await preview.configure({"target": room, "preset": saved["preset"]})
                frame = await anext(preview.frames())
                self.assertEqual(len(frame.pixels), 17)
                self.assertIsInstance(frame.audio, AudioState)

    async def test_rendered_pixels_and_audio_restore_manual_color(self):
        async with engine.EngineRuntime(self.config) as runtime:
            desk = runtime.devices["desk"]
            await desk.command({"rgb": [13, 37, 42], "brightness": 100})
            manual = await desk.virtual_frame()
            async with runtime.pixel_input() as pixels:
                target, = pixels.targets()
                points = generate_cone_spiral(target.pixel_count)
                render = STREAM_EFFECTS["3D: Double Helix"](points, lambda: 50, lambda: [])
                frame = render(0.5)
                await pixels.push(target, frame)
                self.assertEqual(await desk.virtual_frame(), tuple(frame))
                self.assertEqual((await desk.snapshot())["mode"], "ddp")
            self.assertEqual(await desk.virtual_frame(), manual)
            async with runtime.audio_input() as audio:
                await audio.push(AudioState(playing=True, loudness=0.7, bass=0.5))
                self.assertEqual((await desk.snapshot())["mode"], "music")
            self.assertEqual(await desk.virtual_frame(), manual)
