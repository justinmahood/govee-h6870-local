"""Contracts for device capabilities and the bundled hardware output adapter."""

import unittest
from unittest.mock import MagicMock, Mock

from govee_h6870.devices import CalibrationLayout, DeviceCapabilities
from govee_h6870.outputs import H6870_LAYOUT, H6870Output, calibration_layout_for
from govee_h6870.protocol import GoveeLanClient
from govee_h6870.rendering import FrameOutput


class TestCalibrationLayout(unittest.TestCase):
    def test_grouped_and_permuted_addresses_are_immutable(self):
        groups = [[2, 0], [1]]
        layout = CalibrationLayout(3, groups)
        groups[0].clear()
        self.assertEqual(layout.addresses, ((2, 0), (1,)))
        self.assertEqual(DeviceCapabilities(3, calibration_layout=layout).calibration_pixel_count, 2)
        for sizes in ((4, 2), (3, 3)):
            with self.assertRaises(ValueError):
                DeviceCapabilities(*sizes, calibration_layout=layout)

    def test_rejects_invalid_layouts(self):
        for size in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                CalibrationLayout.one_to_one(size)
        for groups in ((), (0, 1), ((), (0, 1)), ((0,),), ((0, 1), (0,)), ((0, True),),
                       ((0, 2),), ((-1, 1),), ((0, 1.0),)):
            with self.subTest(groups=groups), self.assertRaises(ValueError):
                CalibrationLayout(2, groups)

    def test_hardware_layout_and_legacy_fallback(self):
        self.assertIs(H6870Output.capabilities.calibration_layout, H6870_LAYOUT)
        self.assertEqual(H6870_LAYOUT.address_count, 243)
        self.assertEqual(H6870_LAYOUT.addresses[:5], ((0, 1), (2, 3), (4, 5), (6, 7), (8,)))
        self.assertEqual(H6870_LAYOUT.addresses[-4:], ((243,), (244, 245), (246, 247), (248, 249)))
        self.assertIs(calibration_layout_for(DeviceCapabilities(250, 243)), H6870_LAYOUT)
        self.assertIsNone(calibration_layout_for(DeviceCapabilities(10, 10)))
        other = CalibrationLayout(250, H6870_LAYOUT.addresses[::-1])
        self.assertIs(calibration_layout_for(DeviceCapabilities(250, calibration_layout=other)), other)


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
