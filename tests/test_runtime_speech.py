"""Speech control is available without an HTTP server or an audio provider."""

import asyncio
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from govee_h6870.engine import EngineConfig, EngineRuntime, SpeechActivation
from govee_h6870.engine.runtime import EngineNotRunningError
from govee_h6870.rendering.audio import AudioState


class TestRuntimeSpeech(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entry = {"driver": "virtual", "device_id": "desk", "pixel_count": 37}
        cfg = EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, devices=[self.entry],
        )
        self.engine = await self.enterAsyncContext(EngineRuntime(cfg))
        self.device = self.engine.devices["desk"]
        self.display = await self.engine.assemble_display(name="Room", member_ids=["desk"])

    async def test_arm_and_disarm_are_detached_and_tokens_belong_to_one_announcement(self):
        for target in (self.device, self.display):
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
        for target in (self.device, self.display):
            arms = await asyncio.gather(target.arm_speech("santa"), target.arm_speech("sleepy"))
            active = (await target.snapshot())["speech_mood"]
            current, stale = sorted(arms, key=lambda arm: arm["state"]["speech_mood"] != active)
            self.assertEqual({a["state"]["speech_mood"] for a in arms}, {"santa", "sleepy"})
            self.assertEqual((await target.disarm_speech(token=stale["token"]))["speech_mood"], active)
            self.assertFalse((await target.disarm_speech(token=current["token"]))["speech_active"])

    async def test_invalid_inputs_do_not_replace_active_speech(self):
        for target in (self.device, self.display):
            arm = await target.arm_speech("sleepy")
            for ttl in (True, False, None, "5", float("nan"), float("inf"), float("-inf"), 10**400):
                with self.assertRaises(ValueError):
                    await target.arm_speech(ttl_s=ttl)
            with self.assertRaises(ValueError):
                await target.arm_speech(mood=[])
            with self.assertRaises(ValueError):
                await target.disarm_speech(token=7)
            self.assertEqual(await target.snapshot(), arm["state"])

    async def test_synchronous_speech_validates_lifetime_and_stops_on_close(self):
        manager = self.engine.manager
        device, display = manager.devices["desk"], manager.displays[self.display.display_id]
        for target in (display, device):
            target.arm_speech("sleepy")
            for ttl in (float("nan"), float("-inf"), float("inf"), 10**400, False, None):
                with self.assertRaises(ValueError):
                    target.arm_speech("santa", ttl)
            self.assertEqual(target.active_speech_mood(), "sleepy")
        await self.engine.stop()
        with patch.object(device, "_notify") as changed, patch.object(display, "_on_runtime_change") as updated:
            for target in (display, device):
                self.assertIsNone(target.active_speech_mood())
                self.assertFalse(target.arm_speech()["speech_active"])
                self.assertFalse(target.disarm_speech()["speech_active"])
            device.expire_speech()
            self.assertIsNone(display.prepare_speech())
            changed.assert_not_called()
            updated.assert_not_called()

    async def test_foreign_loop_cannot_arm_or_disarm(self):
        for target in (self.device, self.display):
            first = await target.arm_speech("santa")
            for call in (target.arm_speech, target.disarm_speech):
                with self.assertRaisesRegex(RuntimeError, "loop"):
                    await asyncio.to_thread(asyncio.run, call())
            self.assertEqual(await target.snapshot(), first["state"])

    async def test_upper_lifetime_and_token_checks_before_next_maintenance_tick(self):
        for target in (self.device, self.display):
            raw = self.engine.manager.devices["desk"] if target is self.device else self.engine.manager.displays[target.display_id]
            # Pause just the automatic expiry for deterministic pre-tick reads.
            with (
                patch("govee_h6870.engine.speech.time") as clock,
                patch("govee_h6870.engine.device_manager.H6870Device.expire_speech"),
                patch("govee_h6870.engine.display_runtime.ManagedDisplay.prepare_speech"),
            ):
                clock.monotonic.return_value = 10.0
                stale = await target.arm_speech()
                current = await target.arm_speech("sleepy", ttl_s=200)
                clock.monotonic.return_value = 129.9
                self.assertTrue((await target.disarm_speech(token=""))["speech_active"])
                clock.monotonic.return_value = 130.1
                self.assertFalse((await target.disarm_speech(token=stale["token"]))["speech_active"])
                self.assertEqual(raw._speech_override["token"], current["token"])
                self.assertFalse((await target.disarm_speech(token=current["token"]))["speech_active"])
                self.assertIsNone(raw._speech_override)

    async def test_calibration_preempts_speech_and_expiry_restores_custom_music(self):
        lan = self.enterContext(patch("govee_h6870.engine.builtin_drivers.GoveeLanClient"))
        lan.return_value.get_status.return_value = {"onOff": 1}
        target = await self.engine.add_lan_address("192.0.2.1")
        await self.engine.save_preset({"name": "Wave", "category": "music", "layers": [{"generator": "wave"}]})
        await target.command({"music_visualizer": "Wave"})
        audio = AudioState(playing=True, loudness=0.7, mids=0.8)
        push = self.engine.manager.push_music_audio
        with patch("govee_h6870.engine.speech.time") as clock:
            clock.monotonic.return_value = time.monotonic()
            await target.show_calibration_pattern("off", arm=True)
            await target.arm_speech("santa")
            await asyncio.to_thread(push, audio, "sendspin", time.monotonic())
            self.assertEqual((await target.snapshot())["mode"], "mapper")
            await target.show_calibration_pattern("release")
            await asyncio.to_thread(push, audio, "sendspin", time.monotonic())
            self.assertEqual((await target.snapshot())["effect"], "Speaking: santa")
            async with self.engine.events() as events, asyncio.timeout(3):
                await anext(events)
                clock.monotonic.return_value += 26
                async for event in events:
                    state = event.get("display", {})
                    if state.get("id") == target.display_id and not state["speech_active"]:
                        self.assertEqual(state["effect"], "Music: Wave")
                        break

    async def test_silent_expiry_publishes_even_after_a_snapshot(self):
        async def speech_change(events, display_id, *, active):
            # The member's expiry can queue a display refresh during the next
            # subscription's initial snapshot. Wait for the transition under test.
            async for event in events:
                state = event.get("display", {})
                if state.get("id") == display_id and state["speech_active"] is active:
                    return event
            self.fail("Event stream ended before the speech transition")

        for target in (self.device, self.display):
            async with self.engine.events() as events, asyncio.timeout(3):
                await anext(events)
                with patch("govee_h6870.engine.speech.time") as clock:
                    clock.monotonic.return_value = 10.0
                    await target.arm_speech("santa", ttl_s=1)
                    armed = await speech_change(events, target.display_id, active=True)
                    self.assertEqual(armed["type"], "live_display_update")
                    self.assertEqual(armed["display"]["speech_mood"], "santa")
                    # The lifetime is clamped to at least five seconds.
                    clock.monotonic.return_value = 14.9
                    self.assertTrue((await target.snapshot())["speech_active"])
                    clock.monotonic.return_value = 15.1
                    self.assertFalse((await target.snapshot())["speech_active"])
                    expired = await speech_change(events, target.display_id, active=False)
                    self.assertEqual(expired["type"], "live_display_update")
                    self.assertFalse(expired["display"]["speech_active"])
                    self.assertNotIn("token", expired["display"])

    async def test_removal_and_replacement_invalidate_both_handles_and_tokens(self):
        for target in (self.display, self.device):
            old = await target.arm_speech()
            await target.remove()
            if target is self.display:
                new = await self.engine.assemble_display(name="Room", member_ids=["desk"], local_id=target.id)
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
        for target in (self.device, self.display):
            with self.assertRaises(EngineNotRunningError):
                await target.arm_speech()
            with self.assertRaises(EngineNotRunningError):
                await target.disarm_speech()
