"""Application-supplied factories for synchronous managed device drivers."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
import re
from typing import TypeAlias

from ..devices import DeviceCapabilities, DeviceDriver
from ..outputs import H6870Driver, VirtualDriver
from ..protocol import GoveeLanClient
from .registration import DriverConfig

DriverFactory: TypeAlias = Callable[[DriverConfig], DeviceDriver]
DriverValidator: TypeAlias = Callable[[DriverConfig], None]


class DriverRegistry:
    """A set of trusted factory functions. Each engine takes its own copy."""

    def __init__(self) -> None:
        self._factories: dict[str, tuple[DriverFactory, DriverValidator | None]] = {}

    def register(self, name: str, factory: DriverFactory, *, validate: DriverValidator | None = None) -> None:
        """Bind a new driver name. Validation must be side-effect free.

        The factory returns a fresh driver per device. It owns resources until
        it returns successfully, at which point the engine takes ownership.
        """
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise ValueError("Expected a lowercase driver name starting with a letter")
        if name in ("h6870", "virtual") or name in self._factories:
            raise ValueError(f"Driver already registered: {name}")
        if not callable(factory) or (validate is not None and not callable(validate)):
            raise TypeError("Driver factories and validators must be callable")
        self._factories[name] = (factory, validate)

    def __contains__(self, name: object) -> bool:
        return name in self._factories

    def _copy(self) -> DriverRegistry:
        result = DriverRegistry()
        result._factories = self._factories.copy()
        return result

    def _with_builtins(self, client: Callable[[str], GoveeLanClient]) -> DriverRegistry:
        """Bind the host's LAN transport without modifying application registrations."""
        def h6870(config: DriverConfig) -> DeviceDriver:
            return H6870Driver(client(config.ip), reverse=config.reverse)

        def virtual(config: DriverConfig) -> DeviceDriver:
            return VirtualDriver(config.options["pixel_count"], reverse=config.reverse)

        result = self._copy()
        result._factories.update(h6870=(h6870, None), virtual=(virtual, None))
        return result

    def _lookup(self, name: str) -> tuple[DriverFactory, DriverValidator | None]:
        if name not in self._factories:
            raise ValueError(f"Unknown device driver: {name!r}")
        return self._factories[name]

    def _validate(self, config: DriverConfig) -> None:
        _, validate = self._lookup(config.driver)
        if validate is not None:
            validate(deepcopy(config))

    def _create(self, config: DriverConfig) -> DeviceDriver:
        factory, _ = self._lookup(config.driver)
        driver = factory(deepcopy(config))
        # In particular, never let a missing driver select the legacy LAN default.
        if not callable(getattr(driver, "close", None)):
            raise TypeError(f"Factory for {config.driver!r} must return a closeable device driver")
        try:
            capabilities = driver.capabilities
            if not isinstance(capabilities, DeviceCapabilities):
                raise TypeError("Driver must declare DeviceCapabilities")
            if type(driver.pixel_count) is not int or driver.pixel_count != capabilities.pixel_count:
                raise ValueError("Driver frame size does not match device capabilities")
            required = ["set_power", "set_brightness", "set_rgb", "ensure_stream", "write_frame", "stop_stream"]
            if capabilities.status_readback:
                required.append("read_status")
            if capabilities.kelvin_range:
                required.append("set_white")
            if capabilities.onboard_scenes:
                required.append("play_scene")
            if capabilities.calibration_pixel_count:
                required.extend(("prepare_calibration", "write_calibration"))
            for method in required:
                if not callable(getattr(driver, method, None)):
                    raise TypeError(f"Driver {config.driver!r} must implement {method}()")
        except BaseException:
            driver.close()
            raise
        return driver
