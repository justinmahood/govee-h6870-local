"""Contracts for device capabilities and the bundled hardware output adapter."""

import unittest
from unittest.mock import MagicMock, Mock

from govee_h6870.devices import DeviceCapabilities
from govee_h6870.outputs import H6870Output
from govee_h6870.protocol import GoveeLanClient
from govee_h6870.rendering import FrameOutput


class TestDeviceCapabilities(unittest.TestCase):
    def test_invalid_counts_ranges_and_flags(self):
        for fields in ({"pixel_count": 0}, {"pixel_count": True}, {"calibration_pixel_count": -1},
                       {"calibration_pixel_count": True}, {"kelvin_range": (True, 5000)},
                       {"kelvin_range": (2000.0, 3000)}, {"kelvin_range": (2000, 3000, 4000)},
                       {"kelvin_range": (3000, 2000)}, {"kelvin_range": (0, 4000)}, {"kelvin_range": [1, 2]},
                       {"onboard_scenes": 1}, {"status_readback": "false"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                DeviceCapabilities(**{"pixel_count": 37, **fields})

    def test_inclusive_endpoint_and_optional_controls_require_all_members(self):
        warm = DeviceCapabilities(250, 243, (2000, 3000), onboard_scenes=True, status_readback=True)
        cool = DeviceCapabilities(250, kelvin_range=(3000, 5000))
        self.assertEqual(DeviceCapabilities.combined([warm, cool]),
                         DeviceCapabilities(500, kelvin_range=(3000, 3000)))

    def test_no_common_white_range_and_no_members(self):
        warm = DeviceCapabilities(37, kelvin_range=(2000, 3000))
        cool = DeviceCapabilities(37, kelvin_range=(3200, 5000))
        self.assertIsNone(DeviceCapabilities.combined([]))
        self.assertEqual(DeviceCapabilities.combined([warm, cool]), DeviceCapabilities(74))


class TestHardwareOutput(unittest.TestCase):
    def test_h6870_output_reverses_before_pairing(self):
        client = Mock(spec=GoveeLanClient)
        frame = [(i, 0, 0) for i in range(250)]
        output: FrameOutput = H6870Output(client, reverse=True)
        self.assertEqual(output.pixel_count, 250)
        with self.assertRaises(AttributeError):
            output.pixel_count = 243
        wrong_size = MagicMock()
        wrong_size.__len__.return_value = 243
        with self.assertRaises(ValueError):
            output.write_frame(wrong_size)
        wrong_size.__getitem__.assert_not_called()
        self.assertEqual(client.mock_calls, [])
        output.write_frame(frame)
        client.razer_colors.assert_called_once()
        sent = client.razer_colors.call_args.args[0]
        self.assertEqual(len(sent), 243)
        self.assertEqual([r for r, _, _ in sent[:5]], [248, 246, 244, 242, 241])
        self.assertEqual([r for r, _, _ in sent[-4:]], [6, 4, 2, 0])
        self.assertEqual(frame[0], (0, 0, 0))
        client.razer_arm.assert_not_called()
        client.close.assert_not_called()
