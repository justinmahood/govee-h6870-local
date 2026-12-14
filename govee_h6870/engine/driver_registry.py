"""Application-supplied factories for synchronous managed device drivers."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping
import logging
import re
import threading
from typing import Any, TypeAlias

from ..devices import DeviceCapabilities, DeviceDriver
from ..outputs import H6870Driver, VirtualDriver
from ..protocol import GoveeLanClient
from .registration import BUILTIN_DRIVERS, DriverConfig, copy_config, validate_device_entry

_LOGGER = logging.getLogger(__name__)

DriverFactory: TypeAlias = Callable[[DriverConfig], DeviceDriver]
DriverValidator: TypeAlias = Callable[[DriverConfig], None]
DriverDiscovery: TypeAlias = Callable[[float], Iterable[Mapping[str, Any]]]


def discovery_replies(name: str, scan: DriverDiscovery, timeout: float) -> Generator[Mapping[str, Any], None, None]:
    # Limit recovery to provider I/O, including iteration of a lazy scan.
    # Storage and driver opening errors in the consumer must still propagate.
    try:
        replies = scan(timeout)
        if isinstance(replies, (Mapping, str, bytes, bytearray)):
            raise TypeError(f"{name} discovery must return an iterable of registrations")
        yield from replies
    except OSError as exc:
        _LOGGER.warning("%s discovery failed: %s", name, exc)


def close_after_failure(close: Callable[[], None], error: BaseException) -> None:
    """Keep the original construction or validation failure visible to callers."""
    try:
        close()
    except Exception as secondary:
        error.add_note(f"Cleanup also failed: {secondary!r}")
        _LOGGER.warning("Cleanup after driver registration failure raised %r", secondary)


def _validate_builtin(config: DriverConfig) -> None:
    row: dict[str, Any] = {
        "driver": config.driver, "device_id": config.device_id, "name": config.name, "sku": config.sku,
        "reverse": config.reverse, "turns": config.turns, "top_down": config.top_down,
    }
    if config.driver == "virtual":
        if config.ip or config.hardware_id is not None or set(config.options) != {"pixel_count"}:
            raise ValueError("Expected a virtual driver with only a pixel_count option")
        row["pixel_count"] = config.options["pixel_count"]
    else:
        if config.options:
            raise ValueError("H6870 drivers do not accept options")
        row.update(ip=config.ip, hardware_id=config.hardware_id)
    _, key = validate_device_entry(row)
    if config.driver == "h6870" and key != config.ip:
        raise ValueError("Expected a normalized IPv4 address")


class DriverRegistry:
    """A set of trusted factory functions. Each engine takes its own copy."""

    def __init__(self, *, builtins: Iterable[str] = BUILTIN_DRIVERS) -> None:
        """Choose built-in drivers independently of application registrations and discovery."""
        # A mapping such as {"h6870": False} would enable LAN discovery by its key.
        if isinstance(builtins, (Mapping, str, bytes, bytearray)):
            raise TypeError("Expected a collection of built-in driver names")
        selected: set[str] = set()
        for name in builtins:
            if not isinstance(name, str) or name not in BUILTIN_DRIVERS:
                raise ValueError(f"Unknown built-in driver: {name!r}")
            selected.add(name)
        self._builtins = frozenset(selected)
        self._lock = threading.Lock()
        self._factories: dict[str, tuple[DriverFactory, DriverValidator | None]] = {}
        self._discoverers: dict[str, DriverDiscovery] = {}

    def register(
        self, name: str, factory: DriverFactory, *, validate: DriverValidator | None = None,
        discover: DriverDiscovery | None = None,
    ) -> None:
        """Bind a new driver name. Validation must be side-effect free.

        The factory returns a fresh driver per device. It owns resources until
        it returns successfully, at which point the engine takes ownership.
        Optional discovery takes a timeout in seconds and yields registrations
        for this driver. Callbacks run synchronously on worker threads.
        """
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise ValueError("Expected a lowercase driver name starting with a letter")
        if not callable(factory) or (validate is not None and not callable(validate)):
            raise TypeError("Driver factories and validators must be callable")
        if discover is not None and not callable(discover):
            raise TypeError("Driver discovery must be callable")
        with self._lock:
            if name in BUILTIN_DRIVERS:
                raise ValueError(f"Built-in driver name is reserved: {name}")
            if name in self._factories:
                raise ValueError(f"Driver already registered: {name}")
            self._factories[name] = (factory, validate)
            if discover is not None:
                self._discoverers[name] = discover

    def _discovery_services(self, driver: str | None, timeout: float) -> dict[str, DriverDiscovery]:
        if type(timeout) not in (int, float) or not 0 < timeout <= threading.TIMEOUT_MAX:
            raise ValueError("Expected a positive finite discovery timeout")
        with self._lock:
            if driver is None:
                return self._discoverers.copy()
            if not isinstance(driver, str) or driver not in self._discoverers:
                raise ValueError(f"No discovery service for driver {driver!r}")
            return {driver: self._discoverers[driver]}

    @property
    def enabled_builtins(self) -> frozenset[str]:
        """Built-in names selected for discovery and registration."""
        return self._builtins

    def __contains__(self, name: object) -> bool:
        """Report enabled built-ins and application registrations."""
        with self._lock:
            return isinstance(name, str) and (name in self._builtins or name in self._factories)

    def _copy(self) -> DriverRegistry:
        result = DriverRegistry(builtins=self._builtins)
        with self._lock:
            result._factories = self._factories.copy()
            result._discoverers = self._discoverers.copy()
        return result

    def _with_builtins(self, client: Callable[[str], GoveeLanClient], discover: DriverDiscovery) -> DriverRegistry:
        """Bind the host's LAN transport without modifying application registrations."""
        def h6870(config: DriverConfig) -> DeviceDriver:
            return H6870Driver(client(config.ip), reverse=config.reverse)

        def virtual(config: DriverConfig) -> DeviceDriver:
            return VirtualDriver(config.options["pixel_count"], reverse=config.reverse)

        result = self._copy()
        if "h6870" in self._builtins:
            result._discoverers = {"h6870": discover, **result._discoverers}
            result._factories["h6870"] = (h6870, _validate_builtin)
        if "virtual" in self._builtins:
            result._factories["virtual"] = (virtual, _validate_builtin)
        return result

    def _lookup(self, name: str) -> tuple[DriverFactory, DriverValidator | None]:
        with self._lock:
            if not isinstance(name, str) or name not in self._factories:
                raise ValueError(f"Unknown device driver: {name!r}")
            return self._factories[name]

    def _validate(self, config: DriverConfig) -> None:
        _, validate = self._lookup(config.driver)
        if validate is not None:
            validate(copy_config(config))

    def _create(self, config: DriverConfig, *, validated: bool = False) -> DeviceDriver:
        if not validated:
            self._validate(config)
        factory, _ = self._lookup(config.driver)
        driver = factory(copy_config(config))
        # In particular, never let a missing driver select the legacy LAN default.
        if isinstance(driver, type) or not callable(getattr(driver, "close", None)):
            raise TypeError(f"Factory for {config.driver!r} must return a closeable device driver")
        try:
            try:
                capabilities = driver.capabilities
                count = driver.pixel_count
            except AttributeError as exc:
                raise TypeError("Driver must expose capabilities and pixel_count") from exc
            if not isinstance(capabilities, DeviceCapabilities):
                raise TypeError("Driver must declare DeviceCapabilities")
            if type(count) is not int or count != capabilities.pixel_count:
                raise ValueError("Driver frame size does not match device capabilities")
            try:
                reverse = driver.reverse
                if type(reverse) is not bool:
                    raise TypeError("Driver reverse must be a boolean")
                driver.reverse = reverse
            except AttributeError as exc:
                raise TypeError("Driver must expose a writable boolean reverse attribute") from exc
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
        except BaseException as exc:
            close_after_failure(driver.close, exc)
            raise
        return driver
