"""Speech control is available without an HTTP server or an audio provider."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime, SpeechActivation
from govee_h6870.engine.runtime import EngineNotRunningError


class TestRuntimeSpeech(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entry = {"driver": "virtual", "device_id": "desk", "pixel_count": 37}
        cfg = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, devices=[self.entry],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(cfg))
        self.device = self.engine.devices["desk"]
        self.group = await self.engine.create_group(name="Room", member_ids=["desk"])

    async def test_arm_and_disarm_are_detached_and_tokens_belong_to_one_announcement(self):
        for target in (self.device, self.group):
            first: SpeechActivation = await target.arm_speech(" Santa ")
            self.assertEqual(first["state"]["speech_mood"], "santa")
            self.assertNotIn("token", first["state"])
            first["state"]["rgb"].clear()
            second = await target.arm_speech("unknown")
            self.assertNotEqual(first["token"], second["token"])
            retained = await target.disarm_speech(token=first["token"])
            self.assertEqual(retained, second["state"])
            self.assertEqual(retained["speech_mood"], "cheerful")
            self.assertEqual(len(retained["rgb"]), 3)
            ended = await target.disarm_speech(token=second["token"])
            self.assertFalse(ended["speech_active"])
            ended["rgb"].clear()
            self.assertEqual(len((await target.snapshot())["rgb"]), 3)
            await target.arm_speech()
            self.assertFalse((await target.disarm_speech())["speech_active"])

    async def test_concurrent_callers_receive_their_own_token(self):
        for target in (self.device, self.group):
            arms = await asyncio.gather(target.arm_speech("santa"), target.arm_speech("sleepy"))
            active = (await target.snapshot())["speech_mood"]
            current, stale = sorted(arms, key=lambda arm: arm["state"]["speech_mood"] != active)
            self.assertEqual({a["state"]["speech_mood"] for a in arms}, {"santa", "sleepy"})
            self.assertEqual((await target.disarm_speech(token=stale["token"]))["speech_mood"], active)
            self.assertFalse((await target.disarm_speech(token=current["token"]))["speech_active"])

    async def test_invalid_inputs_do_not_replace_active_speech(self):
        for target in (self.device, self.group):
            arm = await target.arm_speech("sleepy")
            for ttl in (True, "5", float("nan"), float("inf"), 10**400):
                with self.assertRaises(ValueError):
                    await target.arm_speech(ttl_s=ttl)
            with self.assertRaises(ValueError):
                await target.arm_speech(mood=[])
            with self.assertRaises(ValueError):
                await target.disarm_speech(token=7)
            self.assertEqual(await target.snapshot(), arm["state"])

    async def test_silent_expiry_publishes_even_after_a_snapshot(self):
        for kind, target in (("device", self.device), ("group", self.group)):
            async with self.engine.events() as events, asyncio.timeout(3):
                await anext(events)
                with patch("govee_h6870.engine.speech.time") as clock:
                    clock.monotonic.return_value = 10.0
                    await target.arm_speech("santa", ttl_s=1)
                    self.assertTrue((await anext(events))[kind]["speech_active"])
                    # The lifetime is clamped to at least five seconds.
                    clock.monotonic.return_value = 14.9
                    self.assertTrue((await target.snapshot())["speech_active"])
                    clock.monotonic.return_value = 15.1
                    self.assertFalse((await target.snapshot())["speech_active"])
                    expired = await anext(events)
                    self.assertEqual(expired["type"], kind + "_update")
                    self.assertFalse(expired[kind]["speech_active"])
                    self.assertNotIn("token", expired[kind])

    async def test_removal_and_replacement_invalidate_both_handles_and_tokens(self):
        for target in (self.group, self.device):
            old = await target.arm_speech()
            await target.remove()
            if target is self.group:
                new = await self.engine.create_group(name="Room", member_ids=["desk"], group_id=target.id)
            else:
                new = await self.engine.add_device(self.entry)
            self.assertEqual(new.id, target.id)
            current = await new.arm_speech("sleepy")
            with self.assertRaises(KeyError):
                await target.arm_speech()
            with self.assertRaises(KeyError):
                await target.disarm_speech()
            self.assertEqual(await new.disarm_speech(token=old["token"]), current["state"])

    async def test_stop_rejects_new_speech_operations(self):
        await self.engine.stop()
        for target in (self.device, self.group):
            with self.assertRaises(EngineNotRunningError):
                await target.arm_speech()
            with self.assertRaises(EngineNotRunningError):
                await target.disarm_speech()
