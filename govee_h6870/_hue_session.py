"""Share the Bridge's single Entertainment transport across engine output workers."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
from threading import Lock
import time

from .engine import Frame, RGB
from .hue_control import Fixture, FixtureRoute, HueBridge, HueError, HueStream, LightState


class HueSession:
    """One bridge per registry. Never hold an engine lock on behalf of another output."""

    def __init__(self, bridge: HueBridge):
        self._bridge = bridge
        self._route = FixtureRoute(bridge)
        self._lock = Lock()
        self._batch: Future[None] | None = None
        self._joining: dict[str, Fixture] = {}
        self._wanted: dict[str, Fixture] = {}
        # These belong to the fixture handles, even if the transport drops.
        self._saved: dict[str, LightState] = {}
        self._ending: dict[str, LightState] = {}
        self._stream: HueStream | None = None
        self._order: tuple[str, ...] = ()
        self._latest: dict[str, tuple[RGB, int]] = {}
        self._dirty: set[str] = set()

    def connected(self, light_id: str) -> bool:
        with self._lock:
            return light_id in self._order and self._stream is not None and self._stream.connected

    def _disconnect(self) -> None:
        stream, self._stream = self._stream, None
        self._order = ()
        self._dirty.clear()
        if stream is not None:
            stream.close()

    def _connect(self, fixtures: dict[str, Fixture]) -> None:
        self._disconnect()
        area, order = self._route.select(tuple(fixtures.values()))
        stream = HueStream(self._bridge, area)
        stream.open()
        self._stream, self._order = stream, order

    def join(self, light: Fixture, force: bool) -> None:
        with self._lock:
            if not force and light.id in self._order and self._stream is not None and self._stream.connected:
                return
            self._joining[light.id] = light
            # Space playback starts one worker per output. Collect simultaneous
            # joins once so ten bulbs need only one route and one handshake.
            leader = self._batch is None
            if leader:
                self._batch = Future()
            batch = self._batch
        assert batch is not None
        if leader:
            time.sleep(0.025)
            with self._lock:
                proposed = self._wanted | self._joining
                self._joining.clear()
                try:
                    # Take a fresh snapshot for new lights only. A reconnect
                    # must never replace an incumbent's original color.
                    added = proposed.keys() - self._saved.keys()
                    states = self._bridge.light_states(resolve_modes_for=added) if added else {}
                    if not added.issubset(states):
                        raise HueError("Could not capture the selected Hue lights before playback")
                    self._connect(proposed)
                except Exception as exc:
                    # A second display may exceed the Bridge's capacity. Keep
                    # the previous writers and samples if their route reopens.
                    if self._stream is None and self._wanted and proposed.keys() - self._wanted.keys():
                        try:
                            self._connect(self._wanted)
                        except Exception as recovery:
                            exc.add_note(f"Could not reopen previous Hue route: {recovery}")
                    if self._stream is None:
                        self._wanted.clear()
                        self._latest.clear()
                        try:
                            self._route.close()
                        except Exception as cleanup:
                            exc.add_note(f"Could not release Hue route: {cleanup}")
                    batch.set_exception(exc)
                else:
                    self._saved.update({key: states[key] for key in added})
                    self._wanted = proposed
                    batch.set_result(None)
                finally:
                    self._batch = None
        try:
            batch.result()
        except Exception:
            # An existing writer reconnecting in the same batch may have
            # succeeded on the original route while new members were refused.
            if not self.connected(light.id):
                raise

    def leave(self, light_id: str, *, restore: bool = False, brightness: int | None = None) -> LightState | None:
        if restore:
            with self._lock:
                saved = self._saved.get(light_id)
                if saved is not None:
                    self._ending[light_id] = (
                        saved if brightness is None or not saved.on else replace(saved, brightness=brightness)
                    )
                collect = light_id in self._order and len(self._order) > 1
            if collect:
                # Collect simultaneous releases without taking another device's
                # lock. Continuing writers never receive a restore sample.
                time.sleep(.025)
        with self._lock:
            saved = self._saved.pop(light_id, None)
            if self._wanted.pop(light_id, None) is None:
                return self._ending.pop(light_id, saved)
            self._latest.pop(light_id, None)
            try:
                # Stop before handing control back to direct light commands.
                # Any remaining writers reopen on their next frame. This avoids
                # starting N-1 new sessions during shutdown or coordinated stop.
                if light_id in self._order:
                    if self._stream is not None and self._ending:
                        self._stream.finish([self._ending.get(key) for key in self._order])
                    self._disconnect()
            finally:
                saved = self._ending.pop(light_id, saved)
                if not self._wanted:
                    self._route.close()
            return saved

    def write(self, light_id: str, rgb: RGB, brightness: int) -> None:
        # A different writer can release its light between our ensure_stream
        # and write_frame. Rejoin the remaining set without reviving a light
        # that was stopped or whose acquisition failed.
        with self._lock:
            reconnect = self._wanted.get(light_id) if self._stream is None else None
        if reconnect is not None:
            self.join(reconnect, force=False)
        with self._lock:
            if light_id not in self._order or self._stream is None:
                raise HueError("Hue session changed before frame delivery")
            # Send one complete frame per pass. If a faster fixture overtakes a
            # slower one, reuse its last sample. Never invent a first sample.
            repeated = light_id in self._dirty
            self._latest[light_id] = (rgb, brightness)
            self._dirty.add(light_id)
            if len(self._latest) == len(self._order) and (repeated or len(self._dirty) == len(self._order)):
                self._stream.write_channels([self._latest[key] for key in self._order])
                self._dirty.clear()


class FixtureStream:
    """Per-device view of the bridge session. The engine serializes this handle."""

    def __init__(self, session: HueSession, resolve: Callable[[], Fixture],
                 invalidate: Callable[[], None] | None = None):
        self._session = session
        self._resolve = resolve
        self._invalidate = invalidate
        self._light: Fixture | None = None

    @property
    def connected(self) -> bool:
        return self._light is not None and self._session.connected(self._light.id)

    @property
    def joined(self) -> bool:
        """Retain per-light streaming state during shared transport reconnects."""
        return self._light is not None

    def open(self, *, force: bool = False) -> None:
        light = self._resolve()
        try:
            self._session.join(light, force)
        except HueError:
            if self._invalidate is not None:
                self._invalidate()
            raise
        self._light = light

    def write(self, frame: Frame, brightness: int) -> None:
        if len(frame) != 1:
            raise ValueError("A Hue fixture expects one RGB value")
        if self._light is None:
            raise HueError("Hue session is not open")
        self._session.write(self._light.id, frame[0], brightness)

    def close(self, *, restore: bool = False, brightness: int | None = None) -> LightState | None:
        if self._light is not None:
            light, self._light = self._light, None
            return self._session.leave(light.id, restore=restore, brightness=brightness)
        return None
