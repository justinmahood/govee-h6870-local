"""Application-supplied factories for synchronous managed device drivers."""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping
from dataclasses import dataclass
import logging
import re
import threading
from typing import Any, TypeAlias

from ..devices import DeviceCapabilities, DeviceDriver
from .arbiter import SYNC_POLICIES
from .recovery import RecoveryPolicy
from .registration import (
    AVAILABLE_BUILTINS, BUILTIN_DRIVERS, DriverConfig, configured_builtins, copy_config, installation_hint,
)

_LOGGER = logging.getLogger(__name__)

DriverFactory: TypeAlias = Callable[[DriverConfig], DeviceDriver]
DriverValidator: TypeAlias = Callable[[DriverConfig], None]
DriverDiscovery: TypeAlias = Callable[[float], Iterable[Mapping[str, Any]]]


@dataclass(frozen=True, slots=True)
class DriverOption:
    """A public, scalar registration field. Values are supplied in DriverConfig.options."""

    name: str
    label: str
    kind: str = "string"
    required: bool = True
    minimum: int | None = None
    maximum: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.name):
            raise ValueError("Expected a lowercase option name starting with a letter")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("Expected a nonempty option label")
        object.__setattr__(self, "label", self.label.strip())
        if self.kind not in ("string", "integer", "boolean") or type(self.required) is not bool:
            raise ValueError("Expected a string, integer or boolean option and a boolean required flag")
        for limit in (self.minimum, self.maximum):
            if limit is not None and (self.kind != "integer" or type(limit) is not int):
                raise ValueError("Only integer options accept integer bounds")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Option maximum must be at least the minimum")

    def validate(self, values: Mapping[str, Any]) -> None:
        if self.name not in values:
            if self.required:
                raise ValueError(f"Missing driver option: {self.name}")
            return
        value = values[self.name]
        expected = {"string": str, "integer": int, "boolean": bool}[self.kind]
        if type(value) is not expected or (self.kind == "string" and not value.strip()):
            raise ValueError(f"Invalid {self.kind} option: {self.name}")
        if ((self.minimum is not None and value < self.minimum)
                or (self.maximum is not None and value > self.maximum)):
            raise ValueError(f"Driver option out of range: {self.name}")


@dataclass(frozen=True, slots=True)
class DriverInfo:
    """Public registration metadata, independent of devices and private callbacks."""

    name: str
    label: str
    discoverable: bool
    options: tuple[DriverOption, ...] | None
    selectable: bool = False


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
        self._builtins = frozenset(configured_builtins(list(builtins)))
        self._lock = threading.Lock()
        self._factories: dict[str, tuple[DriverFactory, DriverValidator | None]] = {}
        self._discoverers: dict[str, DriverDiscovery] = {}
        self._candidates: dict[str, DriverDiscovery] = {}
        self._sync_defaults: dict[str, str] = {}
        self._recovery: dict[str, RecoveryPolicy] = {}
        self._info: dict[str, DriverInfo] = {}

    def register(
        self, name: str, factory: DriverFactory, *, validate: DriverValidator | None = None,
        discover: DriverDiscovery | None = None, recovery: RecoveryPolicy | None = None,
        label: str | None = None, options: Iterable[DriverOption] | None = None,
        candidates: DriverDiscovery | None = None, default_sync_source: str = "sendspin",
    ) -> None:
        """Bind a new driver name. Validation must be side-effect free.

        The factory returns a fresh driver per device. It owns resources until
        it returns successfully, at which point the engine takes ownership.
        Optional discovery takes a timeout in seconds and yields registrations
        for this driver. Optional recovery plans a single corrective write
        for an unconfirmed edit. Callbacks run synchronously on worker threads.
        Declare options to validate a fixed set of public fields before the
        custom validator. Omit options to retain unrestricted JSON objects.
        Candidates are a read-only, user-initiated inventory. Unlike discovery,
        listing candidates never opens a device or registers it at startup.
        Saved input preferences override the initial sync source.
        """
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise ValueError("Expected a lowercase driver name starting with a letter")
        if not callable(factory) or (validate is not None and not callable(validate)):
            raise TypeError("Driver factories and validators must be callable")
        if discover is not None and not callable(discover):
            raise TypeError("Driver discovery must be callable")
        if candidates is not None and not callable(candidates):
            raise TypeError("Driver candidates must be callable")
        if default_sync_source not in SYNC_POLICIES:
            raise ValueError("Unknown default sync source")
        if recovery is not None and not callable(recovery):
            raise TypeError("Driver recovery policy must be callable")
        if label is not None and (not isinstance(label, str) or not label.strip()):
            raise ValueError("Expected a nonempty driver label")
        label = label.strip() if label is not None else name
        if isinstance(options, (Mapping, str, bytes, bytearray)):
            raise TypeError("Expected a collection of DriverOption fields")
        fields = None if options is None else tuple(options)
        if fields is not None:
            if not all(isinstance(field, DriverOption) for field in fields):
                raise TypeError("Expected DriverOption fields")
            if len({field.name for field in fields}) != len(fields):
                raise ValueError("Duplicate driver option")
        with self._lock:
            if name in BUILTIN_DRIVERS:
                raise ValueError(f"Built-in driver name is reserved: {name}")
            if name in self._factories:
                raise ValueError(f"Driver already registered: {name}")
            self._factories[name] = (factory, validate)
            self._sync_defaults[name] = default_sync_source
            self._info[name] = DriverInfo(name, label, discover is not None, fields, candidates is not None)
            if candidates is not None:
                self._candidates[name] = candidates
            if discover is not None:
                self._discoverers[name] = discover
            if recovery is not None:
                self._recovery[name] = recovery

    def _list_candidates(self, name: str) -> list[dict[str, str]]:
        with self._lock:
            scan = self._candidates.get(name)
        if scan is None:
            raise ValueError("This driver does not offer light selection")
        result = []
        seen = set()
        for row in scan(2.5):
            key, label = row.get("device_id"), row.get("name")
            if (not isinstance(key, str) or not key or key in seen
                    or not isinstance(label, str) or not label.strip()):
                raise ValueError("Invalid driver candidate")
            seen.add(key)
            # Only publish the fields needed by the picker, never raw options.
            result.append({"device_id": key, "name": label})
        return result

    def _recovery_policy(self, name: str) -> RecoveryPolicy | None:
        with self._lock:
            return self._recovery.get(name)

    def _default_sync_source(self, name: str) -> str:
        with self._lock:
            return self._sync_defaults.get(name, "sendspin")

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

    def _copy(self, *, builtins: Iterable[str] | None = None) -> DriverRegistry:
        result = DriverRegistry(builtins=self._builtins if builtins is None else builtins)
        if not result.enabled_builtins <= self._builtins:
            raise ValueError("builtin_drivers cannot enable a driver disabled by the host")
        with self._lock:
            result._factories = self._factories.copy()
            result._discoverers = self._discoverers.copy()
            result._candidates = self._candidates.copy()
            result._sync_defaults = self._sync_defaults.copy()
            result._recovery = self._recovery.copy()
            result._info = self._info.copy()
            for name in self._builtins - result.enabled_builtins:
                result._factories.pop(name, None)
                result._discoverers.pop(name, None)
                result._info.pop(name, None)
        return result

    def _descriptions(self) -> tuple[DriverInfo, ...]:
        with self._lock:
            names = sorted(self._info, key=lambda name: (name not in self._builtins, name))
            return tuple(self._info[name] for name in names)

    def _bind_builtin(
        self, name: str, factory: DriverFactory, validate: DriverValidator,
        *, label: str | None = None, discover: DriverDiscovery | None = None,
    ) -> None:
        """Install a selected built-in on the engine's private registry copy."""
        if name not in self._builtins:
            raise ValueError(f"Disabled built-in driver: {name}")
        with self._lock:
            self._factories[name] = (factory, validate)
            self._info[name] = DriverInfo(name, label or name, discover is not None, ())
            if discover is not None:
                self._discoverers = {name: discover, **self._discoverers}

    def _lookup(
        self, name: str,
    ) -> tuple[DriverFactory, DriverValidator | None, tuple[DriverOption, ...] | None]:
        with self._lock:
            if not isinstance(name, str) or name not in self._factories:
                raise ValueError(f"Unknown device driver: {name!r}")
            factory, validate = self._factories[name]
            return factory, validate, self._info[name].options

    def _validate(self, config: DriverConfig) -> None:
        _, validate, fields = self._lookup(config.driver)
        if config.driver not in self._builtins and fields is not None:
            if config.options.keys() - {field.name for field in fields}:
                raise ValueError("Unknown driver option")
            for field in fields:
                field.validate(config.options)
        if validate is not None:
            validate(copy_config(config))

    def _create(self, config: DriverConfig, *, validated: bool = False) -> DeviceDriver:
        if not validated:
            self._validate(config)
        factory, _, _ = self._lookup(config.driver)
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
