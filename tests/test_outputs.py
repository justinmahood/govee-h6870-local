"""Contracts for device capabilities and the bundled hardware output adapter."""

from dataclasses import replace
from types import MappingProxyType
import unittest
from unittest.mock import MagicMock, Mock

from govee_h6870.devices import CalibrationLayout, DeviceCapabilities
from govee_h6870.outputs import (
    H6870_CAPABILITIES, H6870_LAYOUT, H6870Driver, H6870Output, calibration_layout_for,
)
from govee_h6870.protocol import GoveeLanClient, RAZER_COUNT, razer_index_to_physical_250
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

    def test_rejects_unordered_mappings_and_binary_input_at_both_levels(self):
        for container in (set, frozenset, dict.fromkeys, lambda seq: MappingProxyType(dict.fromkeys(seq))):
            for addresses in (container(((0,), (1,))), [container((0, 1))]):
                with self.subTest(addresses=addresses), self.assertRaises(ValueError):
                    CalibrationLayout(2, addresses)
        for raw in ("01", bytes([0, 1]), bytearray([0, 1]), memoryview(bytes([0, 1]))):
            for addresses in (raw, [raw]):
                with self.subTest(addresses=addresses), self.assertRaises(ValueError):
                    CalibrationLayout(2, addresses)

    def test_rejects_duplicates_before_consuming_the_rest_of_an_iterator(self):
        def repeated(value):
            yield value
            yield value
            self.fail("Read past an invalid address")

        for addresses in (repeated((0,)), [repeated(0)]):
            with self.assertRaises(ValueError):
                CalibrationLayout(1, addresses)
        self.assertEqual(CalibrationLayout(2, iter([iter([1]), iter([0])])).addresses, ((1,), (0,)))

    def test_hardware_layout_and_legacy_fallback(self):
        self.assertIs(H6870Output.capabilities.calibration_layout, H6870_LAYOUT)
        self.assertEqual(H6870_LAYOUT.address_count, 243)
        self.assertEqual(H6870_LAYOUT.addresses, tuple(
            tuple(razer_index_to_physical_250(i)) for i in range(RAZER_COUNT)
        ))
        self.assertEqual(H6870_LAYOUT.addresses[:5], ((0, 1), (2, 3), (4, 5), (6, 7), (8,)))
        self.assertEqual(H6870_LAYOUT.addresses[-4:], ((243,), (244, 245), (246, 247), (248, 249)))
        self.assertIs(calibration_layout_for(DeviceCapabilities(250, 243)), H6870_LAYOUT)
        self.assertIsNone(calibration_layout_for(DeviceCapabilities(10, 10)))
        other = CalibrationLayout(250, H6870_LAYOUT.addresses[::-1])
        custom = DeviceCapabilities(250, calibration_layout=other)
        self.assertIs(calibration_layout_for(custom), other)
        self.assertIs(calibration_layout_for(DeviceCapabilities.combined([custom])), other)
        self.assertIs(calibration_layout_for(H6870_CAPABILITIES), H6870_LAYOUT)
        self.assertNotEqual(calibration_layout_for(custom), H6870_LAYOUT)
        driver = H6870Driver(Mock(spec=GoveeLanClient), reverse=True)
        self.assertIs(driver.capabilities.calibration_layout, H6870_LAYOUT)
        driver.reverse = False
        self.assertIs(driver.capabilities.calibration_layout, H6870_LAYOUT)


class TestDeviceCapabilities(unittest.TestCase):
    def test_only_an_omitted_count_is_inferred(self):
        layout = CalibrationLayout.one_to_one(3)
        self.assertEqual(DeviceCapabilities(3).calibration_pixel_count, 0)
        self.assertEqual(DeviceCapabilities(3, calibration_layout=layout),
                         DeviceCapabilities(3, 3, calibration_layout=layout))
        for count in (0, None, False, 3.0):
            with self.subTest(count=count), self.assertRaises(ValueError):
                DeviceCapabilities(3, count, calibration_layout=layout)
        with self.assertRaises(ValueError):
            replace(H6870_CAPABILITIES, calibration_pixel_count=0)
        disabled = replace(H6870_CAPABILITIES, calibration_pixel_count=0, calibration_layout=None)
        self.assertEqual(disabled.calibration_pixel_count, 0)
        self.assertIsNone(calibration_layout_for(disabled))

    def test_combined_layout_is_only_available_for_one_member(self):
        self.assertIs(DeviceCapabilities.combined([H6870_CAPABILITIES]), H6870_CAPABILITIES)
        pair = DeviceCapabilities.combined([H6870_CAPABILITIES, H6870_CAPABILITIES])
        self.assertIsNone(pair.calibration_layout)
        self.assertEqual(pair.calibration_pixel_count, 486)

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
