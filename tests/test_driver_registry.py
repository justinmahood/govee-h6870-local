"""Factory registration, configuration isolation and driver ownership."""

import unittest
from unittest.mock import Mock

from govee_h6870.devices import DeviceCapabilities, DeviceDriver
from govee_h6870.engine.driver_registry import DriverRegistry
from govee_h6870.engine.registration import DriverConfig
from govee_h6870.outputs import VirtualDriver


class TestDriverRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = DriverRegistry()
        self.config = DriverConfig("panel", "wall", "Wall", "RGB", options={"sizes": [7]})

    def test_registration_is_explicit_and_scoped(self):
        for name in ("", "Panel", "vendor.module", "1panel", "a" * 65, "virtual", "h6870"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.registry.register(name, Mock())
        with self.assertRaises(TypeError):
            self.registry.register("panel", None)
        before = self.registry._copy()
        self.registry.register("panel", Mock())
        with self.assertRaisesRegex(ValueError, "already registered"):
            self.registry.register("panel", Mock())
        for registry in (before, DriverRegistry()):
            with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                registry._validate(self.config)

    def test_validation_and_creation_get_separate_options(self):
        def validate(config):
            config.options["sizes"].append(10)

        def create(config):
            self.assertEqual(config.options["sizes"], [7])
            return VirtualDriver(config.options["sizes"].pop())

        factory = Mock(side_effect=create)
        self.registry.register("panel", factory, validate=validate)
        copy = self.registry._copy()
        copy._validate(self.config)
        factory.assert_not_called()
        one, two = copy._create(self.config), copy._create(self.config)
        self.addCleanup(one.close)
        self.addCleanup(two.close)
        self.assertIsNot(one, two)
        self.assertEqual(one.pixel_count, 7)
        self.assertEqual(self.config.options, {"sizes": [7]})

    def test_bad_factory_results_are_rejected_and_closed(self):
        factory = Mock(return_value=None)
        self.registry.register("panel", factory)
        with self.assertRaisesRegex(TypeError, "driver"):
            self.registry._create(self.config)
        driver = Mock(spec=DeviceDriver)
        factory.return_value = driver
        driver.capabilities = DeviceCapabilities(10, status_readback=True)
        driver.pixel_count = 9
        with self.assertRaisesRegex(ValueError, "frame size"):
            self.registry._create(self.config)
        driver.close.assert_called_once()
        driver.reset_mock()
        driver.pixel_count = 10
        driver.read_status = None
        with self.assertRaisesRegex(TypeError, "read_status"):
            self.registry._create(self.config)
        driver.close.assert_called_once()
