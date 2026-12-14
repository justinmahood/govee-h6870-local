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
        for bad in ({"on": 1}, {"rgb": [1, 2, True]}, {"brightness": 0}, {"kelvin": -1}):
            with self.subTest(bad=bad):
                driver.read_status.return_value = {"on": True, **bad}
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

    def test_power_off_and_exhausted_probes_end_a_burst(self):
        self.state.queue("brightness", on=True)
        self.target.on = False
        self.state.queue("on", on=False)
        self.assertTrue(self.probe({"on": False, "brightness": 99}).settled)
        self.state.queue("brightness", on=False)
        self.assertFalse(self.probe(None, final_attempt=True).settled)
        self.state.queue("on", on=False)
        self.assertTrue(self.probe({"on": False, "brightness": 99}).settled)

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
        self.assertEqual((self.state.last_seen, self.state.reported_state), (seen, previous))
        self.assertTrue(self.state.record(0, previous, self.target).changed)
        self.assertFalse(self.state.record(0, previous, self.target).changed)
