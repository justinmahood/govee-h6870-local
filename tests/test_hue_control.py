"""Run against the independent client and again against the application bundle."""

import hashlib
import http.client
from importlib.util import find_spec
import json
import os
import struct
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch
from uuid import UUID

if find_spec("govee_h6870") is None:
    import hue_area_control as hue
else:
    from govee_h6870 import hue_control as hue


HOST = "192.0.2.1"
CERT = b"test certificate"
KEY = hue.Pairing(HOST, hashlib.sha256(CERT).hexdigest(), "app-secret", "ab" * 16)
ROOM, BULB, STRIP, OTHER = [str(UUID(int=i)) for i in range(1, 5)]


def room():
    return {
        "id": ROOM, "metadata": {"name": "Office"}, "status": "inactive",
        "channels": [
            {"channel_id": n, "position": {"x": n / 10, "y": 0, "z": -1},
             "members": [{"service": {"rid": "lamp" if n == 7 else "bar", "rtype": "entertainment"}}]}
            for n in (7, 0, 2)
        ],
        "light_services": [{"rid": rid, "rtype": "light"} for rid in (BULB, STRIP, STRIP)],
    }


class TestPairing(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(patch.object(http.client, "HTTPSConnection")).return_value
        self.conn.sock.getpeercert.return_value = CERT
        self.response = self.conn.getresponse.return_value
        self.response.status = 200

    def test_button_and_private_file(self):
        self.response.read.return_value = b'[{"error": {"type": 101}}]'
        with self.assertRaisesRegex(hue.HueError, "link button"):
            hue.pair(HOST)
        self.response.read.return_value = json.dumps([{"success": {
            "username": KEY.username, "clientkey": KEY.clientkey,
        }}]).encode()
        key = hue.pair(HOST)
        self.assertEqual(key, KEY)
        method, path, body, headers = self.conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/api"))
        self.assertTrue(json.loads(body)["generateclientkey"])
        self.assertNotIn("hue-application-key", headers)
        for value in (key.username, key.clientkey):
            self.assertNotIn(value, repr(key))
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "new/hue-pairing.json"
        key.save(path)
        self.assertEqual(hue.Pairing.load(path), key)
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        with self.assertRaises(FileExistsError):
            key.save(path)
        path.write_text('{"username": "key"}')
        with self.assertRaisesRegex(ValueError, "pairing file"):
            hue.Pairing.load(path)

    def test_pin_checked_before_request(self):
        self.conn.sock.getpeercert.return_value = b"other bridge"
        with self.assertRaisesRegex(hue.HueError, "certificate"):
            hue.HueBridge(KEY).areas()
        self.conn.request.assert_not_called()
        self.conn.close.assert_called_once()

    def test_no_redirect_or_bridge_errors_leaked(self):
        for status, payload in [(302, {}), (429, {}), (200, {"errors": [{"description": KEY.username}], "data": []})]:
            self.response.status = status
            self.response.read.return_value = json.dumps(payload).encode()
            with self.assertRaises(hue.HueError) as raised:
                hue.HueBridge(KEY).areas()
            self.assertNotIn(KEY.username, str(raised.exception))
        self.assertEqual(self.conn.request.call_count, 3)
        self.assertEqual(self.conn.request.call_args.args[-1]["hue-application-key"], KEY.username)

    def test_invalid_host_or_key(self):
        with self.assertRaises(ValueError):
            hue.pair("https://host:443/")
        with self.assertRaises(ValueError):
            hue.Pairing(HOST, KEY.fingerprint, "key\r\n", KEY.clientkey)
        self.conn.connect.assert_not_called()


class TestHueArea(unittest.TestCase):
    def setUp(self):
        self.bridge = hue.HueBridge(KEY)
        self.resources = [room()]
        self.devices = []
        self.puts = []
        self.request = self.enterContext(patch.object(hue.bridge, "_request", side_effect=self.respond))

    def respond(self, host, method, path, body=None, pairing=None):
        self.assertEqual((host, pairing), (HOST, KEY))
        if path == "/auth/v1":
            return None, KEY.fingerprint, "ours"
        if method == "PUT":
            self.puts.append((path, body))
            if "action" in body:
                self.resources[0].update(status="active", active_streamer={"rid": "ours"})
            data = [{"rid": path.split("/")[-1]}]
        else:
            data = self.devices if path.endswith("/device") else self.resources
        return {"errors": [], "data": data}, KEY.fingerprint, None

    def test_channel_order_and_static_writes(self):
        area = self.bridge.area(ROOM)
        self.assertEqual([ch.id for ch in area.channels], [0, 2, 7])
        self.assertEqual(area.channels[1].position, (0.2, 0, -1))
        self.bridge.set_lights(area, on=True, brightness=50, xy=(0.1, 0.2))
        self.assertEqual(self.puts, [(f"/clip/v2/resource/light/{i}", {
            "on": {"on": True}, "dimming": {"brightness": 50}, "color": {"xy": {"x": 0.1, "y": 0.2}},
        }) for i in (BULB, STRIP)])

    def test_channel_members_disambiguate_coincident_strip_segments(self):
        raw = self.resources[0]
        for ch in raw["channels"]:
            ch["position"] = dict(x=0, y=0, z=0)
            ch["members"] = [{"service": {"rid": STRIP, "rtype": "entertainment"}, "index": ch["channel_id"]}]
        self.devices = [{"metadata": {"name": "Shelf"}, "services": [{"rid": STRIP, "rtype": "entertainment"}]}]
        area = self.bridge.area(ROOM)
        self.assertEqual(area.channels[0].members, ((STRIP, 0),))
        self.assertEqual(self.bridge.channel_labels(area), ("Shelf · Channel 0", "Shelf · Channel 2", "Shelf · Channel 7"))
        a, b = raw["channels"][:2]
        a["members"], b["members"] = b["members"], a["members"]
        with self.assertRaisesRegex(hue.HueError, "layout changed"):
            self.bridge.set_lights(area, on=True)
        self.assertFalse(self.puts)

    def test_service_fallback(self):
        del self.resources[0]["light_services"]
        self.devices = [{"services": [{"rtype": "entertainment", "rid": service},
                                      {"rtype": "light", "rid": light}]}
                        for service, light in (("lamp", BULB), ("bar", STRIP))]
        self.assertEqual(self.bridge.area(ROOM).light_ids, (BULB, STRIP))
        self.devices.pop()
        with self.assertRaises(hue.HueError):
            self.bridge.area(ROOM)

    def test_reject_bad_layouts(self):
        for change in ({"channel_id": 2}, {"channel_id": -1}, {"channel_id": True},
                       {"position": {"x": float("nan"), "y": 0, "z": 0}}):
            self.resources = [room()]
            self.resources[0]["channels"][0].update(change)
            with self.assertRaises(hue.HueError):
                self.bridge.area(ROOM)
        self.resources = [room()]
        self.resources[0]["light_services"][0]["rid"] = "../device"
        with self.assertRaises(hue.HueError):
            self.bridge.area(ROOM)
        self.assertFalse(self.puts)

    def test_refuse_layout_changes_and_busy_bridge(self):
        area = self.bridge.area(ROOM)
        self.resources[0]["channels"].pop()
        with self.assertRaisesRegex(hue.HueError, "layout changed"):
            self.bridge.set_lights(area, on=False)
        self.resources = [room(), dict(room(), id=OTHER, status="active")]
        with self.assertRaisesRegex(hue.HueError, "in use"):
            self.bridge.start(area)
        self.resources[0]["status"] = "active"
        with self.assertRaisesRegex(hue.HueError, "in use"):
            self.bridge.set_lights(area, on=False)
        self.assertFalse(self.puts)

    def stream(self):
        sdk = Mock()
        sdk.LightColorCommand = lambda *args: args
        self.sender = sdk.HueDtlsStreamer.return_value
        self.sender.is_connected = True
        with patch.dict(sys.modules, {"hue_entertainment": sdk}), \
                patch.object(hue.stream, "_sender_type", return_value=sdk.HueDtlsStreamer):
            return hue.HueStream(self.bridge, self.bridge.area(ROOM))

    def test_stream_reuses_session_and_never_puts_frames(self):
        stream = self.stream()
        stream.open()
        self.sender.connect.assert_called_once_with(HOST, KEY.username, KEY.clientkey, ROOM)
        count = self.request.call_count
        for _ in range(50):
            stream.open()
            stream.write([(255, 0, 0), (0, 100, 0), (0, 0, 0)], 50)
        self.assertEqual(self.request.call_count, count)
        self.sender.send_colors.assert_called_with([(0, 32768, 0, 0), (2, 0, 12850, 0), (7, 0, 0, 0)])
        for frame in ([(0, 0, 0)], [(0, 0, 256)] * 3):
            with self.assertRaises(ValueError):
                stream.write(frame)
        stream.close()
        stream.close()
        self.sender.disconnect.assert_called_once()
        self.assertEqual([body for _, body in self.puts], [{"action": "start"}, {"action": "stop"}])

    @unittest.skipUnless(find_spec("hue_entertainment"), "optional streaming extra")
    def test_real_encoder_with_in_memory_transport(self):
        delivered = threading.Event()
        from importlib import import_module

        if hue.stream.version("hue-entertainment") == "0.7.0":
            connection = patch.object(import_module(hue.__name__ + "._dtls"), "_Connection")
        else:
            connection = patch("hue_entertainment.dtls._DtlsConnection")
        with connection as transport:
            transport.return_value.send.side_effect = lambda _: delivered.set()
            stream = hue.HueStream(self.bridge, self.bridge.area(ROOM))
            try:
                stream.open()
                stream.write([(255, 0, 0), (0, 1, 0), (0, 0, 255)])
                self.assertTrue(delivered.wait(2))
                packet = transport.return_value.send.call_args.args[0]
                self.assertEqual(packet[:11], b"HueStream\x02\x00")
                self.assertEqual(packet[16:52], ROOM.encode())
                self.assertEqual(packet[52:], bytes.fromhex("00 ffff00000000 02 000001010000 07 00000000ffff"))
            finally:
                stream.close()

    def test_other_sdk_versions_use_public_sender(self):
        sdk = Mock()
        with patch.dict(sys.modules, {"hue_entertainment": sdk}), \
                patch.object(hue.stream, "version", return_value="0.7.1"):
            self.assertIs(hue.stream._sender_type(), sdk.HueDtlsStreamer)

    @unittest.skipUnless(find_spec("hue_entertainment"), "optional streaming extra")
    def test_sdk_handshake_consumes_combined_and_separate_replies(self):
        from importlib import import_module
        from hue_entertainment import dtls

        if hue.stream.version("hue-entertainment") != "0.7.0":
            self.skipTest("Compatibility only needed with SDK 0.7.0")
        adapter = import_module(hue.__name__ + "._dtls")

        def record(kind, epoch, payload):
            return struct.pack("!BHH6xH", kind, 0xFEFD, epoch, len(payload)) + payload

        ccs = record(20, 0, bytes([1]))
        finished = record(22, 1, bytes(48))
        # The SDK already handles the two records in ServerHello + HelloDone.
        hello = record(22, 0, bytes([2, 0, 0, 34]) + bytes(42)) + record(22, 0, bytes([14]) + bytes(11))
        for final, reads in (([ccs + finished], 2), ([ccs, finished], 3),
                             ([ccs, TimeoutError()], 3), ([ccs + finished[:-1], TimeoutError()], 3)):
            with self.subTest(reads=reads, size=len(final[0])), patch.object(dtls, "socket") as net:
                sock = net.socket.return_value
                sock.recv.side_effect = [hello, *final]
                sender = hue.stream._sender_type()()
                self.assertIsInstance(sender, adapter.HueSender)
                try:
                    sender.connect(HOST, KEY.username, KEY.clientkey, ROOM)
                    self.assertEqual(sock.recv.call_count, reads)
                    self.assertTrue(sender.is_connected)
                    self.assertIn(call(3.0), sock.settimeout.call_args_list)
                finally:
                    sender.disconnect()
                sock.close.assert_called_once()

    @unittest.skipUnless(find_spec("hue_entertainment"), "optional streaming extra")
    def test_failed_sdk_handshake_closes_socket_before_releasing_area(self):
        from hue_entertainment import dtls

        if hue.stream.version("hue-entertainment") != "0.7.0":
            self.skipTest("Compatibility only needed with SDK 0.7.0")
        with patch.object(dtls, "socket") as net:
            sock = net.socket.return_value
            sock.recv.side_effect = TimeoutError()
            stream = hue.HueStream(self.bridge, self.bridge.area(ROOM))
            with self.assertRaisesRegex(hue.HueError, "handshake"):
                stream.open()
            self.assertFalse(stream.connected)
            sock.close.assert_called_once()
            self.assertEqual(self.puts[-1][1], {"action": "stop"})

    def test_failed_handshake_releases_our_stream(self):
        stream = self.stream()
        self.sender.connect.side_effect = TimeoutError(KEY.username)
        with self.assertRaisesRegex(hue.HueError, "handshake"):
            stream.open()
        self.assertFalse(stream.connected)
        self.assertEqual(self.puts[-1][1], {"action": "stop"})

    def test_do_not_release_other_streamer(self):
        stream = self.stream()
        stream.open()
        self.resources[0]["active_streamer"]["rid"] = "someone else"
        stream.close()
        self.assertEqual(len(self.puts), 1)
