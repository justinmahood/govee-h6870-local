"""Lifecycle of a lighting engine, independent of HTTP and input bridges."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
import math
from pathlib import Path
import time
from types import MappingProxyType
from typing import Any, Self, TypedDict, TypeVar
from uuid import uuid4

from .._async import drain
from ..devices import DeviceCapabilities
from ..rendering import RGB
from ..rendering.spatial import STREAM_EFFECTS, export_xlights_xml
from .animations import EffectStyle
from .arbiter import FrameSource
from .commands import display_command
from .config import EngineConfig
from .control import Run
from .designer import DEFAULT_PREVIEW_PIXELS, DesignerSession, LiveAudio
from .events import live_display
from .device_manager import DeviceManager, ManagedDevice
from .display_definition import validate_assembly_fields
from .displays import DisplayPlan, DisplayStore, bind_outputs
from .driver_registry import DriverInfo, DriverRegistry
from .display_runtime import ManagedDisplay
from .member_commands import DisplayCommandError, dispatch
from .inputs import AudioInput, AudioProviders, AudioSource, PixelInput
from .live_calibration import FixtureScan, LiveCalibrationSession, read_replay
from .maintenance import maintain_devices
from .placement import LayoutConflictError
from .playback import SpacePlayback
from .presets import PresetCatalog, PresetChange, PresetService
from .registration import copy_config, validate_device_metadata
from .runtime_config import RuntimeConfig
from .spaces import WAVE, DisplaySelection, PlaybackPlan, SpacePlan, SpaceStore
from .speech import SpeechActivation
from .survey import SpaceSurvey, read_survey
from .target_audio import MusicTargets, TargetAudioInput

_T = TypeVar("_T")


def _copy_status(value: Any, depth: int = 0) -> Any:
    """Detach JSON values with ample headroom for each subscriber's deepcopy."""
    if value is None or type(value) in (bool, str):
        return value
    if type(value) is int:
        # Honor Python's integer-to-decimal limit before a WebSocket encodes it.
        str(value)
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if depth >= 32:
        raise ValueError("Bridge status exceeds 32 levels of nesting or contains a cycle")
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Bridge status keys must be strings")
            result[key] = _copy_status(item, depth + 1)
        return result
    if type(value) in (list, tuple):
        return [_copy_status(item, depth + 1) for item in value]
    raise ValueError("Bridge status values must be finite JSON values")


def _finite_number(value: Any, field: str) -> float:
    try:
        if type(value) in (int, float) and math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise ValueError(f"Expected a finite number for {field}")


class EngineSnapshot(TypedDict):
    """Detached target state in the current inventory order."""

    live_displays: list[dict[str, Any]]
    active_runs: list[dict[str, Any]]
    external_controls: list[dict[str, Any]]


class SceneCatalogSnapshot(TypedDict):
    """Onboard scene summaries in catalog order and the curated favorite labels."""

    scenes: list[dict[str, Any]]
    favorite_scenes: list[str]


@dataclass(frozen=True, slots=True)
class DeviceControl:
    """Captured control values and the handle for this exact registration."""

    target: RuntimeTarget
    name: str
    capabilities: DeviceCapabilities
    on: bool
    brightness: int
    mode: str
    rgb: RGB
    kelvin: int
    effect: str
    speed: int
    palette: str
    reverse: bool
    stream_fps: int
    ddp_enabled: bool
    ddp_fps: float
    control_mode: str
    control_guard: str | None
    state_pending: bool = False

    @property
    def id(self) -> str:
        return self.target.id


@dataclass(frozen=True, slots=True)
class ControlSnapshot:
    """Ordered devices and selectable effects for an external control surface."""

    devices: tuple[DeviceControl, ...]
    stream_effects: tuple[str, ...]
    favorite_scenes: tuple[str, ...]


def _read_state(target: ManagedDevice | ManagedDisplay) -> dict[str, Any]:
    """Read the last completed update when the driver is still inside a write."""
    if target._state_lock.acquire(blocking=False):
        try:
            return deepcopy(target.to_dict())
        finally:
            target._state_lock.release()
    published = target._published_state
    if published is not None:
        return {**deepcopy(published), "state_pending": True}
    # First publication, before any controller operation has completed.
    with target._state_lock:
        return deepcopy(target.to_dict())


class EngineNotRunningError(RuntimeError):
    """The runtime has not started or has stopped accepting calls."""


class RuntimeTarget:
    """A handle to one device or assembled display for the lifetime of its registration."""

    def __init__(self, engine: EngineRuntime, target: ManagedDevice | ManagedDisplay) -> None:
        self._engine = engine
        self._target = target
        self._binding_epoch = target.binding_epoch if isinstance(target, ManagedDisplay) else None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, RuntimeTarget):
            return NotImplemented
        return (self._engine is other._engine and self._target is other._target
                and self._binding_epoch == other._binding_epoch)

    def __hash__(self) -> int:
        return hash((self._engine, self._target, self._binding_epoch))

    @property
    def id(self) -> str:
        return self._target.id

    @property
    def display_id(self) -> str:
        """Stable selection ID. The local ID is scoped to its source."""
        return self._target.display_id if isinstance(self._target, ManagedDisplay) else "device:" + self.id

    @property
    def is_virtual(self) -> bool:
        """Driver kind is fixed at registration, even when a write is pending."""
        return isinstance(self._target, ManagedDevice) and self._target.driver_type == "virtual"

    def _check_registered(self, manager: DeviceManager) -> None:
        if isinstance(self._target, ManagedDisplay):
            if not self._target.live or self._target.binding_epoch != self._binding_epoch:
                raise KeyError(self.id)
            registered = manager.displays.get(self.display_id)
        else:
            registered = manager.devices.get(self.id)
        if self._target._closed or registered is not self._target:
            raise KeyError(self.id)

    def _locked(self, action: Callable[[ManagedDevice | ManagedDisplay], _T]) -> _T:
        # Close takes this same lock. Never take the inventory lock here:
        # removal holds it while waiting to close the target.
        with self._target._state_lock:
            self._check_registered(self._engine.manager)
            return action(self._target)

    async def _run(self, action: Callable[[ManagedDevice | ManagedDisplay], _T]) -> _T:
        return await self._engine._call(lambda: self._locked(action))

    async def _with_inventory(self, action: Callable[[DeviceManager], _T]) -> _T:
        def run_locked() -> _T:
            manager = self._engine.manager
            # Inventory writes and close take the manager lock first. Check
            # identity here so a queued edit cannot reach a replacement.
            with manager._state_lock:
                self._check_registered(manager)
                return action(manager)

        return await self._engine._call(run_locked)

    async def update_config(self, changes: Mapping[str, Any]) -> dict[str, Any]:
        """Edit device geometry or display membership and return detached state."""
        self._engine.require_running()
        if not isinstance(changes, Mapping):
            raise ValueError("Expected a configuration object")
        values = copy_config(dict(changes))
        assembled = isinstance(self._target, ManagedDisplay)
        if assembled:
            validate_assembly_fields(values)
        else:
            if values.keys() - {"name", "reverse", "turns", "top_down"} or values.get("name", "") is None:
                raise ValueError("Expected name, reverse, turns or top_down")
            validate_device_metadata(values)

        def update(manager: DeviceManager) -> dict[str, Any]:
            with self._target._state_lock:
                if assembled:
                    return deepcopy(manager.update_display(self.display_id, values))
                return deepcopy(manager.update_device(self.id, values))

        return await self._with_inventory(update)

    async def inventory(self) -> list[dict[str, Any]]:
        """List targets of the same kind while this registration is still current."""
        def read(_manager: DeviceManager) -> list[dict[str, Any]]:
            return self._engine._states(assembled=isinstance(self._target, ManagedDisplay))

        return await self._with_inventory(read)

    async def remove(self) -> list[dict[str, Any]]:
        """Delete this registration and return the remaining targets of its kind."""
        def remove(manager: DeviceManager) -> list[dict[str, Any]]:
            if isinstance(self._target, ManagedDisplay):
                return deepcopy(manager.remove_display(self.display_id))
            return deepcopy(manager.remove_device(self.id))

        return await self._with_inventory(remove)

    async def command(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Apply the same validated command as the HTTP API and return a detached snapshot."""
        self._engine.require_running()
        if not isinstance(values, Mapping):
            raise ValueError("A light command must be a JSON object")
        try:
            payload = deepcopy(dict(values))
        except RecursionError as exc:
            raise ValueError("Light command is nested too deeply") from exc
        return await self._engine._call(lambda: self._command(payload))

    def _command(self, payload: dict[str, Any]) -> dict[str, Any]:
        manager = self._engine.manager
        return manager.control.command(self._target, self.display_id, payload,
                                       lambda: self._check_registered(manager))

    async def arm_speech(self, mood: str = "cheerful", ttl_s: float = 25.0) -> SpeechActivation:
        """Override the Sendspin visualizer and return this announcement's state and token."""
        self._engine.require_running()
        if not isinstance(mood, str):
            raise ValueError("Expected a speech mood string")
        ttl = _finite_number(ttl_s, "ttl_s")

        def arm(target: ManagedDevice | ManagedDisplay) -> SpeechActivation:
            # _run checks registration and holds the state lock through both
            # reads, so a concurrent announcement cannot substitute its token.
            state = target.arm_speech(mood, ttl)
            override = target._speech_override
            assert override is not None
            return {"state": deepcopy(state), "token": override["token"]}

        return await self._run(arm)

    async def disarm_speech(self, *, token: str | None = None) -> dict[str, Any]:
        """End the matching announcement, or any active one when no token is given."""
        self._engine.require_running()
        if token is not None and not isinstance(token, str):
            raise ValueError("Expected a speech token string")
        return await self._run(lambda target: deepcopy(target.disarm_speech(token=token)))

    async def snapshot(self) -> dict[str, Any]:
        """Read current engine state without polling the hardware."""
        def read() -> dict[str, Any]:
            row = _read_state(self._target)
            self._check_registered(self._engine.manager)
            return row

        return await self._engine._call(read)

    async def map_info(self) -> dict[str, Any]:
        """Read a detached layout in physical LED order, including calibration metadata."""
        return await self._run(lambda target: target.get_map_info())

    async def identify_output(self, index: int, *, revision: str) -> None:
        """Hold a short identification frame and restore the device even on cancellation."""
        if not isinstance(self._target, ManagedDevice) or not isinstance(revision, str) or not revision:
            raise ValueError("Choose a device and its current layout revision")
        target = self._target

        def identify() -> None:
            key = self._locked(lambda _: target.begin_identification(revision, index))
            try:
                # Hold on the tracked worker without holding a device lock.
                # A new owner can take over, and cleanup releases only our lease.
                time.sleep(1.2)
            finally:
                target.release_realtime_source(key)

        await self._engine._call(identify)

    async def set_layout(self, points: list | tuple | None, *, revision: str) -> dict[str, Any]:
        """Save positions in map order. Pass None to restore driver defaults."""
        self._engine.require_running()
        if not isinstance(revision, str) or not revision:
            raise ValueError("Expected a layout revision from the device map")
        if isinstance(self._target, ManagedDisplay):
            raise ValueError("Edit the positions on the individual device")
        snapshot = copy_config(points)
        return await self._run(lambda target: target.set_layout(revision, snapshot))

    async def calibration_replay(self) -> dict[str, Any]:
        """Export the last finished live scan in its original address order."""
        return await self._run(read_replay)

    async def show_calibration_pattern(
        self, mode: str, *, k: int = 0, arm: bool = False, session: str = "default",
    ) -> None:
        """Arm, renew or release a fixed-angle scan using raw controller addresses."""
        self._engine.require_running()
        if mode not in ("all", "single", "off", "clear", "release"):
            raise ValueError("Unknown calibration pattern")
        if type(arm) is not bool or type(k) is not int or not isinstance(session, str) or not session.strip():
            raise ValueError("Expected a boolean arm, integer k and nonempty session")
        source = "mapper:" + session

        def show(target: ManagedDevice | ManagedDisplay) -> None:
            if mode == "single":
                if isinstance(target, ManagedDisplay):
                    count = sum(d.capabilities.calibration_pixel_count for d in target.calibration_members())
                else:
                    count = target.calibration_layout().address_count
                if not 0 <= k < count:
                    raise ValueError(f"Calibration index {k} out of range for {count} addresses")
            target.mapper_show_pattern(mode, k, arm, source)

        await self._run(show)

    async def add_calibration_capture(self, angle_deg: float, points: list[dict[str, Any]]) -> int:
        """Replace the view at this angle and return the number of pending views."""
        self._engine.require_running()
        angle = _finite_number(angle_deg, "angle_deg")
        if not isinstance(points, list):
            raise ValueError("Expected a list of calibration points")
        observations = []
        for point in points:
            if not isinstance(point, dict) or type(point.get("index")) is not int or point["index"] < 0:
                raise ValueError("Expected a nonnegative calibration index")
            if point.keys() - {"index", "u", "v"}:
                raise ValueError("Expected calibration point fields index, u and v")
            if "u" not in point and "v" not in point:
                # An index alone records no detection for this address.
                continue
            observations.append({
                "index": point["index"],
                "u": _finite_number(point.get("u"), "u"),
                "v": _finite_number(point.get("v"), "v"),
            })
        return await self._run(lambda target: target.mapper_add_capture(angle, observations))

    async def reset_calibration(self, *, clear_saved: bool = False) -> None:
        """Discard pending captures and optionally delete the active camera map."""
        self._engine.require_running()
        if type(clear_saved) is not bool:
            raise ValueError("Expected a boolean clear_saved")

        def reset(target: ManagedDevice | ManagedDisplay) -> None:
            if clear_saved:
                target.mapper_clear_saved()
            target.mapper_reset()

        await self._run(reset)

    async def solve_calibration(self) -> dict[str, Any]:
        """Triangulate pending captures and save the map if the scan is still current."""
        def solve() -> dict[str, Any]:
            # The solver locks its own snapshot and commit. An outer lock
            # would prevent edits from invalidating an in-progress solve.
            target = self._locked(lambda current: current)
            try:
                return deepcopy(target.mapper_solve())
            except (ValueError, OverflowError) as exc:
                # Removal during triangulation expires the handle too.
                self._locked(lambda _: None)
                if isinstance(exc, OverflowError):
                    raise ValueError("Calibration coordinates out of range") from exc
                raise

        return await self._engine._call(solve)

    async def export_xmodel(self) -> str:
        """Build xLights custom model XML from the target's full-precision geometry."""
        def export() -> str:
            # Track the entire export through shutdown, but hold the target
            # lock only while checking registration and copying the geometry.
            data = self._locked(lambda target: target._xmodel_data())
            return export_xlights_xml(*data)

        return await self._engine._call(export)

    @asynccontextmanager
    async def live_calibration(self, *, slot_ms: float = 185) -> AsyncIterator[LiveCalibrationSession]:
        """Start a live camera scan. Leaving the context releases the original strands."""
        scan = await LiveCalibrationSession._start(self, slot_ms)
        async with self._engine._track_scan(scan):
            yield scan

    @asynccontextmanager
    async def fixture_scan(self, *, revision: str, slot_ms: float = 185) -> AsyncIterator[FixtureScan]:
        """Scan an editable area. Finish returns a draft for review, never a layout edit."""
        scan = await FixtureScan.start(self, revision, slot_ms)
        async with self._engine._track_scan(scan):
            yield scan

    async def virtual_frame(self) -> tuple[RGB, ...]:
        """Read displayed pixels from a virtual device in display order."""
        def read(target: ManagedDevice | ManagedDisplay) -> tuple[RGB, ...]:
            if isinstance(target, ManagedDisplay):
                raise ValueError("Read frames from individual virtual devices")
            return target.virtual_frame()

        return await self._run(read)


class EngineRuntime:
    """Own one inventory and its background work for a single async lifetime."""

    def __init__(self, config: RuntimeConfig | EngineConfig, *, drivers: DriverRegistry | None = None) -> None:
        if isinstance(config, EngineConfig):
            settings = config.runtime_config()
        elif isinstance(config, RuntimeConfig):
            settings = config
        else:
            raise TypeError("Use RuntimeConfig or EngineConfig from the same installation as EngineRuntime")
        self.manager = DeviceManager(settings.to_dict(), settings.data_dir, drivers=drivers)
        self._presets = PresetService(self.manager)
        self._displays = DisplayStore(self.manager)
        self._spaces = SpaceStore(self._displays)
        self._playback = SpacePlayback(self._spaces)
        self._music_targets = MusicTargets(self._spaces)
        self.manager.route_audio = self._playback.route_audio
        self.manager.pause_audio = self._playback.pause_audio
        self._lifecycle = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        self._pending: set[asyncio.Task[Any]] = set()
        self._providers = AudioProviders()
        self._audio_inputs: dict[AudioSource, AudioInput] = {}
        self._pixels: PixelInput | None = None
        self._scans: set[LiveCalibrationSession] = set()
        self._previews: set[DesignerSession] = set()
        self._resources = AsyncExitStack()
        self._resources.callback(self.manager.detach_loop)
        self._resources.push_async_callback(asyncio.to_thread, self.manager.close_all)

    @property
    def data_dir(self) -> Path:
        """The storage directory shared by this engine and its host."""
        return self.manager.data_dir

    @property
    def running(self) -> bool:
        return self._loop is not None and not self._closed

    def require_running(self) -> None:
        """Require an active engine on its owning event loop before starting a service."""
        if not self.running:
            raise EngineNotRunningError("The engine is not running")
        if self._loop is not asyncio.get_running_loop():
            raise RuntimeError("Use the engine on the loop that started it")

    @property
    def drivers(self) -> tuple[DriverInfo, ...]:
        """Describe enabled drivers without inspecting individual devices or running discovery."""
        self.require_running()
        return self.manager._drivers._descriptions()

    @property
    def devices(self) -> Mapping[str, RuntimeTarget]:
        """A read-only snapshot of registered devices in inventory order."""
        self.require_running()
        return MappingProxyType({dev.id: RuntimeTarget(self, dev) for dev in self.manager.ordered_devices()})

    def display_target(self, display_id: str) -> RuntimeTarget:
        """Bind a control or calibration session to a live display registration.

        Complete selections can control all their devices. Partial and unresolved
        output maps remain in the catalog for preview and repair.
        """
        self.require_running()
        if not isinstance(display_id, str):
            raise KeyError(display_id)
        if display_id.startswith("device:"):
            target = self.manager.devices.get(display_id.removeprefix("device:"))
        else:
            target = self.manager.displays.get(display_id)
            if target is not None and not target.live:
                raise KeyError(display_id)
        if target is None:
            raise KeyError(display_id)
        return RuntimeTarget(self, target)

    @property
    def live_displays(self) -> Mapping[str, RuntimeTarget]:
        """Read-only handles for every live display, keyed by full display ID."""
        self.require_running()
        targets = (RuntimeTarget(self, target) for target in (
            *self.manager.ordered_devices(), *self.manager.ordered_displays(),
        ))
        return MappingProxyType({target.display_id: target for target in targets})

    def _states(self, *, assembled: bool) -> list[dict[str, Any]]:
        """Take one target lock at a time while membership stays fixed."""
        with self.manager._state_lock:
            targets = self.manager.ordered_displays() if assembled else self.manager.ordered_devices()
            return [_read_state(target) for target in targets]

    def _snapshot(self) -> EngineSnapshot:
        with self.manager._state_lock:
            return {
                "live_displays": [live_display(row) for assembled in (False, True)
                                  for row in self._states(assembled=assembled)],
                "active_runs": self.manager.control.active_runs(),
                "external_controls": self.manager.control.external_views(),
            }

    async def snapshot(self) -> EngineSnapshot:
        """Read the live display inventory without polling hardware or blocking the loop."""
        return await self._call(self._snapshot)

    async def control_snapshot(self) -> ControlSnapshot:
        """Capture one inventory order and bind controls without polling drivers."""
        def capture(device: ManagedDevice) -> DeviceControl:
            live = _read_state(device)
            r, g, b = live["rgb"]
            return DeviceControl(
                target=RuntimeTarget(self, device), name=live["name"], capabilities=device.capabilities,
                on=live["on"], brightness=live["brightness"], mode=live["mode"], rgb=(r, g, b),
                kelvin=live["kelvin"], effect=live["effect"], speed=live["speed"], palette=live["palette"],
                reverse=live["reverse"], stream_fps=live["stream_fps"],
                ddp_enabled=live["ddp_enabled"], ddp_fps=live["ddp_fps"],
                control_mode=live["control"]["mode"], control_guard=live["control"].get("guard"),
                state_pending=live.get("state_pending", False),
            )

        def read() -> ControlSnapshot:
            # As in snapshot(), hold only one strand lock at a time.
            with self.manager._state_lock:
                return ControlSnapshot(
                    devices=tuple(capture(d) for d in self.manager.ordered_devices()),
                    stream_effects=(*STREAM_EFFECTS, *self.manager.preset_store.stream_names()),
                    favorite_scenes=tuple(self.manager.catalog.favorite_labels()),
                )

        return await self._call(read)

    async def list_devices(self) -> list[dict[str, Any]]:
        """Read detached device state without waiting on display commands."""
        return await self._call(lambda: self._states(assembled=False))

    async def light_targets(self) -> dict[str, Any]:
        """List primary light IDs and complete saved spaces for light clients."""
        return await self._call(self._spaces.light_targets)

    async def light_inventory(self) -> dict[str, Any]:
        """Small polling snapshot for controls. Keep layouts and effect catalogs out."""
        def read() -> dict[str, Any]:
            with self.manager._state_lock:
                return {
                    "devices": self._states(assembled=False),
                    "active_runs": self.manager.control.active_runs(),
                    "display_states": {
                        d.display_id: d.light_state(d.members()) for d in self.manager.ordered_displays()
                    },
                }

        return await self._call(read)

    def publish_bridge_status(self, name: str, status: dict[str, Any]) -> None:
        """Post a public status change from the engine loop or a bridge worker.

        Validate even outside the running lifetime, but only deliver while
        running. Tuples become JSON arrays, including RGB color triples.
        """
        if type(name) is not str or not name.isascii() or not name.isidentifier() or name == "type":
            raise ValueError("Expected an ASCII bridge identifier other than 'type'")
        if type(status) is not dict:
            raise ValueError("Bridge status must be a JSON object")
        payload = _copy_status(status)
        if self.running:
            self.manager.broadcast(f"{name}_status", {name: payload})

    @asynccontextmanager
    async def events(self) -> AsyncIterator[AsyncIterator[dict[str, Any]]]:
        """Subscribe to an initial inventory snapshot followed by state changes.

        Each reader has a private bounded buffer. If it falls behind, its next
        update is a fresh snapshot. Leaving the context releases the reader.
        """
        self.require_running()
        # Subscribe before collecting so changes during startup are queued.
        with self.manager._event_buffer() as buffer:
            async def changes(event: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
                while self.running and not buffer.closed:
                    self.require_running()
                    yield event
                    update = await buffer.receive()
                    if not self.running or buffer.closed:
                        return
                    event = update if update is not None else {"type": "snapshot", **await self.snapshot()}

            initial = await self.snapshot()
            self.require_running()
            yield changes({"type": "snapshot", **initial})

    def register_audio_provider(self, provider_id: str, label: str) -> None:
        """Declare a passive normalized audio feed before the engine starts."""
        if self._loop is not None or self._closed:
            raise RuntimeError("Register audio providers before starting the engine")
        self._providers.register(provider_id, label)

    def audio_providers(self) -> list[dict]:
        """Return detached descriptors. Availability means a producer is open."""
        return self._providers.describe(self._audio_inputs)

    def resolve_audio(self, inputs: dict | None) -> str | None:
        return self._providers.binding(inputs)

    @asynccontextmanager
    async def audio_input(self, source: AudioSource = "sendspin") -> AsyncIterator[AudioInput]:
        """Reserve one music channel until exit, including pauses between streams."""
        self.require_running()
        provider = self._providers.resolve(source)
        if source in self._audio_inputs:
            raise RuntimeError(f"Audio input {source} already has a producer")
        channel = AudioInput(self.manager, provider, self.require_running)
        self._audio_inputs[source] = channel
        try:
            yield channel
        finally:
            channel._begin_close()
            try:
                await drain(channel._close())
            finally:
                self._audio_inputs.pop(source, None)

    @asynccontextmanager
    async def pixel_input(self) -> AsyncIterator[PixelInput]:
        """Reserve the direct RGB channel for one producer, including DDP and Art-Net."""
        self.require_running()
        if self._pixels is not None:
            raise RuntimeError("Pixel input already has a producer")
        pixels = self._pixels = PixelInput(self.manager, self.require_running)
        try:
            yield pixels
        finally:
            pixels._begin_close()
            try:
                await drain(pixels._close())
            finally:
                self._pixels = None

    @asynccontextmanager
    async def designer(
        self, *, live_audio: LiveAudio | None = None, preview_pixels: int = DEFAULT_PREVIEW_PIXELS,
    ) -> AsyncIterator[DesignerSession]:
        """Set the untargeted preview size. A selected device or display supplies its own geometry.

        Hosts accepting untrusted input should cap preview_pixels before opening
        a session. The session allocates one point per requested preview pixel.
        """
        self.require_running()
        preview = DesignerSession(self, live_audio, preview_pixels=preview_pixels)
        self._previews.add(preview)
        try:
            yield preview
        finally:
            try:
                await drain(preview._close())
            finally:
                self._previews.discard(preview)

    async def scene_catalog(self) -> SceneCatalogSnapshot:
        """Read detached scene choices without exposing the controller payloads."""
        def read() -> SceneCatalogSnapshot:
            catalog = self.manager.catalog
            return {"scenes": catalog.summary_list(), "favorite_scenes": catalog.favorite_labels()}

        return await self._call(read)

    async def display_catalog(self) -> dict[str, Any]:
        """Return current device layouts, live assemblies and saved logical displays."""
        return await self._call(self._displays.catalog)

    async def save_display(
        self, values: Mapping[str, Any], *, revision: str, display_id: str | None = None,
    ) -> dict[str, Any]:
        """Create or replace a point layout or a display built from whole devices."""
        self.require_running()
        if not isinstance(values, Mapping):
            raise ValueError("Expected a display object")
        snapshot = copy_config(dict(values))
        return await self._call(lambda: self._displays.edit(revision, display_id, snapshot))

    async def delete_display(self, display_id: str, *, revision: str) -> dict[str, Any]:
        """Delete a named display, preserving the physical devices and other layouts."""
        return await self._call(lambda: self._displays.edit(revision, display_id, None))

    async def compile_displays(self, display_ids: list[str]) -> DisplayPlan:
        """Resolve selected defaults and named displays before rendering any frames."""
        self.require_running()
        ids = copy_config(display_ids)
        return await self._call(lambda: self._displays.compile(ids))

    async def compile_display(self, display_id: str, *, revision: str | None = None) -> PlaybackPlan:
        """Build an effect or music preview for one display without opening an output."""
        return await self._call(lambda: self._spaces.compile(DisplaySelection(display_id), revision).snapshot())

    async def command_display(
        self, display_id: str, values: Mapping[str, Any], *, revision: str,
    ) -> dict[str, list[str]]:
        """Apply a single combined light command to a complete display."""
        return await self._command_selection(DisplaySelection(display_id), values, revision)

    async def tune_space(self, space_id: str, values: Mapping[str, Any], *, revision: str) -> dict:
        """Update only this Space's render settings while keeping any playback alive."""
        if not isinstance(values, Mapping):
            raise ValueError("Expected Space tuning settings")
        settings = dict(values)
        return await self._call(lambda: self._spaces.tune(space_id, revision, settings))

    async def command_space(
        self, space_id: str, values: Mapping[str, Any], *, revision: str,
    ) -> dict[str, list[str]]:
        """Control the combined outputs of a saved space, once per device."""
        if not isinstance(space_id, str) or not space_id:
            raise ValueError("Choose a saved space")
        return await self._command_selection(space_id, values, revision)

    async def _command_selection(
        self, selection: DisplaySelection | str, values: Mapping[str, Any], revision: str,
    ) -> dict[str, list[str]]:
        if not isinstance(revision, str) or not revision:
            raise ValueError("Provide the catalog revision")
        if not isinstance(values, Mapping):
            raise ValueError("Expected a light command")
        command = display_command(dict(values))

        def resolve() -> list[ManagedDevice]:
            # Pin the same handles as playback. Never look up a replacement
            # by ID after validating the selection or starting any writes.
            devices = {d.id: d for d in self.manager.ordered_devices()}
            return bind_outputs(self._spaces.routes(selection, revision), devices)

        devices = await self._call(resolve)
        control = self.manager.control
        replacing = "rgb" in command or command.get("on") is False
        with control.transition(devices) as runs:
            control.check_external(devices, command)
            try:
                if replacing:
                    await self._call(lambda: control.replace(runs, devices, power_off=command.get("on") is False))
                members = await self._call(lambda: dispatch(
                    self.manager, devices, lambda d: d.apply_member_command(command)))
            finally:
                if replacing:
                    await self._call(lambda: control.finish_replacement(
                        runs, devices, power_off=command.get("on") is False))
        if members["failed"] or members["skipped"]:
            raise DisplayCommandError(members)
        return members

    async def start_display(
        self, display_id: str, *, revision: str, effect: str = WAVE, speed_mps: float | None = None,
        blackout_unselected: bool = False, audio_source: str | None = None, origin_id: str | None = None,
        style: dict | None = None, inputs: dict | None = None,
    ) -> dict[str, Any]:
        """Start one display using its display catalog revision and a dedicated session."""
        return await self._start_playback(DisplaySelection(display_id), revision, effect, speed_mps,
                                          blackout_unselected, audio_source, origin_id, style, inputs)

    @staticmethod
    def normalize_effect_style(style: dict | None) -> dict:
        """Validate and detach saved destination preferences before persisting them."""
        return EffectStyle.parse(style).as_dict()

    async def take_control(self, target_id: str, *, control_session_id: str, if_control: str) -> dict[str, Any]:
        """Reclaim only the observed destination, even if its registration has since changed."""
        self.require_running()
        if not all(isinstance(v, str) and v.strip() for v in (target_id, control_session_id, if_control)):
            raise ValueError("Provide a target, control session and guard")
        owner = self.manager.control.reclaim_input(target_id, control_session_id, if_control, time.monotonic())
        if owner:
            def release():
                failed = []
                for device in owner.devices:
                    try:
                        device.reclaim_input(owner)
                    except OSError:
                        failed.append(device.id)
                return failed

            failed = await self._call(release)
            return {"target_id": target_id, "control_session_id": control_session_id,
                    "operation_id": uuid4().hex, "local": "degraded" if failed else "reclaimed",
                    "failed_members": failed, "departure": "not_applicable"}
        return await drain(self._music_targets.take_control(target_id, control_session_id, if_control))

    async def music_catalog(self) -> dict[str, Any]:
        """Return logical audio targets and their physical eligibility."""
        return await self._call(self._spaces.music_catalog)

    @asynccontextmanager
    async def target_audio_input(self, target_id: str, *, effect: str = "Bass Pulse",
                                 speed_mps: float | None = None,
                                 origin_id: str | None = None, style: dict | None = None) -> AsyncIterator[TargetAudioInput]:
        """Reserve an independent music input without broadcasting to unrelated devices."""
        catalog = await self.music_catalog()
        row = next((r for r in catalog["targets"] if r["id"] == target_id), None)
        if row is None:
            raise KeyError(target_id)
        if row["issue"]:
            raise ValueError(row["issue"])
        if effect not in catalog["effects"]:
            raise ValueError("Unknown music effect")
        if speed_mps is not None and (type(speed_mps) not in (int, float) or not 0 < speed_mps <= 100):
            raise ValueError("Pulse speed must be positive and at most 100 m/s")
        if origin_id is not None and (not isinstance(origin_id, str) or origin_id not in row["display_ids"]):
            raise ValueError("Choose a pulse origin from the selected displays")
        if effect != "Bass Pulse" and (speed_mps is not None or origin_id is not None):
            raise ValueError("Only Bass Pulse takes a music origin or speed")
        self.require_running()
        router = self._music_targets
        if target_id in router.inputs:
            raise RuntimeError("Music target already has a producer")
        channel = TargetAudioInput(
            router, row, effect, speed_mps, origin_id, self.normalize_effect_style(style), self.require_running,
        )
        router.inputs[target_id] = channel
        try:
            yield channel
        finally:
            await drain(channel.close())

    async def space_catalog(self) -> dict[str, Any]:
        """List optional named selections and their available displays."""
        return await self._call(self._spaces.catalog)

    async def save_space(
        self, values: Mapping[str, Any], *, revision: str, space_id: str | None = None,
    ) -> dict[str, Any]:
        """Save or replace a space without taking ownership of any outputs."""
        self.require_running()
        if not isinstance(values, Mapping):
            raise ValueError("Expected a space object")
        snapshot = copy_config(dict(values))
        return await self._call(lambda: self._spaces.edit(revision, space_id, snapshot))

    async def delete_space(self, space_id: str, *, revision: str) -> dict[str, Any]:
        """Forget a space and keep all member displays."""
        return await self._call(lambda: self._spaces.edit(revision, space_id, None))

    async def compile_space(
        self, selection: str | Mapping[str, Any], *, revision: str | None = None,
    ) -> SpacePlan:
        """Compile a saved ID or a temporary placement without persisting or playing it."""
        self.require_running()
        snapshot = copy_config(dict(selection)) if isinstance(selection, Mapping) else selection
        return await self._call(lambda: self._spaces.compile(snapshot, revision).snapshot())

    @asynccontextmanager
    async def _track_scan(self, scan: LiveCalibrationSession) -> AsyncIterator[None]:
        self._scans.add(scan)
        try:
            yield
        finally:
            try:
                await scan.cancel()
            finally:
                self._scans.discard(scan)

    @asynccontextmanager
    async def space_scan(
        self, space_id: str, *, revision: str, reference: str, height_m: float, slot_ms: float = 185,
    ) -> AsyncIterator[SpaceSurvey]:
        """Flash all members and estimate their placements. Finish only returns a draft."""
        scan = await SpaceSurvey.open(self, space_id, revision, reference, height_m, slot_ms)
        async with self._track_scan(scan):
            yield scan

    async def space_scan_replay(self, space_id: str) -> dict:
        """Download the latest survey independently of the saved placements."""
        return await read_survey(self, space_id)

    async def start_space(
        self, selection: str | Mapping[str, Any], *, revision: str, effect: str = WAVE,
        speed_mps: float | None = None, blackout_unselected: bool = False,
        audio_source: str | None = None, origin_id: str | None = None, style: dict | None = None,
        inputs: dict | None = None,
    ) -> dict[str, Any]:
        """Start one engine-owned playback session using the preview's exact routing."""
        self.require_running()
        snapshot = copy_config(dict(selection)) if isinstance(selection, Mapping) else selection
        return await self._start_playback(snapshot, revision, effect, speed_mps, blackout_unselected,
                                          audio_source, origin_id, style, inputs)

    async def _start_playback(
        self, selection: DisplaySelection | str | dict, revision: str, effect: str, speed_mps: float | None,
        blackout_unselected: bool, audio_source: str | None, origin_id: str | None, style: dict | None,
        inputs: dict | None,
    ) -> dict[str, Any]:
        self.require_running()
        settings = EffectStyle.parse(style).as_dict()
        provider = self.resolve_audio(inputs)
        key = f"space:{uuid4().hex}"
        source = FrameSource("space", key, override="stream")
        # Older Live Sync clients explicitly arm the bridge and require
        # per-device opt-in. Never infer this policy from a passive binding.
        if audio_source is not None:
            if audio_source != "sendspin" or inputs is not None:
                raise ValueError("Choose either a direct input or Sendspin Live Sync")
            provider = audio_source
            source = FrameSource(audio_source, key, controller="live_sync")
        try:
            return await self._call(lambda: self._playback.start(
                source, selection, revision, effect, speed_mps, blackout_unselected, origin_id, settings,
                provider=provider,
            ))
        except asyncio.CancelledError:
            await drain(asyncio.to_thread(self._playback.close, only=key))
            raise

    async def update_inputs(self, session_id: str, *, inputs: dict, if_control: str) -> dict[str, Any]:
        """Edit the signal binding of one exact direct playback."""
        if not isinstance(inputs, dict):
            raise ValueError("Provide a binding object")
        provider = self.resolve_audio(inputs)
        return await self._call(lambda: self._playback.update_inputs(session_id, provider, if_control))

    async def update_animation(self, session_id: str, *, effect: str, speed_mps: float | None = None,
                               style: dict | None = None) -> dict[str, Any]:
        """Change one manual animation while retaining its physical writers."""
        settings = EffectStyle.parse(style).as_dict()
        return await self._call(lambda: self._playback.set_animation(session_id, effect, speed_mps, settings))

    async def playback_status(self) -> dict[str, Any]:
        """Read live sessions and recent results, with the latest live session at the top level."""
        self.require_running()
        return self._playback.status()

    async def stop_effects(self, targets: list[dict[str, str]]) -> list[dict[str, Any]]:
        """Stop only the observed direct runs. A missing or stale handle never widens scope."""
        self.require_running()
        if not isinstance(targets, list) or not targets:
            raise ValueError("Supply at least one target and control guard")
        keys: dict[tuple[str, str], None] = {}
        for row in targets:
            if (not isinstance(row, dict) or row.keys() != {"target_id", "if_control"}
                    or not all(isinstance(v, str) and v for v in row.values())):
                raise ValueError("Expected target_id and if_control")
            keys[row["target_id"], row["if_control"]] = None

        control = self.manager.control

        async def finish(key: str, guard: str, run: Run | None) -> dict[str, Any]:
            result = {"target_id": key, "if_control": guard}
            if run is None:
                return {**result, "status": "stale"}
            try:
                await asyncio.to_thread(control.finish_stop, run)
            except (LayoutConflictError, KeyError):
                return {**result, "status": "stale"}
            except DisplayCommandError as exc:
                return {**result, "status": "failed", **exc.details()}
            except OSError:
                return {**result, "status": "failed", "error": "Could not restore the previous output"}
            return {**result, "status": "stopped"}

        async def stop_batch() -> list[dict[str, Any]]:
            with control.reserve_stops(set(keys)) as admitted:
                for run in admitted.values():
                    control.signal_stop(run)
                return await asyncio.gather(*(finish(*key, admitted.get(key)) for key in keys))

        # Cancellation or shutdown must drain restoration after signalling.
        return await self._track(asyncio.create_task(stop_batch()))

    async def stop_playback(self, session_id: str) -> dict[str, Any]:
        """Stop only this session and wait for all owned outputs to be released."""
        return await self._call(lambda: self._playback.stop(session_id))

    # Existing space clients share the same session registry and cancellation checks.
    space_playback = playback_status
    stop_space = stop_playback

    async def preset_catalog(self) -> PresetCatalog:
        """Read the custom presets and available stream and music names together."""
        return await self._call(self.manager.preset_store.catalog)

    async def list_presets(self) -> list[dict[str, Any]]:
        """Read detached custom preset definitions."""
        return await self._call(self.manager.preset_store.list_dicts)

    async def save_preset(self, values: Mapping[str, Any]) -> PresetChange:
        """Create or replace a custom preset and publish updated effect choices."""
        self.require_running()
        if not isinstance(values, Mapping):
            raise ValueError("Expected a preset object")
        try:
            raw = deepcopy(dict(values))
        except (RecursionError, TypeError) as exc:
            raise ValueError("Expected a copyable preset with limited nesting") from exc
        return await self._call(lambda: self._presets.save(raw))

    async def delete_preset(self, preset_id: str) -> PresetChange:
        """Delete by ID, resetting active selections. Raise KeyError for a missing ID."""
        self.require_running()
        if not isinstance(preset_id, str) or not preset_id.strip():
            raise ValueError("Expected a preset ID")
        return await self._call(lambda: self._presets.delete(preset_id))

    async def driver_candidates(self, driver: str) -> list[dict[str, str]]:
        """List available outputs without opening them or changing the inventory."""
        return await self._call(lambda: self.manager._drivers._list_candidates(driver))

    async def discover(self, *, driver: str | None = None, timeout: float = 2.5) -> list[dict[str, Any]]:
        """Run one or all providers, persist new devices and return the full inventory."""
        self.require_running()
        services = self.manager._drivers._discovery_services(driver, timeout)
        return await self._call(lambda: deepcopy(self.manager._scan_devices(services, timeout)))

    async def add_device(self, entry: Mapping[str, Any]) -> RuntimeTarget:
        """Persist a device and return a handle bound to this exact registration."""
        self.require_running()
        if not isinstance(entry, Mapping):
            raise ValueError("Expected a device object")
        row = copy_config(dict(entry))

        def add() -> RuntimeTarget:
            # Bind to the actual object returned by the worker, never an ID lookup.
            return RuntimeTarget(self, self.manager.add_device(row))

        return await self._call(add)

    async def add_lan_address(
        self, ip: str, *, suggested_id: str | None = None,
        name: str | None = None, sku: str = "H6870",
    ) -> RuntimeTarget:
        """Find a LAN device by IP or add one, allocating a unique ID if necessary."""
        device = await self._call(lambda: self.manager._add_device(ip, suggested_id, name, sku))
        return RuntimeTarget(self, device)

    async def reorder_devices(self, device_ids: list[str]) -> list[dict[str, Any]]:
        """Move known IDs to the front, retaining the relative order of the rest."""
        self.require_running()
        if not isinstance(device_ids, list) or not all(isinstance(i, str) for i in device_ids):
            raise ValueError("Expected a list of device IDs")
        order = list(device_ids)
        return await self._call(lambda: deepcopy(self.manager.reorder_devices(order)))

    async def assemble_display(
        self, *, name: str, member_ids: list[str], arrangement: str = "stacked",
        offsets: dict[str, list[float]] | None = None, local_id: str | None = None,
    ) -> RuntimeTarget:
        """Persist a display and return its command handle."""
        self.require_running()
        validate_assembly_fields({
            "name": name, "member_ids": member_ids, "arrangement": arrangement,
            "offsets": {} if offsets is None else offsets,
        })
        members = list(member_ids)
        positions = copy_config(offsets)

        def create() -> RuntimeTarget:
            # Keep validation and handle binding in the same registration
            # transaction as the manager's persisted write.
            with self.manager._state_lock:
                for member in members:
                    if member not in self.manager.devices:
                        raise KeyError(member)
                target = self.manager.register_display(
                    name=name, member_ids=members, arrangement=arrangement, offsets=positions,
                    local_id=local_id,
                )
                return RuntimeTarget(self, target)

        return await self._call(create)

    async def _call(self, operation: Callable[[], _T]) -> _T:
        self.require_running()
        # Track actual I/O, not the caller, which may be cancelled or outlive us.
        return await self._track(asyncio.create_task(asyncio.to_thread(operation)))

    async def _track(self, task: asyncio.Task[_T]) -> _T:
        self._pending.add(task)
        try:
            return await drain(task)
        finally:
            self._pending.discard(task)

    async def _stop_audio(self) -> None:
        async with AsyncExitStack() as closing:
            for channel in self._audio_inputs.values():
                closing.push_async_callback(channel._close)
            self._audio_inputs.clear()

    async def _stop_pixels(self) -> None:
        if self._pixels is not None:
            try:
                await self._pixels._close()
            finally:
                self._pixels = None

    async def _stop_sessions(self) -> None:
        await asyncio.gather(
            *(scan.cancel() for scan in self._scans),
            *(preview._close() for preview in self._previews),
        )
        self._scans.clear()
        self._previews.clear()

    async def _wait_for_calls(self) -> None:
        # Each caller receives its own error. Shutdown waits for all of them.
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)

    async def start(self) -> None:
        """Load the inventory and start maintenance once on the caller's loop."""
        async with self._lifecycle:
            if self._closed or self.running:
                raise RuntimeError("An engine runtime can only be started once")
            loop = asyncio.get_running_loop()
            self.manager.attach_loop(loop)
            try:
                await drain(asyncio.to_thread(self.manager.initialize_devices))
                await self._resources.enter_async_context(maintain_devices(self.manager, running=lambda: self.running))
                self._resources.push_async_callback(asyncio.to_thread, self._playback.close)
                self._resources.push_async_callback(self._wait_for_calls)
                self._resources.push_async_callback(self._stop_sessions)
                self._resources.push_async_callback(self._stop_audio)
                self._resources.push_async_callback(self._music_targets.close)
                self._resources.push_async_callback(self._stop_pixels)
            except BaseException:
                self._closed = True
                await drain(self._resources.aclose())
                raise
            self._loop = loop

    async def stop(self) -> None:
        """Drain accepted calls and maintenance before closing drivers. Safe to repeat."""
        async with self._lifecycle:
            if self._closed:
                return
            if self._loop is not None and self._loop is not asyncio.get_running_loop():
                raise RuntimeError("Stop the engine on the loop that started it")
            self._closed = True
            self._loop = None
            self.manager._close_streams()
            if self._pixels is not None:
                self._pixels._begin_close()
            # Close admission and stop queued beacon steps on the same loop
            # turn. _stop_sessions still drains all releases before driver close.
            for scan in self._scans:
                scan._begin_cancel()
            await drain(self._resources.aclose())

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
