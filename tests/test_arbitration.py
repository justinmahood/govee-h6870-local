"""Exercise physical strand ownership with real renderers and fake LAN clients."""

import asyncio
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from wavefront.bridges.sendspin import SendspinVisualizerBridge
from wavefront.bridges.wled import WledBridge
from wavefront.effects.audio import AudioState
from wavefront.engine.arbiter import SYNC_POLICIES, FrameArbiter, FrameSource
from wavefront.engine.device_manager import DeviceManager
from wavefront.protocol import LED_COUNT

FRAME = [(10, 20, 30)] * LED_COUNT


class TestSourcePolicy(unittest.TestCase):
    def test_speech_downgrade_preserves_expiry_and_prunes_hidden_leases(self):
        arbiter = FrameArbiter()
        speech = FrameSource.music("sendspin", speech=True)
        self.assertTrue(arbiter.try_acquire(speech, now=1, ttl_s=2))
        self.assertTrue(arbiter.downgrade_speech(FrameSource.music("sendspin"), now=2))
        self.assertFalse(arbiter.holds_speech(speech, now=2))
        self.assertFalse(arbiter.has_lease(speech, now=3))
        self.assertTrue(arbiter.try_acquire(speech, now=4))
        self.assertTrue(arbiter.release(speech, now=5))
        self.assertTrue(arbiter.try_acquire(speech, now=6))
        self.assertFalse(arbiter.holds_speech(speech, now=9))

    def test_custom_priorities_cannot_reenable_an_excluded_transport(self):
        arbiter = FrameArbiter(SYNC_POLICIES["wled_ddp"])
        for request in ("sendspin", FrameSource.music("sendspin", "pair")):
            self.assertFalse(arbiter.can_accept(request, custom_priority=25))
            self.assertFalse(arbiter.try_acquire(request, custom_priority=25))
        self.assertTrue(arbiter.try_acquire("local_mic", custom_priority=25))

    def test_equal_priority_display_lease_survives_compatible_policy_change_until_expiry(self):
        arbiter = FrameArbiter()
        first = FrameSource.music("wled", "first")
        second = FrameSource.music("wled", "second")
        self.assertTrue(arbiter.try_acquire(first, now=100, ttl_s=2))
        self.assertFalse(arbiter.set_policy(SYNC_POLICIES["wled_ddp"], now=101))
        self.assertFalse(arbiter.can_accept(second, now=101))
        self.assertFalse(arbiter.try_acquire(second, now=101))
        self.assertTrue(arbiter.try_acquire(second, now=102))
        self.assertEqual(arbiter.active_source(now=102), second.session_id)


class TestMusicRouting(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        clients = self.enterContext(patch("wavefront.engine.builtin_drivers.GoveeLanClient"))
        self.enterContext(patch("wavefront._h6870_output.time.sleep"))
        self.clients = [Mock(), Mock(), Mock()]
        for client in self.clients:
            client.get_status.return_value = {"onOff": 1}
        clients.side_effect = self.clients
        self.manager = DeviceManager({}, self.folder)
        self.addCleanup(self.manager.close_all)
        self.left, self.right = [self.manager._add_device(f"192.0.2.{n}") for n in (1, 2)]
        self.pair = self.make_display("pair", self.left, self.right)
        self.audio = AudioState(loudness=0.8, playing=True)

    def make_display(self, name, *members):
        data = self.manager.register_display(name=name, member_ids=[d.id for d in members])
        return data

    def route_audio(self, source="sendspin"):
        return self.manager.push_display_audio(self.audio, source, time.monotonic())

    def sendspin_tick(self):
        bridge = SendspinVisualizerBridge(self.manager, "ws://unused", "test", self.folder, enabled=False)
        bridge.streaming = True
        bridge._last_frame_rx_t = time.monotonic()
        with patch.object(bridge, "_consume_due_frames", side_effect=lambda: setattr(bridge, "_stop", True)):
            asyncio.run(bridge._render_loop())

    def test_member_off_vetoes_both_bridges_and_preserves_slice(self):
        self.left.apply_command({"sync_source": "off"})
        for source in ("sendspin", "wled_audiosync"):
            with self.subTest(source=source), patch.object(
                self.pair._music_engine_for(source), "render", return_value=[(0, 0, 0)] * LED_COUNT + FRAME
            ):
                self.assertEqual(self.route_audio(source), {self.right.id})
                self.assertEqual(self.clients[1].razer_colors.call_args.args[0][0], FRAME[0])
                self.manager.push_music_audio(self.audio, source, time.monotonic())
                self.manager.release_source(source)
        self.left.push_external_ddp_frame(FRAME)
        self.clients[0].razer_colors.assert_not_called()
        self.assertIsNone(self.left._owner)

    def test_individual_speech_receives_real_bridge_tick_and_rejoins_display(self):
        self.left.arm_speech("santa")
        self.sendspin_tick()
        self.assertEqual(self.left.effect, "Speaking: santa")
        self.assertEqual(self.right.effect, self.pair.effect)
        self.assertEqual([c.razer_colors.call_count for c in self.clients[:2]], [1, 1])
        self.left.disarm_speech()
        self.assertEqual(self.route_audio(), {self.left.id, self.right.id})
        self.assertEqual(self.left.effect, self.pair.effect)
        self.manager.release_source("sendspin")
        self.assertEqual((self.left.mode, self.right.mode), ("color", "color"))

    def test_display_off_leaves_members_eligible_for_direct_input(self):
        self.pair.apply_command({"sync_source": "off"})
        self.sendspin_tick()
        self.assertEqual((self.left._owner, self.right._owner), ("sendspin", "sendspin"))
        self.manager.release_source("sendspin")
        self.left.push_external_ddp_frame(FRAME)
        self.assertEqual(self.left._owner, "ddp")

    def test_wled_falls_back_only_for_a_member_that_declined_the_display_frame(self):
        bridge = WledBridge(self.manager, enabled=False)
        bridge._audiosync_active = True
        bridge._audiosync_last_rx = time.monotonic()
        with (
            patch.object(self.left, "push_display_frame", return_value=False),
            patch("wavefront.bridges.wled.asyncio.sleep", side_effect=lambda _: setattr(bridge, "_stop", True)),
        ):
            asyncio.run(bridge._audiosync_render_loop())
        self.assertEqual(self.left._owner, "wled_audiosync")
        self.assertEqual(self.right.effect, self.pair.effect)
        self.assertEqual([c.razer_colors.call_count for c in self.clients[:2]], [1, 1])

    def test_mapper_starting_during_render_vetoes_delivery(self):
        def start_mapping(*args, **kwargs):
            self.left.mapper_show_pattern("all", arm=True)
            self.clients[0].reset_mock()
            return FRAME * 2

        with patch.object(self.pair._music_engine_for("sendspin"), "render", side_effect=start_mapping):
            self.assertEqual(self.route_audio(), {self.right.id})
        self.clients[0].razer_colors.assert_not_called()
        self.assertEqual(self.left._owner, "mapper")

    def test_overlap_speech_and_mapper_route_each_member_once(self):
        third = self.manager._add_device("192.0.2.3")
        other = self.make_display("other", self.right, third)
        third.mapper_show_pattern("all", arm=True, source="mapper:test")
        self.clients[2].reset_mock()
        other.arm_speech("santa")
        self.assertEqual(self.route_audio(), {self.left.id, self.right.id})
        self.assertEqual([c.razer_colors.call_count for c in self.clients], [1, 1, 0])
        self.assertEqual(self.left.effect, self.pair.effect)
        self.assertEqual(self.right.effect, "Speaking (other): santa")
        self.assertEqual(third._owner, "mapper:test")
        self.manager.release_source("sendspin")
        third.mapper_show_pattern("release", source="mapper:test")
        self.assertEqual([d.mode for d in (self.left, self.right, third)], ["color"] * 3)

    def test_policy_change_revokes_hidden_display_lease(self):
        self.route_audio()
        self.left.push_designer_frame(FRAME)
        self.left.apply_command({"sync_source": "off"})
        self.right.apply_command({"sync_source": "wled_ddp"})
        self.assertEqual(self.left._owner, "designer")
        self.assertIsNone(self.right._owner)
        self.left.release_realtime_source("designer")
        self.assertIsNone(self.left._owner)
        self.assertEqual(self.route_audio(), set())
        self.assertEqual(self.pair.mode, "off")
        self.assertEqual(self.route_audio("wled"), {self.right.id})

    def test_ddp_beats_display_audiosync_but_yields_to_sendspin(self):
        self.left.push_external_ddp_frame(FRAME)
        self.assertEqual(self.route_audio("wled_audiosync"), {self.right.id})
        self.assertEqual(self.route_audio(), {self.left.id, self.right.id})
        self.pair.apply_command({"sync_source": "wled_ddp"})
        self.assertEqual(self.left._owner, "ddp")
        self.pair.apply_command({"sync_source": "off"})
        self.assertIsNone(self.right._owner)

    def test_mixed_member_policies_and_handoff_keep_display_status_stable(self):
        self.right.apply_command({"sync_source": "wled_ddp"})
        self.assertEqual(self.route_audio(), {self.left.id})
        self.assertEqual(self.route_audio("wled"), {self.right.id})
        self.assertEqual(self.pair.effect, self.left.effect)
        self.manager.release_source("sendspin")
        self.assertIsNone(self.left._owner)
        self.assertEqual(self.pair.effect, self.right.effect)
        self.manager.release_source("wled")
        self.assertEqual(self.pair.mode, "off")
        self.assertEqual(self.right.mode, "color")

    def test_expired_individual_speech_yields_to_display_speech_then_off(self):
        self.left.apply_command({"sync_source": "off"})
        self.right.apply_command({"on": False})
        self.pair.arm_speech("cheerful")
        self.left.arm_speech("santa")
        self.sendspin_tick()
        self.assertEqual(self.left.effect, "Speaking: santa")
        self.assertEqual(self.right.effect, "Speaking (pair): cheerful")
        self.left._speech_override["hard_expires_at"] = 0
        self.sendspin_tick()
        self.assertEqual(self.left.effect, self.right.effect)
        self.pair._speech_override["hard_expires_at"] = 0
        self.sendspin_tick()
        self.assertEqual((self.left.mode, self.right.mode), ("color", "off"))
        self.assertIsNone(self.left._owner)
        self.assertIsNone(self.right._owner)

    def test_display_speech_can_wake_strands_then_restore_manual_off_and_designer(self):
        self.left.apply_command({"on": False})
        self.right.apply_command({"sync_source": "off"})
        self.right.push_designer_frame(FRAME)
        self.pair.apply_command({"sync_source": "off"})
        self.pair.arm_speech("santa")
        self.assertEqual(self.route_audio(), {self.left.id, self.right.id})
        self.pair.disarm_speech()
        self.assertFalse(self.left.on)
        self.assertEqual(self.right._owner, "designer")
        self.right.release_realtime_source("designer")
        self.assertEqual(self.right.mode, "color")

    def test_continuous_sendspin_disarm_and_expiry_keep_razer_armed(self):
        for target in (self.pair, self.left):
            for expire in (False, True):
                with self.subTest(target=target.id, expire=expire):
                    self.manager.push_music_audio(self.audio, "sendspin", time.monotonic())
                    target.arm_speech("santa")
                    self.left._last_live_frame = self.right._last_live_frame = 0
                    self.manager.push_music_audio(self.audio, "sendspin", time.monotonic())
                    self.assertIn("Speaking", target.effect)
                    for client in self.clients:
                        client.reset_mock()
                    if expire:
                        target._speech_override["hard_expires_at"] = 0
                    else:
                        target.disarm_speech()
                    self.manager.push_music_audio(self.audio, "sendspin", time.monotonic())
                    for dev, client in zip((self.left, self.right), self.clients):
                        self.assertEqual(dev.mode, "music")
                        self.assertTrue(dev.effect.startswith("Music"))
                        client.razer_arm.assert_not_called()
                        client.set_color.assert_not_called()
                    self.manager.release_source("sendspin")

    def test_external_priority_with_manual_off_is_not_speech(self):
        for source in ("local_mic", "sendspin"):
            self.left.apply_command({"on": False, "sync_source": "off"})
            self.left.push_music_frame(FRAME, source=source, priority=25, allow_when_off=True)
            self.assertEqual(self.left._owner, source)
            self.assertFalse(self.left._arbiter.holds_speech(source))
            self.assertTrue(self.left._arbiter.can_accept(FrameSource("designer", "designer", override="designer")))
            self.left.release_realtime_source(source)

    def test_individual_speech_begun_mid_render_uses_direct_fallback(self):
        def arm(*args, **kwargs):
            self.left.arm_speech("santa")
            return FRAME * 2

        with patch.object(self.pair._music_engine_for("sendspin"), "render", side_effect=arm):
            self.manager.push_music_audio(self.audio, "sendspin", time.monotonic())
        self.assertEqual(self.left.effect, "Speaking: santa")
        self.assertEqual(self.right.effect, self.pair.effect)

    def test_disarm_notifies_while_mapper_or_designer_owns_strand(self):
        for mapper in (True, False):
            if not mapper:
                self.left.push_designer_frame(FRAME)
            self.left.arm_speech("santa")
            self.manager.push_music_audio(self.audio, "sendspin", time.monotonic())
            if mapper:
                self.left.mapper_show_pattern("all", arm=True)
            with patch.object(self.manager, "broadcast") as notify:
                self.left.disarm_speech()
                self.assertFalse(notify.call_args.args[1]["display"]["speech_active"])
            self.assertEqual(self.left._owner, "mapper" if mapper else "designer")
            self.left.release_realtime_source(self.left._owner)

    def test_overlap_respects_existing_display_until_expiry(self):
        third = self.manager._add_device("192.0.2.3")
        other = self.make_display("other", self.right, third)
        self.pair.apply_command({"sync_source": "off"})
        with patch("time.monotonic", return_value=100) as clock:
            self.route_audio()
            self.pair.apply_command({"sync_source": "sendspin"})
            self.route_audio()
            self.assertEqual(self.left.effect, self.pair.effect)
            self.assertEqual(self.right.effect, other.effect)
            clock.return_value = 103
            self.route_audio()
            self.assertEqual(self.right.effect, self.pair.effect)

    def test_mixed_renderers_and_batched_session_cleanup(self):
        self.right.apply_command({"sync_source": "wled_ddp"})
        self.route_audio()
        self.route_audio("wled")
        engines = self.pair._music_engines
        self.assertIsNot(engines["sendspin"], engines["wled_audiosync"])
        with patch.object(self.manager, "broadcast") as publish:
            self.pair.apply_command({"sync_source": "off"})
            # The saved assembly is off, but both powered strands returned
            # to solid color. Publish one update describing the actual lights.
            self.assertEqual(self.pair.mode, "off")
            self.assertEqual([c.args[1]["display"]["mode"] for c in publish.call_args_list
                              if c.args[0] == "live_display_update" and c.args[1]["display"]["id"] == self.pair.display_id], ["color"])
        self.pair.arm_speech()
        self.route_audio()
        self.pair.release_music_source("speech")
        self.assertEqual(self.pair.mode, "off")
        self.assertFalse(self.pair._music_sessions)

    def test_entire_canvas_declined_mid_render_retires_music(self):
        self.route_audio()
        # Changing the effect requires a new admission and a synchronous
        # eligibility result, even while the prior player is still active.
        self.pair.music_visualizer = "3D Sparkle Twinkle"

        def lose_targets(*args, **kwargs):
            self.left.apply_command({"on": False})
            self.right.apply_command({"on": False})
            return FRAME * 2
        with patch.object(self.pair._music_engine_for("sendspin"), "render", side_effect=lose_targets):
            self.assertFalse(self.route_audio())
        self.assertEqual(self.pair.mode, "off")
