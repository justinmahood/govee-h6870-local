"""Reconciliation without a device manager, transport, clock delays or scheduler."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from govee_h6870.devices import DeviceCapabilities
from govee_h6870.engine.readback import ReadbackState, read_status


class TestReadback(unittest.TestCase):
    def setUp(self):
        caps = DeviceCapabilities(2, kelvin_range=(2000, 5000), status_readback=True)
        self.target = SimpleNamespace(
            capabilities=caps, on=True, brightness=42, mode="color", rgb=[1, 2, 3], kelvin=3000,
        )
        self.state = ReadbackState(caps)

    def probe(self, reply, **options):
        return self.state.record(self.state.generation, reply, self.target, after_command=True, **options)

    def test_validates_the_entire_reply_and_detaches_color(self):
        driver = Mock()
        raw = {"on": True, "rgb": [1, 2, 3], "extra": 10}
        driver.read_status.return_value = raw
        reply = read_status(driver)
        raw["rgb"][0] = 17
        self.assertEqual(reply, {"on": True, "rgb": [1, 2, 3]})
        for bad in (
            None, ["on"], {}, {"on": 1}, {"on": True, "rgb": [1, 2, True]},
            {"on": True, "rgb": [1, 2, 256]}, {"on": True, "rgb": [1, 2]},
            {"on": True, "brightness": 0}, {"on": True, "brightness": 101}, {"on": True, "kelvin": -1},
        ):
            with self.subTest(bad=bad):
                driver.read_status.return_value = bad
                self.assertIsNone(read_status(driver))
        driver.read_status.side_effect = TimeoutError
        self.assertIsNone(read_status(driver))

    def test_superseded_final_reply_cannot_publish_or_clear_a_burst(self):
        self.state.queue("solid", on=True)
        generation = self.state.generation
        self.state.queue("brightness", on=True)
        for reply in ({"on": True, "rgb": [1, 2, 3]}, None):
            result = self.state.record(generation, reply, self.target, after_command=True, final_attempt=True)
            self.assertTrue(result.stale)
            self.assertIsNone(result.settled)
            self.assertIsNone(self.state.last_seen)
            self.assertFalse(self.state.reachable)
        self.assertFalse(self.probe({"on": True, "brightness": 42, "kelvin": 3000}).settled)
        self.assertFalse(self.probe({"on": True, "brightness": 41}).settled)
        self.assertTrue(self.probe({"on": True, "brightness": 42}).settled)

    def test_power_off_ends_a_burst(self):
        self.state.queue("brightness", on=True)
        self.target.on = False
        self.state.queue("on", on=False)
        self.assertTrue(self.probe({"on": False, "brightness": 99}).settled)

    def test_exhausted_probes_end_a_burst_without_power_off(self):
        self.state.queue("brightness", on=True)
        self.assertFalse(self.probe(None, final_attempt=True).settled)
        self.state.queue("on", on=True)
        self.assertTrue(self.probe({"on": True, "brightness": 99}).settled)

    def test_white_matches_kelvin_and_ignores_placeholder_rgb(self):
        self.target.mode = "white"
        self.state.queue("solid", on=True)
        self.assertFalse(self.probe({"on": True, "kelvin": 2700}).settled)
        self.assertTrue(self.probe({"on": True, "kelvin": 3000, "rgb": [0, 0, 0]}).settled)

    def test_rgb_only_driver_ignores_temperature_but_checks_channels(self):
        self.target.capabilities = DeviceCapabilities(2, status_readback=True)
        self.state = ReadbackState(self.target.capabilities)
        self.state.queue("solid", on=True)
        self.assertFalse(self.probe({"on": True, "rgb": [3, 2, 1], "kelvin": 3000}).settled)
        self.assertTrue(self.probe({"on": True, "rgb": [1, 2, 3], "kelvin": 3000}).settled)

    def test_periodic_observations_preserve_pending_fields(self):
        self.state.queue("brightness", on=True)
        for reply in ({"on": True, "brightness": 42}, None):
            result = self.state.record(self.state.generation, reply, self.target)
            self.assertIsNone(result.settled)
            self.assertFalse(self.probe({"on": True, "brightness": 99}).settled)

    def test_record_owns_its_observation_and_reset_only_clears_misses(self):
        reply = {"on": True, "rgb": [1, 2, 3]}
        self.state.record(0, reply, self.target)
        reply["on"] = False
        reply["rgb"][0] = 10
        self.state.record(0, None, self.target)
        self.state.record(0, None, self.target)
        self.state.reset_misses()
        self.assertFalse(self.state.record(0, None, self.target).changed)
        self.assertTrue(self.state.reachable)
        self.assertEqual(self.state.reported_state, {"on": True, "rgb": [1, 2, 3]})

    def test_only_periodic_misses_mark_unreachable_and_preserve_last_observation(self):
        previous = {"on": True}
        self.assertTrue(self.state.record(0, previous, self.target).changed)
        seen = self.state.last_seen
        for _ in range(2):
            self.assertFalse(self.state.record(0, None, self.target).changed)
            self.assertFalse(self.probe(None).changed)
            self.assertTrue(self.state.reachable)
        self.assertTrue(self.state.record(0, None, self.target).changed)
        self.assertFalse(self.state.reachable)
        self.assertFalse(self.state.record(0, None, self.target).changed)
        self.assertEqual((self.state.last_seen, self.state.reported_state), (seen, previous))
        self.assertTrue(self.state.record(0, previous, self.target).changed)
        self.assertFalse(self.state.record(0, previous, self.target).changed)
