"""Direct control is scoped to registered outputs, independently of frame delivery."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
import threading
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4

from ..devices import DeviceCapabilities
from .commands import normalize_command
from .pacing import FramePacer
from .placement import LayoutConflictError

if TYPE_CHECKING:
    from .animations import EffectStyle
    from .arbiter import FrameSource
    from .device_manager import ManagedDevice
    from .display_runtime import ManagedDisplay
    from .playback import _Session


@dataclass(frozen=True, eq=False, slots=True)
class Run:
    """An admission record. The worker remains the authority on execution state."""

    key: str
    target_id: str | None
    devices: tuple[ManagedDevice, ...]
    worker: ManagedDevice | ManagedDisplay | _Session
    kind: str
    pacer: FramePacer | None

    def matches(self, target_id: str, devices: list[ManagedDevice]) -> bool:
        if self.target_id != target_id:
            return False
        if self.kind == "playback":
            return set(self.devices) == set(devices) and self.worker.playback.matches(target_id, devices)
        return self.devices == tuple(devices)

    def foreground(self) -> bool:
        # A missing lease is normal during startup or backoff. An accepted
        # frame from another controller temporarily removes direct actions.
        lease = self.key if self.kind == "playback" else self.target_id
        return all((s := d.frame_source) is None or s.session_id == lease for d in self.devices)

    def actions(self) -> list[str]:
        actions = []
        if self.kind != "playback" or self.worker._state in ("starting", "playing", "waiting", "pausing"):
            actions.append("stop")
            if self.kind == "stream" or (self.kind == "playback" and self.worker.editable):
                actions.append("edit")
        return actions


@dataclass(eq=False, slots=True)
class OneWaySession:
    """One inferred activity interval. The sender has no remote leave command."""

    request: FrameSource
    devices: tuple[ManagedDevice, ...]
    effect: str | None = None
    key: str = field(default_factory=lambda: uuid4().hex)
    guard: str = field(default_factory=lambda: uuid4().hex)
    revoked: bool = False

    @property
    def target_id(self) -> str:
        return self.request.display_id or "device:" + self.devices[0].id

    def control_view(self, exact: bool) -> dict:
        allowed = exact and not self.revoked
        return {"mode": "external", "controller": self.request.kind,
                "execution": "external_frames" if self.request.kind == "ddp" else "wavefront",
                "one_way": True,
                "owner_target_id": self.target_id, "control_session_id": self.key,
                "device_ids": [d.id for d in self.devices], "effect": self.effect, "phase": "playing",
                "guard": self.guard if allowed else None, "actions": ["take_control"] if allowed else []}


class ControlCoordinator:
    """One index per manager. Keys are registration objects, never reusable IDs.

    Reserve a transition under the lock, then release the lock before any
    command, worker join or driver I/O. Disjoint commands remain independent.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[ManagedDevice, Run] = {}
        self._external: dict[ManagedDevice, _Session | OneWaySession] = {}
        self._audio_blocks: dict[tuple[ManagedDevice, str], float] = {}
        self._busy: set[ManagedDevice] = set()
        self._stopping: set[Run] = set()
        self._pending: set[ManagedDevice] = set()

    def admit_external(self, session: _Session | OneWaySession, devices: list[ManagedDevice]) -> None:
        # Keep the direct admission pinned while the visitor owns delivery.
        with self._lock:
            for device in devices:
                owner = self._external.get(device)
                # Device arbitration has checked the transport priority. A
                # named destination retains the whole selection until it ends.
                blocked = isinstance(session, OneWaySession) and (
                    session.revoked or (device, session.request.kind) in self._audio_blocks)
                if (blocked or device in self._pending or device in self._busy
                        or (owner and not isinstance(owner, OneWaySession))):
                    raise LayoutConflictError("Another controller is using these lights")
            for device in devices:
                self._external[device] = session
                device._control_changed.set()

    def uncover_pixels(self, session: OneWaySession) -> None:
        with self._lock:
            if not session.revoked:
                device, = session.devices
                self._external[device] = session
                device._control_changed.set()

    def release_input(self, device: ManagedDevice, session: OneWaySession) -> None:
        with self._lock:
            if self._external.get(device) is session:
                del self._external[device]
                device._control_changed.set()

    def audio_exclusions(self, kind: str, now: float, timeout: float) -> set[str]:
        """A suppressed packet extends the block, never a hardware lease."""
        with self._lock:
            excluded = set()
            for key, last in tuple(self._audio_blocks.items()):
                device, source = key
                if device._closed or now - last >= timeout:
                    del self._audio_blocks[key]
                elif source == kind:
                    self._audio_blocks[key] = now
                    excluded.add(device.id)
            return excluded

    def suppress_audio(self, device: ManagedDevice, kind: str, now: float) -> None:
        with self._lock:
            self._audio_blocks[device, kind] = now

    def end_audio(self, kind: str) -> None:
        with self._lock:
            for key in tuple(self._audio_blocks):
                if key[1] == kind:
                    del self._audio_blocks[key]

    def reclaim_input(self, target: str, key: str, guard: str, now: float) -> OneWaySession | None:
        with self._lock:
            session = next((s for s in self._external.values()
                            if isinstance(s, OneWaySession) and s.key == key), None)
            if not session:
                return None
            if (session.revoked or session.target_id != target or session.guard != guard
                    or any(self._external.get(d) is not session for d in session.devices)):
                raise LayoutConflictError("Input changed. Refresh before taking control.")
            session.revoked = True
            if session.request.kind != "ddp":
                for device in session.devices:
                    self._audio_blocks[device, session.request.kind] = now
            return session

    def external(self, device: ManagedDevice) -> _Session | OneWaySession | None:
        with self._lock:
            return self._external.get(device)

    def direct(self, device: ManagedDevice) -> Run | None:
        with self._lock:
            return self._runs.get(device)

    def check_external(self, devices: list[ManagedDevice], cmd: dict) -> None:
        if cmd.get("on") is False:
            return
        if cmd.keys() & {"scene", "rgb", "kelvin", "effect", "speed", "custom_colors", "palette", "stop_effect"}:
            if any(self.external(d) for d in devices):
                raise LayoutConflictError("Take control of the external input first")

    def fence(self, devices: set[ManagedDevice]) -> None:
        with self._lock:
            self._pending.update(devices)

    def unfence(self, device: ManagedDevice) -> None:
        with self._lock:
            self._pending.discard(device)

    def pending(self, device: ManagedDevice) -> bool:
        with self._lock:
            return device in self._pending

    @contextmanager
    def transition(self, devices: list[ManagedDevice]) -> Iterator[tuple[Run, ...]]:
        with self._lock:
            runs = tuple(dict.fromkeys(self._runs[d] for d in devices if d in self._runs))
            scope = set(devices)
            for run in runs:
                scope.update(run.devices)
            if self._busy.intersection(scope) or self._pending.intersection(scope):
                raise LayoutConflictError("Another command is changing these lights")
            self._busy.update(scope)
        try:
            yield runs
        finally:
            with self._lock:
                self._busy.difference_update(scope)

    @contextmanager
    def reserve_stops(self, keys: set[tuple[str, str]]) -> Iterator[dict[tuple[str, str], Run]]:
        """Claim the observed runs together. A stale pair can never select its successor."""
        admitted = {}
        scope = set()
        with self._lock:
            for run in dict.fromkeys(self._runs.values()):
                if not run.target_id or not run.target_id.startswith(("device:", "display:")):
                    continue
                key = (run.target_id, run.key)
                if key not in keys or (self._busy | self._pending).intersection(run.devices):
                    continue
                if run.kind == "playback" and not run.worker.playback.complete:
                    continue
                if "stop" in run.actions() and run.foreground():
                    admitted[key] = run
                    scope.update(run.devices)
            self._busy.update(scope)
            self._stopping.update(admitted.values())
        try:
            yield admitted
        finally:
            with self._lock:
                self._busy.difference_update(scope)
                self._stopping.difference_update(admitted.values())

    @staticmethod
    def signal_stop(run: Run) -> None:
        if run.kind == "playback":
            run.worker.request_stop()
        elif run.pacer is not None:
            # Never look up a replacement pacer through the mutable worker.
            run.pacer.stop()

    def finish_stop(self, run: Run) -> None:
        if run.kind == "playback":
            run.worker.done.wait()
            result = run.worker.status()
            if result["state"] == "failed":
                raise OSError(result["error"])
            return
        with run.worker._state_lock:
            with self._lock:
                if not any(self._runs.get(d) is run for d in run.devices):
                    raise LayoutConflictError("Playback changed. Refresh before continuing.")
            run.worker.apply_command({"stop_effect": True})

    def command(self, target: ManagedDevice | ManagedDisplay, target_id: str,
                payload: dict[str, Any], check_registered: Callable[[], None]) -> dict[str, Any]:
        """Validate on the original registration, drain peers, then recheck before writing."""
        assembled = target_id.startswith("display:")
        # Do not wait on a state lock held by a timed-out driver.
        if not assembled and self.pending(target):
            raise LayoutConflictError("A previous write is still in progress")
        payload = payload.copy()
        guarded = "if_control" in payload
        expected = payload.pop("if_control", None)
        with target._state_lock:
            check_registered()
            devices = target.members() if assembled else [target]
            if "retry_save" in payload:
                if not assembled or guarded or len(payload) != 1 or not isinstance(payload["retry_save"], str):
                    raise ValueError("Use retry_save alone on an assembled display")
                if payload["retry_save"] != target.unsaved_preferences:
                    raise LayoutConflictError("Settings changed. Refresh before retrying.")
                target._on_change(target)
                return deepcopy(target.to_dict())
            if "recall_saved_solid" in payload:
                if not assembled or len(payload) != 1 or payload["recall_saved_solid"] is not True:
                    raise ValueError("Use recall_saved_solid alone on an assembled display")
                payload = target.recall_saved_solid()
            cmd = normalize_command(payload, catalog=target.catalog, presets=target.preset_store,
                                    sync_source=target.sync_source,
                                    capabilities=DeviceCapabilities.combined([d.capabilities for d in devices]))

        def apply() -> dict[str, Any]:
            with target._state_lock:
                check_registered()
                if assembled and devices != target.members():
                    raise LayoutConflictError("Light membership changed. Refresh before continuing.")
                return deepcopy(target.apply_command(payload) if payload else target.to_dict())

        with self.transition(devices) as runs:
            self.check_external(devices, cmd)
            run = runs[0] if len(runs) == 1 and runs[0].matches(target_id, devices) else None
            if run and not run.foreground() and (guarded or cmd.get("stop_effect")):
                raise LayoutConflictError("Another controller is using these lights")
            if guarded and (not run or run.key != expected or not run.actions()):
                raise LayoutConflictError("Light control changed. Refresh before continuing.")
            takeover = cmd.get("on") is False or bool(cmd.keys() & {"scene", "rgb", "kelvin"})
            if takeover:
                try:
                    self.replace(runs, devices, power_off=cmd.get("on") is False)
                    return apply()
                finally:
                    self.finish_replacement(runs, devices, power_off=cmd.get("on") is False)

            editing = {"effect", "palette", "custom_colors", "speed", "stop_effect"}
            if not run and (runs or any((s := d.frame_source) and s.playback for d in devices)):
                if cmd.keys() & editing:
                    raise LayoutConflictError("Edit playback on its original display, space or music destination")
                payload.pop("on", None)
            if run and run.kind == "playback":
                if cmd.get("stop_effect"):
                    self.signal_stop(run)
                    self.finish_stop(run)
                    for key in ("stop_effect", "effect", "scene"):
                        payload.pop(key, None)
                elif cmd.keys() & editing:
                    if not run.worker.editable:
                        raise LayoutConflictError("This playback does not accept animation edits")
                    run.worker.edit_controls(cmd)
                    for key in editing:
                        payload.pop(key, None)
                # HA includes on=true on edits. Never recall a solid underneath playback.
                payload.pop("on", None)
            return apply()

    def replace(self, runs: tuple[Run, ...], devices: list[ManagedDevice], *, power_off: bool = False) -> None:
        """Retire intersecting animations, restoring only the untouched peers."""
        selected = frozenset(devices)
        sessions = [run.worker.request_stop(selected) for run in runs if run.kind == "playback"]
        for run in runs:
            if run.kind == "stream" and hasattr(run.worker, "yield_stream"):
                run.worker.yield_stream(release_members={d.id for d in run.devices if d not in selected})
        if power_off:
            visitors = {v for d in devices if (v := self.external(d)) and not isinstance(v, OneWaySession)}
            for visitor in visitors:
                sessions.append(visitor.request_off(selected))
        for done in sessions:
            done.wait()

    def finish_replacement(self, runs: tuple[Run, ...], devices: list[ManagedDevice], *, power_off: bool) -> None:
        # A successful replacement has cleared its old lease. A failed write
        # must still release it, using only the original registration and ID.
        for run in runs:
            key = run.key if run.kind == "playback" else run.target_id
            if run.kind == "scene" or key is None:
                continue
            for d in run.devices:
                if d in devices and not self.pending(d) and d._owner == key:
                    if power_off:
                        # Never compensate a failed Off by powering the lamp on.
                        d.discard_stream(key)
                    else:
                        d.release_realtime_source(key)
            if run.kind == "stream" and hasattr(run.worker, "finish_stream_yield"):
                run.worker.finish_stream_yield()

    def register(self, owner, devices: list[ManagedDevice], target_id: str | None, kind: str, *,
                 binding: list[ManagedDevice] | None = None) -> Run:
        key = owner.source.session_id if kind == "playback" else uuid4().hex
        pacer = owner._stream_pacer if kind == "stream" else None
        run = Run(key, target_id, tuple(binding or devices), owner, kind, pacer)
        with self._lock:
            if kind == "playback" and self._external.keys() & set(devices):
                raise LayoutConflictError("Take control of the external input first")
            if kind == "playback" and (self._busy | self._pending).intersection(devices):
                raise LayoutConflictError("Another command is changing these lights")
            if kind != "scene" and any(
                (prior := self._runs.get(d)) and prior.kind != "scene" and prior.worker is not owner
                for d in devices
            ):
                raise LayoutConflictError("Another playback is using these lights")
            for d in devices:
                self._runs[d] = run
                if owner is not d:
                    d._control_changed.set()
        return run

    def owns(self, worker, devices: list[ManagedDevice]) -> bool:
        with self._lock:
            return any((run := self._runs.get(d)) and run.worker is worker for d in devices)

    def forget_scene(self, device: ManagedDevice) -> None:
        with self._lock:
            run = self._runs.get(device)
            if run and run.kind == "scene":
                del self._runs[device]

    def retire(self, worker) -> None:
        with self._lock:
            for d, owner in tuple(self._external.items()):
                if owner is worker:
                    del self._external[d]
                    d._control_changed.set()
            for d, run in tuple(self._runs.items()):
                if run.worker is worker:
                    del self._runs[d]
                    if worker is not d:
                        d._control_changed.set()

    def external_views(self) -> list[dict[str, Any]]:
        with self._lock:
            visitors = tuple(dict.fromkeys(self._external.values()))
        return [visitor.control_view(True) for visitor in visitors]

    def active_runs(self) -> list[dict[str, Any]]:
        """Keep a direct session visible even if its layout has been deleted."""
        with self._lock:
            registrations = self._runs.copy()
            external = set(self._external)
            stopping = self._stopping.copy()
        rows = []
        for run in dict.fromkeys(registrations.values()):
            members = [d for d in run.devices if registrations.get(d) is run]
            display = run.target_id and run.target_id.startswith(("device:", "display:"))
            eligible = bool(display and run.matches(run.target_id, list(run.devices)) and run.foreground())
            row = self._describe(run, eligible, run in stopping, members)
            held = [d.id for d in members if d in external]
            if held:
                row.update(phase="suspended" if len(held) == len(members) else "partial",
                           suspended_device_ids=held, actions=[], guard=None)
            rows.append({**row, "device_ids": [d.id for d in members]})
        return rows

    def view(self, target_id: str, devices: list[ManagedDevice]) -> tuple[dict[str, Any], EffectStyle | None]:
        """Use the owner's style even before the last output acquires its first lease."""
        with self._lock:
            visitors = [self._external[d] for d in devices if d in self._external]
            registrations = {d: self._runs[d] for d in devices if d in self._runs}
            runs = set(registrations.values())
            stopping = bool(self._stopping.intersection(runs))
        if visitors:
            visitor = visitors[0]
            if len(visitors) != len(devices) or any(v is not visitor for v in visitors):
                return {"mode": "mixed", "actions": [],
                        "owners": sorted({v.control_view(False)["owner_target_id"] for v in visitors})}, None
            if isinstance(visitor, OneWaySession):
                return visitor.control_view(target_id == visitor.target_id and set(devices) == set(visitor.devices)), None
            exact = visitor.playback.matches(target_id, devices)
            return visitor.control_view(exact), visitor.playback.settings.style if exact else None
        if len(runs) != 1:
            if runs:
                return {"mode": "mixed", "actions": [],
                        "owners": sorted({r.target_id for r in runs if r.target_id})}, None
            return {"mode": "idle", "actions": []}, None
        run, = runs
        if not run.foreground():
            # effective_controls describes the current input from its lease.
            return {"mode": "idle", "actions": [], "suspended_playback_id": run.key}, None
        owned = run.matches(target_id, devices)
        style = None
        if owned and run.kind == "playback":
            style = run.worker.playback.settings.style
        elif owned and run.kind == "stream":
            style = run.worker._stream_style
        return self._describe(run, owned, stopping, list(registrations)), style

    @staticmethod
    def _describe(run: Run, owned: bool, stopping: bool, members: list[ManagedDevice]) -> dict[str, Any]:
        worker = run.worker
        if run.kind == "playback":
            effect = worker.playback.settings.effect
            phase = worker._state
            failed = [o.device.id for o in worker._outputs if o.failed]
        else:
            effect = worker.effect
            phase = "playing"
            if run.kind == "stream":
                failed = list(worker._stream_status.failed_members)
            else:
                failed = [d.id for d in run.devices if d not in members]
        if stopping:
            phase = "stopping"
        actions = run.actions() if owned and not stopping else []
        return {
            "mode": "direct", "owner_target_id": run.target_id, "playback_id": run.key,
            "guard": run.key if actions else None, "actions": actions,
            "execution": "device_native" if run.kind == "scene" else "wavefront",
            "effect": effect, "phase": phase, "failed_members": failed,
            "health": "degraded" if failed else "healthy",
        }
