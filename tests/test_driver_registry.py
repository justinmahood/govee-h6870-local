"""Factory registration, configuration isolation and driver ownership."""

from concurrent.futures import ThreadPoolExecutor
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock

from govee_h6870.devices import CalibrationLayout, DeviceCapabilities, DeviceDriver
from govee_h6870.engine.driver_registry import DriverOption, DriverRegistry
from govee_h6870.engine.registration import DriverConfig, validate_device_entry
from govee_h6870.outputs import VirtualDriver


class TestDriverRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = DriverRegistry()
        self.config = DriverConfig("panel", "wall", "Wall", "RGB", options={"sizes": [7]})

    def test_registration_is_explicit_and_scoped(self):
        with self.assertRaisesRegex(TypeError, "recovery"):
            self.registry.register("panel", Mock(), recovery=42)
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

    def test_invalid_option_contracts_do_not_register_the_driver(self):
        for bad in ({"kind": "unknown"}, {"required": 1}, {"minimum": 0},
                    {"kind": "integer", "maximum": True}, {"kind": "integer", "minimum": 2, "maximum": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                DriverOption("size", "Size", **bad)
        for name, label in (("__proto__", "Property"), ("bad.key", "Key"), ("size", " ")):
            with self.assertRaises(ValueError):
                DriverOption(name, label)
        field = DriverOption("size", "Size")
        for settings in ({"options": [field, field]}, {"label": ""}, {"options": ["size"]}, {"options": {}}):
            with self.subTest(settings=settings), self.assertRaises((TypeError, ValueError)):
                self.registry.register("panel", Mock(), **settings)
        self.assertNotIn("panel", self.registry)

    def test_copies_isolate_recovery_registrations_in_both_directions(self):
        policy = Mock()
        self.registry.register("panel", Mock(), recovery=policy)
        private = self.registry._copy()
        self.assertIs(private._recovery_policy("panel"), policy)
        self.registry.register("lamp", Mock(), recovery=Mock())
        private.register("custom", Mock(), recovery=Mock())
        self.assertIsNone(private._recovery_policy("lamp"))
        self.assertIsNone(self.registry._recovery_policy("custom"))

    def test_builtin_selection_is_copied_and_disabled_names_stay_reserved(self):
        names = ["virtual"]
        registry = DriverRegistry(builtins=names)
        names.append("h6870")
        for candidate in (registry, registry._copy()):
            self.assertIn("virtual", candidate)
            self.assertNotIn("h6870", candidate)
            with self.assertRaisesRegex(ValueError, "reserved: h6870"):
                candidate.register("h6870", Mock())
        self.assertIn("h6870", self.registry)

    def test_selection_accepts_names_and_rejects_ambiguous_inputs(self):
        names = (name for name in ("h6870", "h6870"))
        registry = DriverRegistry(builtins=names)
        self.assertEqual(registry.enabled_builtins, frozenset({"h6870"}))
        self.assertNotIn("virtual", registry)
        for bad in ("virtual", b"", bytearray(), bytearray(b"virtual"), {}, {"h6870": False},
                    MappingProxyType({"h6870": False, "virtual": True})):
            with self.subTest(bad=bad), self.assertRaisesRegex(TypeError, "collection of built-in"):
                DriverRegistry(builtins=bad)
        for bad in ("mistyped", 1, False, None, ["virtual"], {"h6870": False}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Unknown built-in driver"):
                DriverRegistry(builtins=("virtual", bad))

    def test_bind_builtin_enforces_selection_and_keeps_application_discovery(self):
        registry = DriverRegistry(builtins=("h6870",))
        scan_panel, scan_lan = Mock(), Mock()
        registry.register("panel", Mock(), discover=scan_panel)
        private = registry._copy()
        factory, validate = Mock(), Mock()
        with self.assertRaisesRegex(ValueError, "Disabled built-in driver: virtual"):
            private._bind_builtin("virtual", factory, validate)
        private._bind_builtin("h6870", factory, validate, discover=scan_lan)
        self.assertEqual(private._lookup("h6870"), (factory, validate, ()))
        services = private._discovery_services(None, 1)
        self.assertEqual(list(services.items()), [("h6870", scan_lan), ("panel", scan_panel)])
        self.assertEqual(registry._discovery_services(None, 1), {"panel": scan_panel})
        with self.assertRaisesRegex(ValueError, "Unknown device driver"):
            registry._lookup("h6870")

    def test_plain_name_collections_still_extend_builtins(self):
        names = {"panel"}
        lan = {"ip": "192.0.2.1"}
        virtual = {"driver": "virtual", "device_id": "desk", "pixel_count": 7}
        panel = {"driver": "panel", "device_id": "wall"}
        self.assertEqual(validate_device_entry(lan, drivers=names), ("h6870", lan["ip"]))
        self.assertEqual(validate_device_entry(virtual, drivers=names), ("virtual", "desk"))
        self.assertEqual(validate_device_entry(panel, drivers=names), ("panel", "wall"))
        registry = DriverRegistry(builtins=())
        registry.register("panel", Mock())
        self.assertEqual(validate_device_entry(panel, drivers=registry), ("panel", "wall"))
        for row in (lan, virtual):
            with self.assertRaisesRegex(ValueError, "Unknown device driver"):
                validate_device_entry(row, drivers=registry)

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

    def test_registry_name_boundaries_and_callback_validation(self):
        for name in (None, [], {}, "_panel", "panel\n"):
            with self.assertRaises(ValueError):
                self.registry.register(name, Mock())
            with self.assertRaises(ValueError):
                self.registry._lookup(name)
        for name in ("x", "a" * 64):
            self.registry.register(name, Mock())
        with self.assertRaises(TypeError):
            self.registry.register("panel", Mock(), validate=42)
        with self.assertRaises(ValueError):
            self.registry._create(self.config)
        self.registry.register("panel", Mock())
        self.registry._validate(self.config)

    def test_concurrent_registration_has_one_winner_and_callbacks_can_copy(self):
        def register(_):
            try:
                self.registry.register("panel", lambda config: VirtualDriver(1),
                                       validate=lambda config: self.registry._copy())
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(register, range(32))), 1)
        self.registry._validate(self.config)

    def test_cannot_copy_deep_options(self):
        callback = Mock()
        self.registry.register("panel", callback, validate=callback)
        nested = []
        for _ in range(1500):
            nested = [nested]
        self.config.options["nested"] = nested
        for method in (self.registry._validate, self.registry._create):
            with self.assertRaises(ValueError):
                method(self.config)
        callback.assert_not_called()

    def test_reverse_must_be_a_writable_boolean(self):
        class ReadOnly:
            capabilities = DeviceCapabilities(1)
            pixel_count = 1
            close = Mock()

            @property
            def reverse(self):
                return False

        factory = Mock()
        self.registry.register("panel", factory)
        cases = [ReadOnly(), SimpleNamespace()]
        cases.extend(SimpleNamespace(reverse=value) for value in (1, "false", None))
        for driver in cases:
            if not isinstance(driver, ReadOnly):
                driver.capabilities, driver.pixel_count, driver.close = DeviceCapabilities(1), 1, Mock()
            factory.return_value = driver
            with self.assertRaisesRegex(TypeError, "reverse"):
                self.registry._create(self.config)
            driver.close.assert_called_once()

    def test_cleanup_failure_preserves_primary_error(self):
        class Interrupted(BaseException):
            pass

        driver = Mock()
        self.registry.register("panel", lambda config: driver)
        driver.close.side_effect = OSError("cleanup failed")
        for primary in (ValueError("original"), Interrupted("stop")):
            type(driver).capabilities = PropertyMock(side_effect=primary)
            with self.assertLogs("govee_h6870.engine.driver_registry", level="WARNING"):
                with self.assertRaises(type(primary)) as raised:
                    self.registry._create(self.config)
            self.assertIs(raised.exception, primary)
            self.assertIn("cleanup failed", primary.__notes__[0])
        self.assertEqual(driver.close.call_count, 2)

    def test_classes_and_missing_or_invalid_required_properties(self):
        factory = Mock(return_value=VirtualDriver)
        self.registry.register("panel", factory)
        with self.assertRaisesRegex(TypeError, "driver"):
            self.registry._create(self.config)
        for fields in ({}, {"capabilities": DeviceCapabilities(1)}, {"capabilities": None, "pixel_count": 1},
                       {"capabilities": {}, "pixel_count": 1}):
            factory.return_value = SimpleNamespace(close=Mock(), **fields)
            with self.assertRaises(TypeError):
                self.registry._create(self.config)
            factory.return_value.close.assert_called_once()
        for count in (True, 1.0, 0, -1, None):
            driver = Mock(capabilities=DeviceCapabilities(1))
            getter = PropertyMock(return_value=count)
            type(driver).pixel_count = getter
            factory.return_value = driver
            with self.assertRaisesRegex(ValueError, "frame size"):
                self.registry._create(self.config)
            getter.assert_called_once()
            driver.close.assert_called_once()

    def test_minimal_driver_and_capability_specific_methods(self):
        required = ("set_power", "set_brightness", "set_rgb", "ensure_stream", "write_frame", "stop_stream")
        driver = SimpleNamespace(reverse=False, capabilities=DeviceCapabilities(1), pixel_count=1,
                                 close=Mock(), **{name: Mock() for name in required})
        self.registry.register("panel", lambda cfg: driver)
        self.assertIs(self.registry._create(self.config), driver)
        for name in required:
            setattr(driver, name, None)
            with self.assertRaisesRegex(TypeError, name):
                self.registry._create(self.config)
            setattr(driver, name, Mock())
        for method, caps in (("set_white", {"kelvin_range": (2000, 3000)}),
                             ("play_scene", {"onboard_scenes": True}),
                             ("read_status", {"status_readback": True}),
                             ("prepare_calibration", {"calibration_pixel_count": 1}),
                             ("write_calibration", {"calibration_pixel_count": 1})):
            driver.capabilities = DeviceCapabilities(1, **caps)
            with self.assertRaisesRegex(TypeError, method):
                self.registry._create(self.config)
            setattr(driver, method, Mock())
        self.assertEqual(driver.close.call_count, len(required) + 5)

    def test_layout_alone_requires_calibration_methods(self):
        driver = Mock(spec=DeviceDriver, pixel_count=3, reverse=False)
        driver.capabilities = DeviceCapabilities(3, calibration_layout=CalibrationLayout.one_to_one(3))
        driver.prepare_calibration = driver.write_calibration = None
        self.registry.register("panel", lambda cfg: driver)
        for method in ("prepare_calibration", "write_calibration"):
            with self.assertRaisesRegex(TypeError, method):
                self.registry._create(self.config)
            setattr(driver, method, Mock())
        self.assertIs(self.registry._create(self.config), driver)

    def test_bad_factory_results_are_rejected_and_closed(self):
        factory = Mock(return_value=None)
        self.registry.register("panel", factory)
        with self.assertRaisesRegex(TypeError, "driver"):
            self.registry._create(self.config)
        driver = Mock(spec=DeviceDriver)
        factory.return_value = driver
        driver.reverse = False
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
