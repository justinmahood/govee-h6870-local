"""Independent renderers for music destinations, using real playback workers."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from govee_h6870.engine import AudioState, EngineRuntime, RuntimeConfig


class MusicTargetsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = RuntimeConfig(
            data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
            devices=[dict(driver="virtual", device_id=k, pixel_count=3) for k in ("a", "b", "lamp")])
        self.engine = await self.enterAsyncContext(EngineRuntime(self.config))
        self.tree = await self.engine.create_group(name="MEGATREE", member_ids=["a", "b"])
        self.key = "group:" + self.tree.id
        self.lamp = "device:lamp"
        self.ids = [self.key, self.lamp]
        result = await self.engine.save_space(dict(name="Test", display_ids=self.ids),
                                             revision=(await self.engine.space_catalog())["revision"])
        self.space = "space:" + result["space_id"]
        self.beat = AudioState(playing=True, loudness=1, bass=1, album_colors=[(0, 255, 0)])
        self.devices = self.engine.manager.ordered_devices()

    async def listen(self, key):
        return await self.enterAsyncContext(self.engine.target_audio_input(key))

    async def play(self, channel, sample=None):
        await channel.push(sample or self.beat)
        async with asyncio.timeout(3):
            while channel.status()["state"] == "starting":
                await asyncio.sleep(.01)
        self.assertEqual(channel.status()["state"], "playing", channel.status())

    async def test_defaults_deduplicate_copy_and_keep_space_references(self):
        source, = (d := await self.engine.display_catalog())["groups"]
        copy = await self.engine.save_display(
            dict(name="XmasTree", kind="cloud", points=source["points"], outputs=source["outputs"]),
            revision=d["revision"])
        await self.engine.save_space(dict(name="Test", display_ids=[copy["display_id"], self.lamp]),
                                     revision=(await self.engine.space_catalog())["revision"],
                                     space_id=self.space.removeprefix("space:"))
        catalog = await self.engine.music_catalog()
        self.assertEqual([r["id"] for r in catalog["targets"] if r["default_enabled"]],
                         [self.key, self.lamp, self.space])
        self.assertEqual(catalog["targets"][-1]["display_ids"], [copy["display_id"], self.lamp])
        await self.play(await self.listen(self.space))

    async def test_independent_colors_preemption_release_and_no_global_fanout(self):
        tree, lamp, space = [await self.listen(k) for k in (*self.ids, self.space)]
        red = AudioState(playing=True, loudness=1, bass=1, album_colors=[(255, 0, 0)])
        await self.play(tree)
        self.assertIsNone(self.devices[-1]._owner)
        await self.play(lamp, red)
        self.assertEqual((await self.engine.space_playback())["state"], "idle")
        for d in self.devices[:2]:
            r, g, b = d._output.last_frame[0]
            self.assertGreater(g, r)
        r, g, b = self.devices[-1]._output.last_frame[0]
        self.assertGreater(r, g)
        await self.play(space)
        for ch in (tree, lamp):
            await ch.push(self.beat)
            self.assertEqual(ch.status()["state"], "blocked")
        self.assertEqual({d._owner for d in self.devices}, {space.status()["session_id"]})
        await space.release()
        await self.play(lamp)
        self.assertTrue(all(d._owner is None for d in self.devices[:2]))
        await lamp.release()
        self.assertTrue(all(d._owner is None for d in self.devices))

    async def test_blocked_source_manual_control_stale_layout_and_duplicate_producers(self):
        target = await self.listen(self.space)
        with self.assertRaises(RuntimeError):
            await self.listen(self.space)
        await self.engine.devices["lamp"].command({"sync_source": "off"})
        await target.push(self.beat)
        self.assertIn("Enable Sendspin", target.status()["error"])
        self.assertTrue(all(d._owner is None for d in self.devices))
        await target.release()
        await self.engine.devices["lamp"].command({"sync_source": "sendspin_targets"})
        async with self.engine.audio_input() as legacy:
            await legacy.push(self.beat)
            self.assertIsNone(self.devices[-1]._owner)
        await self.play(target)
        await self.engine.devices["lamp"].command({"on": False})
        async with asyncio.timeout(3):
            while target.status()["state"] != "failed":
                await asyncio.sleep(.02)
        await target.push(self.beat)
        self.assertFalse(self.devices[-1].on)
        await target.release()
        await self.tree.remove()
        await target.push(self.beat)
        self.assertEqual(target.status()["state"], "failed")
        self.assertTrue(all(d._owner is None for d in self.devices))

    async def test_track_boundary_discards_previous_pulses_while_writers_stay_active(self):
        channel = await self.listen(self.lamp)
        await self.play(channel)
        before = channel.status()
        lamp = self.devices[-1]
        self.assertTrue(channel.reset_track())
        async with asyncio.timeout(1):
            while channel.status()["frames"]["lamp"] <= before["frames"]["lamp"] + 1:
                await asyncio.sleep(.01)
        self.assertEqual(channel.status()["session_id"], before["session_id"])
        self.assertLess(lamp._output.last_frame[0][1], 20)
        self.assertGreater(lamp._output.last_frame[0][1], 0)

    async def test_shutdown_releases_and_rejects_stale_producer(self):
        target = await self.listen(self.space)
        await self.play(target)
        await self.engine.stop()
        with self.assertRaises(RuntimeError):
            await target.push(self.beat)
