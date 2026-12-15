"""Resolve lights to Bridge channels only while an Entertainment session needs them."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

from .bridge import Area, Fixture, HueBridge, HueError, _id


_RESOURCE = "entertainment_configuration"


def _order(area: Area, lights: dict[str, str]) -> tuple[str, ...]:
    """Map the Bridge's actual channel order to light IDs, without guessing."""
    if set(area.light_ids) != set(lights.values()) or len(area.channels) != len(lights):
        return ()
    result = []
    for channel in area.channels:
        if len(channel.members) != 1:
            return ()
        service, segment = channel.members[0]
        if service not in lights or segment != 0:
            return ()
        result.append(lights[service])
    return tuple(result) if len(set(result)) == len(lights) else ()


class FixtureRoute:
    """One serialized route per bridge. Stop the stream before changing or closing it.

    Borrow an exact match without modifying it. Only a configuration created
    by this instance can be updated or removed. No ownership by name prefix.
    """

    def __init__(self, bridge: HueBridge):
        self._bridge = bridge
        self._owned: Area | None = None
        self._pending: tuple[str, str, dict[str, str]] | None = None

    def _verify(self, areas: tuple[Area, ...]) -> None:
        # A write can succeed just before a read times out. Reconcile its
        # confirmed UUID, unique name and target set before attempting cleanup.
        if self._pending is not None:
            area_id, name, lights = self._pending
            current = next((a for a in areas if a.id == area_id), None)
            if current is not None:
                if current.active:
                    raise HueError("Managed Hue area is still in use")
                if (current.name == name and _order(current, lights)
                        and all(ch.position == (0.0, 0.0, 0.0) for ch in current.channels)):
                    self._owned = current
            self._pending = None
        if self._owned is None:
            return
        current = next((a for a in areas if a.id == self._owned.id), None)
        if current is None:
            self._owned = None
        elif current.active:
            raise HueError("Managed Hue area is still in use")
        elif current != self._owned:
            self._owned = None
            raise HueError("Managed Hue area was edited externally. Leaving it intact")

    def close(self) -> None:
        """Remove only our unchanged, inactive temporary configuration."""
        if self._owned is not None or self._pending is not None:
            self._verify(self._bridge.areas())
            if self._owned is not None:
                self._bridge._resource(f"{_RESOURCE}/{self._owned.id}", method="DELETE")
                self._owned = None

    def select(self, fixtures: Sequence[Fixture]) -> tuple[Area, tuple[str, ...]]:
        """Return an idle area and the light ID for each slot of HueStream.write."""
        lights = {f.renderer: f.id for f in fixtures if f.renderer and f.dimmable and f.color}
        if not lights or len(lights) != len(fixtures) or len(set(lights.values())) != len(fixtures):
            raise ValueError("Expected distinct streamable Hue lights")
        available = {f.id: f.renderer for f in self._bridge.fixtures() if f.streamable}
        if any(available.get(light) != service for service, light in lights.items()):
            raise HueError("Hue renderer changed. Rediscover the lights before streaming")
        areas = self._bridge.areas()
        if any(a.active for a in areas):
            raise HueError("Hue Entertainment is in use")
        self._verify(areas)
        for area in areas:
            order = _order(area, lights)
            if order:
                if area != self._owned:
                    self.close()
                return area, order

        # Keep all geometry in the engine. These positions only satisfy CLIP.
        locations = {"service_locations": [
            {"service": {"rid": service, "rtype": "entertainment"},
             "positions": [{"x": 0.0, "y": 0.0, "z": 0.0}]}
            for service in sorted(lights)
        ]}
        if self._owned is None:
            name = "Wavefront " + uuid4().hex[:16]
            response = self._bridge._resource(_RESOURCE, {
                "configuration_type": "music", "metadata": {"name": name}, "locations": locations,
            }, method="POST")
            try:
                ref, = (row for row in response if row.get("rtype") == _RESOURCE)
                area_id = _id(ref["rid"])
                if any(a.id == area_id for a in areas):
                    raise ValueError
            except (AttributeError, KeyError, TypeError, ValueError):
                raise HueError("Invalid new Hue area identity") from None
            self._pending = (area_id, name, lights)
        else:
            name, area_id = self._owned.name, self._owned.id
            self._pending = (area_id, name, lights)
            self._bridge._resource(f"{_RESOURCE}/{area_id}", {"locations": locations})

        area = self._bridge.area(area_id)
        if area.name != name or area.active:
            raise HueError("Managed Hue area changed before playback")
        self._pending = None
        self._owned = area
        order = _order(area, lights)
        if not order:
            self.close()
            raise HueError("Hue area does not address exactly the requested lights")
        return area, order
