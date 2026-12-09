"""Home Assistant compatibility and availability across engine snapshots."""

from importlib.util import find_spec
import unittest
from unittest.mock import patch


@unittest.skipUnless(find_spec("homeassistant"), "requires Home Assistant Core")
class TestHomeAssistantHealth(unittest.TestCase):
    def test_light_tracks_snapshot_and_legacy_engine(self):
        from homeassistant.core import HomeAssistant
        from custom_components.govee_h6870 import coordinator
        from custom_components.govee_h6870.light import H6870Light

        from custom_components.govee_h6870.select import H6870SyncSourceSelect

        with patch.object(coordinator, "async_get_clientsession"):
            client = coordinator.GoveeH6870Client(unittest.mock.Mock(spec=HomeAssistant), "http://localhost")
        light = H6870Light(client, "tree")
        legacy = {"id": "tree", "on": True, "brightness": 100, "mode": "white", "kelvin": 3000}
        client._handle_ws_message({"type": "snapshot", "devices": [legacy]})
        self.assertTrue(light.available)
        self.assertTrue(light.is_on)
        self.assertEqual(light.color_temp_kelvin, 3000)

        current = {**legacy, "reachable": False, "reported_state": {"on": False}}
        client._handle_ws_message({"type": "device_update", "device": current})
        self.assertFalse(light.available)
        priority = H6870SyncSourceSelect(client, "tree")
        self.assertTrue(priority.available)
        self.assertTrue(light.engine_available)
        self.assertFalse(light.is_on)
        self.assertIsNone(light.brightness)
        self.assertTrue(light.extra_state_attributes["engine_power"])

        client._handle_ws_message({"type": "snapshot", "devices": []})
        self.assertFalse(light.engine_available)
        self.assertFalse(priority.available)
