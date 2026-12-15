"""Synchronous local Hue Bridge control. No discovery, cloud or engine dependencies."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import asdict, dataclass, field, replace
import hashlib
import hmac
import http.client
from ipaddress import IPv4Address
import json
import math
import os
from pathlib import Path
import re
import ssl
from threading import Lock
import time
from typing import Any
from uuid import UUID


class HueError(OSError):
    """Bridge operation failed. Messages are safe to include in driver status."""


class _RateLimited(HueError):
    """The Bridge explicitly declined the request before applying it."""


@dataclass(frozen=True)
class Pairing:
    host: str
    fingerprint: str
    username: str = field(repr=False)
    clientkey: str = field(repr=False)

    def __post_init__(self) -> None:
        if (not isinstance(self.host, str) or str(IPv4Address(self.host)) != self.host
                or not isinstance(self.username, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", self.username)
                or not isinstance(self.clientkey, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", self.clientkey)
                or not isinstance(self.fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", self.fingerprint)):
            raise ValueError("Invalid Hue pairing")

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
            json.dump(asdict(self), out)

    @classmethod
    def load(cls, path: Path) -> Pairing:
        try:
            return cls(**json.loads(path.read_bytes()))
        except (TypeError, ValueError):
            raise ValueError("Invalid Hue pairing file") from None


def _request(host: str, method: str, path: str, body: dict | None = None,
             pairing: Pairing | None = None) -> tuple[Any, str, str | None]:
    # Trust the first, button-authorized connection. All subsequent requests
    # must verify that same certificate before sending even the headers.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(host, context=context, timeout=4)
    conn.auto_open = False
    try:
        conn.connect()
        cert = conn.sock.getpeercert(binary_form=True) if conn.sock is not None else None
        if not cert:
            raise HueError("Hue Bridge did not present a TLS certificate")
        fingerprint = hashlib.sha256(cert).hexdigest()
        headers = {"Content-Type": "application/json"}
        if pairing is not None:
            if not hmac.compare_digest(fingerprint, pairing.fingerprint):
                raise HueError("Hue Bridge certificate changed. Verify the bridge before pairing again.")
            headers["hue-application-key"] = pairing.username
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        if response.status == 429:
            raise _RateLimited("Hue Bridge returned HTTP 429")
        if not 200 <= response.status < 300:
            raise HueError(f"Hue Bridge returned HTTP {response.status}")
        payload = response.read(2_000_000)
        data = json.loads(payload) if payload and path != "/auth/v1" else None
        return data, fingerprint, response.getheader("hue-application-id")
    except HueError:
        raise
    except (OSError, http.client.HTTPException, ValueError):
        raise HueError("Hue Bridge connection or response failed") from None
    finally:
        conn.close()


def pair(host: str) -> Pairing:
    """Create an application key and a streaming key after the link button is pressed."""
    address = str(IPv4Address(host))
    data, fingerprint, _ = _request(address, "POST", "/api", {
        "devicetype": "govee_h6870#engine", "generateclientkey": True,
    })
    try:
        result = data[0]
        if result.get("error", {}).get("type") == 101:
            raise HueError("Press the Hue Bridge link button, then retry pairing")
        return Pairing(address, fingerprint, result["success"]["username"], result["success"]["clientkey"])
    except (IndexError, KeyError, AttributeError, TypeError, ValueError):
        raise HueError("Hue Bridge did not return valid pairing credentials") from None


@dataclass(frozen=True)
class Fixture:
    """One addressable light. A renderer is optional and independent of any area."""
    id: str
    name: str
    dimmable: bool
    color: bool
    renderer: str | None = None

    @property
    def streamable(self) -> bool:
        return bool(self.renderer) and self.dimmable and self.color


@dataclass(frozen=True)
class LightState:
    """A static color light, preserving the Bridge's native precision."""
    on: bool
    brightness: float
    xy: tuple[float, float]
    mirek: int | None = None

    @classmethod
    def from_resource(cls, light: dict) -> LightState:
        on = light["on"]["on"]
        brightness = light["dimming"]["brightness"]
        xy = light["color"]["xy"]
        x, y = xy["x"], xy["y"]
        if (light["mode"] != "normal" or type(on) is not bool
                or any(type(v) not in (int, float) for v in (brightness, x, y))
                or not 0 < brightness <= 100 or not (0 <= x <= 1 and 0 < y <= 1 and x + y <= 1.0001)):
            raise ValueError("Unavailable or invalid Hue light state")
        temperature = light.get("color_temperature", {})
        valid = temperature.get("mirek_valid", False)
        mirek = temperature.get("mirek") if valid else None
        if type(valid) is not bool or (valid and (type(mirek) is not int or not 1 <= mirek <= 1000)):
            raise ValueError("Invalid Hue white temperature")
        return cls(on, brightness, (x, y), mirek)


@dataclass(frozen=True)
class Channel:
    id: int
    position: tuple[float, float, float]
    members: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class Area:
    id: str
    name: str
    channels: tuple[Channel, ...]
    light_ids: tuple[str, ...]
    active: bool
    owner: str | None


def _id(value: str) -> str:
    return str(UUID(value))


def _members(channel: dict) -> tuple[tuple[str, int], ...]:
    """A segment follows its service through channel renumbering and position edits."""
    members = []
    for member in channel.get("members") or ():
        service = member["service"]
        index = member.get("index")
        if service["rtype"] != "entertainment" or type(index) is not int or index < 0:
            return ()
        members.append((_id(service["rid"]), index))
    return tuple(sorted(members))


def _parse_area(raw: dict, service_lights: dict[str, str]) -> Area:
    channels = []
    ids = set()
    for ch in raw["channels"]:
        number = ch["channel_id"]
        point = tuple(ch["position"][axis] for axis in "xyz")
        if (type(number) is not int or not 0 <= number <= 255 or number in ids
                or any(type(v) not in (float, int) or not math.isfinite(v) or abs(v) > 1 for v in point)):
            raise ValueError
        channels.append(Channel(number, point, _members(ch)))
        ids.add(number)
    if raw.get("light_services"):
        lights = [_id(ref["rid"]) for ref in raw["light_services"] if ref["rtype"] == "light"]
    else:
        lights = [service_lights[m["service"]["rid"]] for ch in raw["channels"] for m in ch["members"]]
    name = raw["metadata"]["name"]
    if not isinstance(name, str) or raw["status"] not in ("active", "inactive"):
        raise ValueError
    active = raw["status"] == "active"
    owner = (raw.get("active_streamer") or {}).get("rid") if active else None
    return Area(_id(raw["id"]), name, tuple(sorted(channels, key=lambda c: c.id)),
                tuple(sorted(set(lights))), active, owner)


class HueBridge:
    def __init__(self, pairing: Pairing):
        self.pairing = pairing
        self._light_lock = Lock()
        self._next_light = 0.0

    def _resource(self, path: str, body: dict | None = None, *, method: str | None = None) -> list[dict]:
        data, _, _ = _request(self.pairing.host, method or ("GET" if body is None else "PUT"),
                              "/clip/v2/resource/" + path, body, self.pairing)
        if (not isinstance(data, dict) or data.get("errors") != [] or not isinstance(data.get("data"), list)
                or not all(isinstance(item, dict) for item in data["data"])):
            raise HueError("Hue Bridge rejected the request or returned invalid resource data")
        return data["data"]

    def light_states(self, *, resolve_modes_for: Collection[str] = ()) -> dict[str, LightState]:
        """Read idle color lights. Optionally disambiguate near-white xy for restoration."""
        states: dict[str, LightState] = {}
        ambiguous: dict[str, str] = {}
        seen: set[str] = set()
        for light in self._resource("light"):
            try:
                key = _id(light["id"])
                if key in seen:
                    states.pop(key, None)
                    ambiguous.pop(key, None)
                    continue
                seen.add(key)
                states[key] = LightState.from_resource(light)
                if key in resolve_modes_for and states[key].mirek is not None:
                    legacy = light.get("id_v1")
                    if isinstance(legacy, str) and re.fullmatch(r"/lights/[0-9]+", legacy):
                        ambiguous[key] = legacy.removeprefix("/lights/")
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        if ambiguous:
            # CLIP v2 can report valid mirek for an xy color close to white.
            # Use one optional v1 read for the mode only. All values and
            # write targets still come from the v2 light resource.
            try:
                modes, _, _ = _request(self.pairing.host, "GET", f"/api/{self.pairing.username}/lights",
                                       pairing=self.pairing)
            except HueError:
                return states
            if isinstance(modes, dict):
                for key, number in ambiguous.items():
                    row = modes.get(number)
                    info = row.get("state") if isinstance(row, dict) else None
                    if isinstance(info, dict) and info.get("colormode") in ("xy", "hs"):
                        states[key] = replace(states[key], mirek=None)
        return states

    def fixtures(self) -> tuple[Fixture, ...]:
        """Discover lights even on a bridge with no Entertainment configurations.

        Only advertise a single-pixel route when both the light reference and
        device ownership agree. A stale reference could drive a different lamp.
        """
        try:
            lights = self._resource("light")
            renderers: dict[str, list[dict]] = {}
            for service in self._resource("entertainment"):
                ref = service.get("renderer_reference") or {}
                if service.get("renderer") is True and ref.get("rtype") == "light":
                    renderers.setdefault(_id(ref["rid"]), []).append(service)
            result = []
            for light in lights:
                rid = _id(light["id"])
                name = light["metadata"]["name"].strip()[:80] or "Hue light"
                matches = renderers.get(rid, [])
                renderer = None
                if len(matches) == 1:
                    service = matches[0]
                    owner = light.get("owner") or {}
                    if (owner.get("rtype") == "device" and owner.get("rid") and service.get("owner") == owner
                            and (service.get("segments") or {}).get("max_segments") == 1):
                        renderer = _id(service["id"])
                result.append(Fixture(rid, name, "dimming" in light, "color" in light, renderer))
            if len({f.id for f in result}) != len(result):
                raise ValueError
            return tuple(result)
        except (AttributeError, TypeError, KeyError, ValueError):
            raise HueError("Invalid Hue light or renderer inventory") from None

    def _service_lights(self) -> dict[str, str]:
        # Older area responses omit light_services. Only bind an unambiguous
        # entertainment service to the single light on its owning device.
        result = {}
        for device in self._resource("device"):
            services = device["services"]
            lights = [ref["rid"] for ref in services if ref["rtype"] == "light"]
            if len(lights) == 1:
                for ref in services:
                    if ref["rtype"] == "entertainment":
                        result[ref["rid"]] = _id(lights[0])
        return result

    def areas(self) -> tuple[Area, ...]:
        resources = self._resource("entertainment_configuration")
        try:
            fallback = self._service_lights() if any(not r.get("light_services") for r in resources) else {}
            return tuple(_parse_area(r, fallback) for r in resources)
        except (AttributeError, TypeError, KeyError, ValueError, OverflowError):
            raise HueError("Invalid Hue Entertainment area or light mapping") from None

    def area(self, area_id: str, *, require_idle_bridge: bool = False) -> Area:
        resources = self._resource("entertainment_configuration")
        if require_idle_bridge and any(r.get("status") == "active" for r in resources):
            raise HueError("Hue Entertainment is in use")
        raw = next((r for r in resources if r.get("id") == area_id), None)
        if raw is None:
            raise HueError("Hue Entertainment area not found")
        try:
            fallback = self._service_lights() if not raw.get("light_services") else {}
            parsed = _parse_area(raw, fallback)
        except (AttributeError, TypeError, KeyError, ValueError, OverflowError):
            raise HueError("Invalid Hue Entertainment area or light mapping") from None
        if not parsed.channels or not parsed.light_ids:
            raise HueError("Hue Entertainment area has no usable lights")
        return parsed

    def channel_labels(self, area: Area) -> tuple[str, ...]:
        """Look up fixture names once at registration. Channel numbers distinguish segments."""
        names = {}
        for device in self._resource("device"):
            name = (device.get("metadata") or {}).get("name")
            if isinstance(name, str) and name.strip():
                for service in device.get("services") or ():
                    if isinstance(service, dict) and service.get("rtype") == "entertainment":
                        try:
                            rid = _id(service["rid"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        names[rid] = name.strip()[:80]
        labels = []
        for ch in area.channels:
            fixtures = dict.fromkeys(names[rid] for rid, _ in ch.members if rid in names)
            label = " + ".join(fixtures)[:220]
            labels.append(f"{label} · Channel {ch.id}" if label else f"Channel {ch.id}")
        return tuple(labels)

    def _check_idle(self, area: Area, *, streaming: bool = False) -> None:
        current = self.area(area.id, require_idle_bridge=streaming)
        if current.active:
            raise HueError("Hue Entertainment area is in use")
        if current.channels != area.channels or current.light_ids != area.light_ids:
            raise HueError("Hue area layout changed. Reload the device before continuing.")

    @staticmethod
    def _settings(on: bool | None, brightness: float | None, xy: tuple[float, float] | None,
                  mirek: int | None = None) -> dict:
        body = {}
        if on is not None:
            body["on"] = {"on": on}
        if brightness is not None:
            if not 0 < brightness <= 100:
                raise ValueError("Invalid Hue brightness")
            body["dimming"] = {"brightness": brightness}
        if xy is not None:
            x, y = xy
            if not (0 <= x <= 1 and 0 <= y <= 1):
                raise ValueError("Invalid Hue xy color")
            body["color"] = {"xy": {"x": x, "y": y}}
        if mirek is not None:
            if xy is not None or type(mirek) is not int or not 1 <= mirek <= 1000:
                raise ValueError("Expected a Hue white temperature without an xy color")
            body["color_temperature"] = {"mirek": mirek}
        if not body:
            raise ValueError("Missing light settings")
        return body

    @staticmethod
    def _restore_step(current: dict, target: dict) -> dict | None:
        """Avoid a no-op when the Bridge still advertises the pre-stream color.

        The lamp may be displaying the last Entertainment frame. Move a
        small step toward an interior color before the exact command. Do
        not wake an off light or touch an unrelated direct command.
        """
        if target.get("on") != {"on": True} or current.get("on") != {"on": True}:
            return None
        if "color" in target:
            color = current.get("color")
            xy = target["color"]["xy"]
            if not isinstance(color, dict) or color.get("xy") != xy:
                return None
            x, y = xy["x"], xy["y"]
            # Move at most .001 per axis toward the farther of two whites
            # (D65 and illuminant A) so saturated primaries move inward.
            whites = ((.3127, .3290), (.4476, .4074))
            cx, cy = max(whites, key=lambda p: math.hypot(x - p[0], y - p[1]))
            step = .001 / max(abs(cx - x), abs(cy - y))
            settings = {"color": {"xy": {"x": x + step * (cx - x), "y": y + step * (cy - y)}}}
        elif "color_temperature" in target:
            temp = current.get("color_temperature")
            mirek = target["color_temperature"]["mirek"]
            if not isinstance(temp, dict) or temp.get("mirek") != mirek or not temp.get("mirek_valid"):
                return None
            bounds = temp.get("mirek_schema")
            if not isinstance(bounds, dict):
                return None
            low, high = bounds.get("mirek_minimum"), bounds.get("mirek_maximum")
            if type(low) is not int or type(high) is not int or not low <= mirek <= high or low == high:
                return None
            settings = {"color_temperature": {"mirek": mirek + (1 if mirek < high else -1)}}
        else:
            return None
        settings["dynamics"] = {"duration": 0}
        return settings

    def set_light(self, fixture: Fixture, *, on: bool | None = None, brightness: float | None = None,
                  xy: tuple[float, float] | None = None, mirek: int | None = None,
                  after_stream: bool = False) -> None:
        """Address one light directly. Leave lights controlled by Hue Sync alone."""
        body = self._settings(on, brightness, xy, mirek)
        if (brightness is not None and not fixture.dimmable) or (xy is not None and not fixture.color):
            raise ValueError("Unsupported Hue light setting")
        path = f"light/{_id(fixture.id)}"
        # Many fixtures can release at once. Pace only direct light commands,
        # never Entertainment frames. Recheck ownership after each explicit 429.
        with self._light_lock:
            retries = iter((0.25, 0.75, None))
            while True:
                delay = self._next_light - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self._next_light = time.monotonic() + 0.1
                try:
                    current = self._resource(path)
                    if len(current) != 1 or current[0].get("id") != fixture.id or current[0].get("mode") != "normal":
                        raise HueError("Hue light is unavailable or streaming")
                    if mirek is not None and not isinstance(current[0].get("color_temperature"), dict):
                        raise HueError("Hue light does not support white temperature")
                    if after_stream:
                        step = self._restore_step(current[0], body)
                        if step:
                            self._resource(path, step)
                            after_stream = False
                            continue
                    self._resource(path, body)
                    return
                except _RateLimited:
                    backoff = next(retries)
                    if backoff is None:
                        raise
                    self._next_light = time.monotonic() + backoff

    def set_lights(self, area: Area, *, on: bool | None = None, brightness: float | None = None,
                   xy: tuple[float, float] | None = None) -> None:
        """Apply a static command once per light, including multi-segment strips."""
        body = self._settings(on, brightness, xy)
        self._check_idle(area)
        for light_id in area.light_ids:
            self._resource(f"light/{_id(light_id)}", body)

    def start(self, area: Area) -> str:
        """Claim an idle area and return this key's application ID for release."""
        _, _, owner = _request(self.pairing.host, "GET", "/auth/v1", pairing=self.pairing)
        if not owner:
            raise HueError("Could not determine Hue streaming identity")
        self._check_idle(area, streaming=True)
        self._resource(f"entertainment_configuration/{_id(area.id)}", {"action": "start"})
        return owner

    def stop(self, area: Area, owner: str) -> None:
        area_id = _id(area.id)
        resources = self._resource(f"entertainment_configuration/{area_id}")
        if len(resources) != 1:
            raise HueError("Hue Bridge returned invalid Entertainment area status")
        raw = resources[0]
        status = raw.get("status")
        streamer = raw.get("active_streamer")
        if status not in ("active", "inactive") or (streamer is not None and not isinstance(streamer, dict)):
            raise HueError("Hue Bridge returned invalid Entertainment area status")
        if owner and status == "active" and isinstance(streamer, dict) and streamer.get("rid") == owner:
            self._resource(f"entertainment_configuration/{area_id}", {"action": "stop"})
