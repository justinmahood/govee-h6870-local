"""One explicitly acquired Hue Entertainment session, for use from a worker thread."""

from __future__ import annotations

from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, version
import logging

from .bridge import Area, HueBridge, HueError, LightState


def _sender_type():
    from hue_entertainment import HueDtlsStreamer

    # Private SDK hooks are confined to the one implementation we tested.
    try:
        if version("hue-entertainment") == "0.7.0":
            from ._dtls import HueSender

            return HueSender
    except PackageNotFoundError:
        pass
    return HueDtlsStreamer


class HueStream:
    """One RGB pixel per channel. The caller serializes open, write and close."""

    def __init__(self, bridge: HueBridge, area: Area):
        try:
            from hue_entertainment import LightColorCommand

            self._factory = _sender_type()
        except ImportError:
            raise HueError("Hue streaming requires the hue-entertainment dependency") from None
        self._bridge = bridge
        self._area = area
        self._command = LightColorCommand
        self._sender = None
        self._owner: str | None = None
        self._finished = False

    @property
    def connected(self) -> bool:
        return self._owner is not None and self._sender is not None and self._sender.is_connected

    def open(self, *, force: bool = False) -> None:
        if self.connected and not force:
            return
        self.close()
        key = self._bridge.pairing
        self._sender = self._factory()
        self._finished = False
        self._owner = self._bridge.start(self._area)
        try:
            self._sender.connect(key.host, key.username, key.clientkey, self._area.id)
        except Exception:
            self.close()
            raise HueError("Hue Entertainment handshake failed") from None

    def write(self, frame: Sequence[tuple[int, int, int]], brightness: int = 100) -> None:
        self.write_channels([(rgb, brightness) for rgb in frame])

    def write_channels(self, frame: Sequence[tuple[tuple[int, int, int], int]]) -> None:
        """Keep independent fixture brightness at Hue's full 16-bit precision."""
        if not self.connected or self._finished:
            raise HueError("Hue Entertainment stream is not connected")
        if len(frame) != len(self._area.channels):
            raise ValueError("Invalid Hue frame length")
        commands = []
        for channel, (rgb, brightness) in zip(self._area.channels, frame):
            if type(brightness) is not int or not 1 <= brightness <= 100:
                raise ValueError("Invalid Hue brightness")
            if len(rgb) != 3 or any(type(v) is not int or not 0 <= v <= 255 for v in rgb):
                raise ValueError("Expected RGB bytes")
            commands.append(self._command(channel.id, *((v * 257 * brightness + 50) // 100 for v in rgb)))
        assert self._sender is not None
        try:
            self._sender.send_colors(commands)
        except Exception:
            raise HueError("Hue Entertainment frame send failed") from None

    def finish(self, states: Sequence[LightState | None]) -> None:
        """Best effort for departing channels. Direct restoration still follows."""
        if len(states) != len(self._area.channels):
            raise ValueError("Invalid Hue frame length")
        lights = [(ch.id, state) for ch, state in zip(self._area.channels, states) if state is not None]
        if lights and self.connected and hasattr(type(self._sender), "finish_native_xy"):
            self._finished = True
            try:
                self._sender.finish_native_xy(lights)
            except Exception:
                # A dropped stream must not prevent the direct restore.
                logging.getLogger(__name__).warning("Hue final frame failed. Continuing with direct restore.")

    def close(self) -> None:
        if self._owner is not None:
            owner = self._owner
            try:
                assert self._sender is not None
                try:
                    self._sender.disconnect()
                except Exception:
                    raise HueError("Hue Entertainment disconnect failed") from None
            finally:
                try:
                    self._bridge.stop(self._area, owner)
                finally:
                    self._owner = None
                    self._finished = False
