"""Exercise optional recovery with a registered application driver and no LAN access."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, patch

from govee_h6870.engine import DeviceCapabilities, DeviceManager, DriverRegistry, RecoveryPlan
from govee_h6870.engine.recovery import observe_reply, plan_edit


class LevelPlan(RecoveryPlan):
    def observe(self, reported, *, command, final):
        return True

    def retry(self, driver):
        return False


class TestRecoveryPolicy(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.driver = Mock(pixel_count=2, reverse=False, capabilities=DeviceCapabilities(2, status_readback=True))
        self.driver.read_status.return_value = {"on": True, "brightness": 20, "rgb": [1, 2, 3]}
        self.policy = Mock(side_effect=lambda edit, previous: LevelPlan(edit, "brightness", edit.sent_at + 5))
        registry = DriverRegistry(builtins=())
        registry.register("panel", lambda cfg: self.driver, recovery=self.policy)
        self.manager = DeviceManager({}, folder, drivers=registry)
        self.addCleanup(self.manager.close_all)

    def panel(self):
        return self.manager.add_device({"driver": "panel", "device_id": "desk"})

    def test_write_only_driver_skips_policy_and_probes(self):
        self.driver.capabilities = DeviceCapabilities(2)
        device = self.panel()
        device.apply_command({"on": True, "brightness": 40})
        device.poll_status_once(after_command=True)
        self.driver.set_brightness.assert_called_once_with(40)
        self.driver.read_status.assert_not_called()
        self.policy.assert_not_called()

    def test_rejects_replaced_edit_unknown_or_unwritten_field_and_invalid_deadlines(self):
        device = self.panel()
        device.apply_command({"brightness": 40})
        plan = device._command_check
        for bad in (
            object(), replace(plan, edit=replace(plan.edit)), replace(plan, field="on"),
            replace(plan, field="solid"), replace(plan, deadline=True), replace(plan, deadline=Decimal("1")),
            replace(plan, deadline=float("inf")), replace(plan, deadline=float("nan")),
        ):
            with self.subTest(bad=bad), self.assertLogs("govee_h6870.engine.recovery", "ERROR"):
                self.assertIsNone(plan_edit(lambda *_: bad, plan.edit, device.reported_state))

    def test_mutated_deadline_cannot_authorize_retry(self):
        device = self.panel()
        for invalid in (float("nan"), float("inf"), True, Decimal("1e30"), "later"):
            with self.subTest(deadline=invalid):
                device.apply_command({"brightness": 40})
                plan = device._command_check

                def observe(*args, **kwargs):
                    plan.deadline = invalid
                    return True

                plan.observe = observe
                plan.retry = Mock()
                self.assertFalse(device.poll_status_once(after_command=True, final_attempt=True))
                device._recover_command(device._readback_generation, lambda: True)
                plan.retry.assert_not_called()
                self.assertIsNone(device._command_check)

    def test_bad_observation_truth_value_and_broken_plan_cannot_escape(self):
        device = self.panel()
        device.apply_command({"brightness": 40})
        plan = device._command_check
        result = MagicMock()
        result.__bool__.side_effect = ValueError("invalid result")

        def observe(*args, **kwargs):
            del plan.edit
            return result

        plan.observe = observe
        with self.assertLogs("govee_h6870.engine.recovery", "ERROR"):
            self.assertFalse(device.poll_status_once(after_command=True, final_attempt=True))
        result.__bool__.assert_called_once()
        self.assertIsNone(device._command_check)

    def test_late_confirmation_gets_a_copy_and_errors_cancel_recovery(self):
        device = self.panel()
        device.apply_command({"brightness": 40})
        plan = device._command_check
        prior = replace(plan.edit, brightness=30)

        def fail(edit, reply):
            reply["rgb"][0] = 255
            raise ValueError("failed confirmation")

        plan.confirm_previous = fail
        with self.assertLogs("govee_h6870.engine.recovery", "ERROR"):
            self.assertFalse(observe_reply(plan, device.reported_state, command=True, final=False, prior=prior))
        self.assertEqual(device.reported_state["rgb"], [1, 2, 3])

    def test_failed_or_declined_retry_consumes_attempt_without_verification(self):
        device = self.panel()
        for error in (None, OSError("failed retry")):
            with self.subTest(error=error):
                device.apply_command({"brightness": 40})
                generation = device._readback_generation
                retry = device._command_check.retry = Mock(return_value=False, side_effect=error)
                self.assertFalse(device.poll_status_once(after_command=True, final_attempt=True))
                if error:
                    with self.assertRaisesRegex(OSError, "failed retry"):
                        device._recover_command(generation, lambda: True)
                else:
                    device._recover_command(generation, lambda: True)
                device._recover_command(generation, lambda: True)
                retry.assert_called_once_with(self.driver)
                self.assertEqual(device._readback_generation, generation)

    def test_same_owner_restart_drops_pending_edit_even_without_an_armed_retry(self):
        device = self.panel()
        frame = [(1, 2, 3)] * 2
        with patch("govee_h6870.engine.device_manager.time") as clock, patch("govee_h6870.engine.arbiter.time", clock):
            for start, armed in ((100, True), (110, False)):
                with self.subTest(armed=armed):
                    clock.monotonic.return_value = start
                    device.push_external_ddp_frame(frame)
                    device.apply_command({"brightness": 40})
                    if not armed:
                        device.apply_command({"speed": 50})
                    self.assertEqual(device._command_check is not None, armed)
                    self.assertIsNotNone(device._pending_edit)
                    clock.monotonic.return_value = start + 3.1
                    device.push_external_ddp_frame(frame)
                    self.assertIsNone(device._pending_edit)
                    self.assertIsNone(device._command_check)

    def test_in_flight_reply_cannot_confirm_an_edit_from_an_expired_stream(self):
        device = self.panel()
        frame = [(1, 2, 3)] * 2
        with patch("govee_h6870.engine.device_manager.time") as clock, patch("govee_h6870.engine.arbiter.time", clock):
            clock.monotonic.return_value = 100
            device.push_external_ddp_frame(frame)
            device.apply_command({"brightness": 40})
            prior = device._pending_edit
            confirm = Mock()

            def restart():
                clock.monotonic.return_value = 104
                device.push_external_ddp_frame(frame)
                device.apply_command({"brightness": 50})
                device._command_check.confirm_previous = confirm
                return {"on": True, "brightness": 40}

            self.driver.read_status.side_effect = restart
            self.assertIsNone(device.poll_status_once(after_command=True))
            self.assertNotEqual(prior.lease_id, device._pending_edit.lease_id)
            confirm.assert_not_called()
            self.assertIsNotNone(device._command_check)
