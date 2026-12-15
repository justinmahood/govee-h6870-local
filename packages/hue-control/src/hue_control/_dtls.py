"""Version-specific hooks for hue-entertainment 0.7.0.

Handle both records in one final handshake datagram and encode native xy
on release. Keep the SDK's frame queue, keepalive and disconnect implementation.
"""

from __future__ import annotations

from struct import Struct
from threading import Thread
import time
from uuid import UUID

from hue_entertainment import ColorMode, HueDtlsStreamer, LightColorCommand
from hue_entertainment.constants import HUE_ENTERTAINMENT_PORT
from hue_entertainment.dtls import _DtlsConnection

from .bridge import LightState


# DTLS record header without the six-byte sequence number.
_HEADER = Struct("!BHH6xH")
_XY_CHANNEL = Struct("!BHHH")
_CCS_LENGTH = _HEADER.size + 1
# A Finished record carries 8 nonce, 12 header, 12 verify and 16 tag bytes.
_FINISHED_LENGTH = _HEADER.size + 48


def _combined_reply(packet: bytes) -> bool:
    return (len(packet) == _CCS_LENGTH + _FINISHED_LENGTH
            and _HEADER.unpack_from(packet) == (20, 0xFEFD, 0, 1)
            and packet[_HEADER.size] == 1
            and _HEADER.unpack_from(packet, _CCS_LENGTH) == (22, 0xFEFD, 1, 48))


class _Connection(_DtlsConnection):
    _pending: bytes | None = None

    def _recv(self) -> bytes:
        if self._pending is not None:
            record, self._pending = self._pending, None
            return record
        packet = super()._recv()
        # Earlier flights have their own parser for multiple records.
        if _combined_reply(packet):
            self._pending = packet[_CCS_LENGTH:]
            return packet[:_CCS_LENGTH]
        return packet


class _NativeXYCommand(LightColorCommand):
    """Per-command marker for precomputed native CIE xy + brightness channels."""


class HueSender(HueDtlsStreamer):
    """Start the SDK worker with a per-session connection and a fresh queue."""

    def _encode_channel(self, cmd: LightColorCommand) -> bytes:
        if isinstance(cmd, _NativeXYCommand):
            # The SDK's XY mode normally converts sRGB. The Bridge already
            # supplied native xy and brightness, including out-of-sRGB colors.
            return _XY_CHANNEL.pack(cmd.channel_id, cmd.red, cmd.green, cmd.blue)
        return super()._encode_channel(cmd)

    def finish_native_xy(self, lights: list[tuple[int, LightState]]) -> None:
        """Leave the original color on the lamps before the sender shuts down."""
        commands = [
            _NativeXYCommand(channel, round(state.xy[0] * 65535), round(state.xy[1] * 65535),
                             round(state.brightness * 65535 / 100) if state.on else 0)
            for channel, state in lights
        ]
        # Terminal handoff: keep XY mode active until disconnect() stops the
        # background sender thread so queued frames and keepalives stay XY.
        self.set_color_mode(ColorMode.XY)
        # The SDK queues asynchronously. Hold a short final frame across
        # multiple radio refreshes before disconnect discards the queue.
        for _ in range(6):
            self.send_colors(commands)
            time.sleep(.04)

    def connect(self, host: str, username: str, clientkey: str, area_id: str) -> None:
        self._area_uuid_bytes = str(UUID(area_id)).encode("ascii")
        connection = _Connection(host, HUE_ENTERTAINMENT_PORT, username, bytes.fromhex(clientkey))
        try:
            connection.handshake()
            worker = Thread(target=self._sender_loop, args=(connection,), name="hue-dtls-sender", daemon=True)
            self._connected = True
            worker.start()
            self._sender_thread = worker
        except BaseException:
            self._connected = False
            connection.close()
            raise
