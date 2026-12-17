"""T28. Host-supplied audio changes a program's samples without granting control."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from wavefront.engine import AudioState, EngineRuntime, LayoutConflictError, RuntimeConfig
from wavefront.rendering.composer import STARTER_TEMPLATES

FEED = "test_line_in"
QUIET = AudioState(playing=True)
BEAT = AudioState(playing=True, bass=1, peak_flash=1)


class TestInputProviders(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config = RuntimeConfig(data_dir=Path(self.enterContext(TemporaryDirectory())), auto_discover=False,
                               devices=[dict(driver="virtual", device_id=k, pixel_count=12) for k in ("a", "b")])
        self.runtime = EngineRuntime(config)
        self.runtime.register_audio_provider(FEED, "Line in")
        with self.assertRaisesRegex(ValueError, "already registered"):
            self.runtime.register_audio_provider(FEED, "Duplicate")
        await self.enterAsyncContext(self.runtime)
        for target in self.runtime.devices.values():
            await target.command({"sync_source": "off", "rgb": [40, 80, 120], "brightness": 100})
        self.template = next(t for t in STARTER_TEMPLATES if t["name"] == "Candy Cane Vortex")
        await self.runtime.save_preset(self.template)
        self.plan = await self.runtime.compile_display("device:a")
        self.preset, = [key for key, p in self.plan.presets if p.name == self.template["name"]]
        self.clock = self.enterContext(patch("wavefront.engine.playback.time"))
        self.inputs = self.enterContext(patch("wavefront.engine.inputs.time"))
        self.tick(0)
        self.a = self.runtime.devices["a"]
        self.b = self.runtime.devices["b"]

    def tick(self, t):
        self.clock.monotonic.return_value = self.inputs.monotonic.return_value = 100. + t

    async def play(self, effect, provider="sendspin", target="a"):
        return await self.runtime.start_display("device:" + target, revision=self.plan.revision,
                                                effect=effect, inputs={"audio": provider})

    async def wait(self, key, state="playing", after=-1):
        async with asyncio.timeout(3):
            while True:
                sessions = (await self.runtime.playback_status())["sessions"]
                for s in sessions:
                    if s["session_id"] == key and s["state"] == state and min(s["frames"].values()) > after:
                        return s
                await asyncio.sleep(.005)

    async def test_optional_matches_reference_across_switches_without_restarting(self):
        async with self.runtime.audio_input() as sendspin, self.runtime.audio_input(FEED) as other:
            await other.push(BEAT)
            self.assertEqual((await self.runtime.snapshot())["active_runs"], [])
            self.assertEqual(await self.a.virtual_frame(), ((40, 80, 120),) * 12)
            session = await self.play(self.preset)
            key = session["session_id"]
            await self.wait(key)
            original = (await self.a.snapshot())["control"]
            self.assertEqual(original["mode"], "direct")
            reference = self.plan.renderer(self.preset)
            self.assertEqual(await self.a.virtual_frame(), tuple(reference(0)))
            device = self.runtime.manager.devices["a"]
            baseline = device._baseline
            start_revision = device._control_revision
            with patch.object(device._output, "stop_stream", wraps=device._output.stop_stream) as stop:
                for t, provider, audio in ((1, "sendspin", QUIET), (2, FEED, BEAT), (3, "sendspin", QUIET),
                                           (4, None, None)):
                    binding = {"audio": provider} if provider else {}
                    changed = await self.runtime.update_inputs(key, inputs=binding, if_control=original["guard"])
                    self.assertEqual(changed["inputs"], binding)
                    self.assertEqual(changed["session_id"], key)
                    await sendspin.push(QUIET)
                    await other.push(BEAT)
                    before = (await self.runtime.playback_status())["frames"]["a"]
                    self.tick(t)
                    await self.wait(key, after=before + 1)
                    # Each new provider starts with a fresh envelope, retaining animation phase.
                    reference.reset_audio()
                    self.assertEqual(await self.a.virtual_frame(), tuple(reference.sample(t, audio)))
                    self.assertIs(device._baseline, baseline)
                    self.assertEqual(device._control_revision, start_revision)
                    self.assertEqual((await self.a.snapshot())["control"], original)
                stop.assert_not_called()
            await self.runtime.stop_playback(key)

    async def test_required_input_isolated_rebind_rejects_queued_beats_and_resumes(self):
        async with self.runtime.audio_input() as sendspin, self.runtime.audio_input(FEED) as other:
            first = (await self.play("Bass Pulse"))["session_id"]
            peer = (await self.play("Bass Pulse", target="b"))["session_id"]
            await self.wait(first, "waiting")
            await sendspin.push(BEAT)
            await self.wait(first)
            await self.wait(peer)
            player = self.runtime._playback
            session = player._lookup(first)
            old = session.subscription
            self.assertEqual(len(player._listeners("sendspin")), 2)
            self.tick(.25)
            await self.runtime.update_inputs(first, inputs={"audio": FEED}, if_control=first)
            self.assertEqual([s.source.session_id for s, _ in player._listeners("sendspin")], [peer])
            self.assertEqual(session.feed(old, BEAT, 100.25), set())
            await other.push(QUIET)
            await sendspin.push(QUIET)
            self.tick(.5)
            await sendspin.push(BEAT)
            await sendspin.release()
            await self.wait(peer, "waiting")
            active = await self.wait(first)
            self.assertEqual(active["inputs"], {"audio": FEED})
            self.assertEqual(await self.b.virtual_frame(), ((40, 80, 120),) * 12)
            await other.release()
            await self.wait(first, "waiting")
            self.assertEqual(await self.a.virtual_frame(), ((40, 80, 120),) * 12)
            await self.runtime.update_inputs(first, inputs={"audio": "sendspin"}, if_control=first)
            self.assertEqual(session.feed(old, BEAT, 100.5), set())
            self.assertEqual(session.feed(session.subscription, BEAT, 100.1), set())
            self.assertEqual(session._state, "waiting")
            await sendspin.push(QUIET)
            await self.wait(first)
            await self.wait(peer)
            self.assertEqual(await self.a.virtual_frame(), await self.b.virtual_frame())
            self.tick(3.5)
            await self.wait(first, "waiting")
            await self.runtime.stop_playback(first)
            await sendspin.push(BEAT)
            await self.wait(peer)
            self.assertEqual(len(player._listeners("sendspin")), 1)
            self.assertEqual(await self.a.virtual_frame(), ((40, 80, 120),) * 12)
            await self.runtime.stop_playback(peer)

    async def test_direct_switch_and_stop_leave_automatic_peer_advancing(self):
        # The installation uses target-only Hue lights alongside a Govee
        # tree that accepts automatic WLED AudioSync on the same feed.
        await self.a.command({"sync_source": "sendspin_targets"})
        await self.b.command({"sync_source": "sendspin"})
        async with self.runtime.audio_input("wled_audiosync") as wled:
            session = await self.play("3D Spectrum", "wled_audiosync")
            key = session["session_id"]
            await wled.push(BEAT)
            direct = await self.wait(key)
            peer = self.runtime.manager.devices["b"]._live_output
            self.assertIsNotNone(peer)
            for t, feed in ((.5, "sendspin"), (1., "wled_audiosync")):
                self.tick(t)
                result = await self.runtime.update_inputs(key, inputs={"audio": feed},
                                                          if_control=session["input_guard"])
                self.assertEqual(result["state"], "playing")
                self.assertEqual(result["session_id"], key)
                await wled.push(QUIET)
                direct = await self.wait(key, after=direct["frames"]["a"])
                self.assertEqual(direct["inputs"], {"audio": feed})
                self.assertIsNone((await self.a.snapshot())["live_sync_delivery"])
                self.assertIs(self.runtime.manager.devices["b"]._live_output, peer)
            await self.runtime.stop_playback(key)
            count = peer.stats.frames
            async with asyncio.timeout(1):
                while peer.stats.frames == count:
                    await asyncio.sleep(.01)
            self.assertEqual(await self.a.virtual_frame(), ((40, 80, 120),) * 12)
            self.assertEqual((await self.b.snapshot())["mode"], "music")
        self.assertEqual(await self.b.virtual_frame(), ((40, 80, 120),) * 12)

    async def test_invalid_bindings_drain_and_producer_reopen(self):
        with self.assertRaisesRegex(ValueError, "does not accept"):
            await self.play("3D: Rings")
        with self.assertRaises(ValueError):
            await self.play("Bass Pulse", "missing")
        key = (await self.play("Bass Pulse", FEED))["session_id"]
        async with self.runtime.audio_input(FEED) as producer:
            self.assertTrue(next(p for p in self.runtime.audio_providers() if p["id"] == FEED)["available"])
            with self.assertRaises(RuntimeError):
                async with self.runtime.audio_input(FEED):
                    self.fail("two producers")
            await producer.push(QUIET)
            await self.wait(key)
            for invalid in ({}, {"audio": "missing"}, {"audio": []}, {"pixels": FEED}):
                with self.assertRaises(ValueError):
                    await self.runtime.update_inputs(key, inputs=invalid, if_control=key)
            with self.assertRaises(LayoutConflictError):
                await self.runtime.update_inputs(key, inputs={"audio": "sendspin"}, if_control="old")
            self.assertEqual((await self.wait(key))["inputs"], {"audio": FEED})
        await self.wait(key, "waiting")
        async with self.runtime.audio_input(FEED) as fresh:
            with self.assertRaises(RuntimeError):
                await producer.push(BEAT)
            await fresh.push(QUIET)
            await self.wait(key)
            await self.runtime.stop()
            self.assertFalse(any(p["available"] for p in self.runtime.audio_providers()))
            self.assertFalse(self.runtime._playback._listeners(FEED))
