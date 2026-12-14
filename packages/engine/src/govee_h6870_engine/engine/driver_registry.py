"""Application-supplied factories for synchronous managed device drivers."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping
import logging
import re
import threading
from typing import Any, TypeAlias

from ..devices import DeviceCapabilities, DeviceDriver
from .recovery import RecoveryPolicy
from .registration import (
    AVAILABLE_BUILTINS, BUILTIN_DRIVERS, CONTROL_REQUIRED, DriverConfig, copy_config, installation_hint,
)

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


class DriverRegistry:
    """A set of trusted factory functions. Each engine takes its own copy."""

    def __init__(self, *, builtins: Iterable[str] = AVAILABLE_BUILTINS) -> None:
        """Choose built-in drivers independently of application registrations and discovery."""
        # A mapping such as {"h6870": False} would enable LAN discovery by its key.
        if isinstance(builtins, (Mapping, str, bytes, bytearray)):
            raise TypeError("Expected a collection of built-in driver names")
        selected: set[str] = set()
        for name in builtins:
            if not isinstance(name, str) or name not in BUILTIN_DRIVERS:
                raise ValueError(f"Unknown built-in driver: {name!r}")
            if name not in AVAILABLE_BUILTINS:
                raise ValueError(CONTROL_REQUIRED)
            selected.add(name)
        self._builtins = frozenset(selected)
        self._lock = threading.Lock()
        self._factories: dict[str, tuple[DriverFactory, DriverValidator | None]] = {}
        self._discoverers: dict[str, DriverDiscovery] = {}
        self._recovery: dict[str, RecoveryPolicy] = {}

    def register(
        self, name: str, factory: DriverFactory, *, validate: DriverValidator | None = None,
        discover: DriverDiscovery | None = None, recovery: RecoveryPolicy | None = None,
    ) -> None:
        """Bind a new driver name. Validation must be side-effect free.

        The factory returns a fresh driver per device. It owns resources until
        it returns successfully, at which point the engine takes ownership.
        Optional discovery takes a timeout in seconds and yields registrations
        for this driver. Optional recovery plans a single corrective write
        for an unconfirmed edit. Callbacks run synchronously on worker threads.
        """
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise ValueError("Expected a lowercase driver name starting with a letter")
        if not callable(factory) or (validate is not None and not callable(validate)):
            raise TypeError("Driver factories and validators must be callable")
        if discover is not None and not callable(discover):
            raise TypeError("Driver discovery must be callable")
        if recovery is not None and not callable(recovery):
            raise TypeError("Driver recovery policy must be callable")
        with self._lock:
            if name in BUILTIN_DRIVERS:
                raise ValueError(f"Built-in driver name is reserved: {name}")
            if name in self._factories:
                raise ValueError(f"Driver already registered: {name}")
            self._factories[name] = (factory, validate)
            if discover is not None:
                self._discoverers[name] = discover
            if recovery is not None:
                self._recovery[name] = recovery

    def _recovery_policy(self, name: str) -> RecoveryPolicy | None:
        with self._lock:
            return self._recovery.get(name)

    def _discovery_services(self, driver: str | None, timeout: float) -> dict[str, DriverDiscovery]:
        if type(timeout) not in (int, float) or not 0 < timeout <= threading.TIMEOUT_MAX:
            raise ValueError("Expected a positive finite discovery timeout")
        with self._lock:
            if driver is None:
                return self._discoverers.copy()
            if not isinstance(driver, str) or driver not in self._discoverers:
                hint = installation_hint(driver) if isinstance(driver, str) else ""
                raise ValueError(f"No discovery service for driver {driver!r}{hint}")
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
            result._recovery = self._recovery.copy()
        return result

    def _bind_builtin(
        self, name: str, factory: DriverFactory, validate: DriverValidator,
        *, discover: DriverDiscovery | None = None,
    ) -> None:
        """Install a selected built-in on the engine's private registry copy."""
        if name not in self._builtins:
            raise ValueError(f"Disabled built-in driver: {name}")
        with self._lock:
            self._factories[name] = (factory, validate)
            if discover is not None:
                self._discoverers = {name: discover, **self._discoverers}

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
