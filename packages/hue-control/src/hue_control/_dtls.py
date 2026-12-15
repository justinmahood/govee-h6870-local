"""Compatibility for hue-entertainment 0.7.0's two reads of the final DTLS flight.

Only imported with the optional SDK installed. Remove when the SDK consumes
both records from a single datagram. Keep its handshake, crypto, frame queue,
keepalive and disconnect implementation.
"""

from __future__ import annotations

from struct import Struct
from threading import Thread
from uuid import UUID

from hue_entertainment import HueDtlsStreamer
from hue_entertainment.constants import HUE_ENTERTAINMENT_PORT
from hue_entertainment.dtls import _DtlsConnection


# DTLS record header without the six-byte sequence number.
_HEADER = Struct("!BHH6xH")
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


class HueSender(HueDtlsStreamer):
    """Start the SDK worker with a per-session connection and a fresh queue."""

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
