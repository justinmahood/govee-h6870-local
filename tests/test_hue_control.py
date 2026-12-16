"""Run against the independent client and again against the application bundle."""

import hashlib
import http.client
import importlib
from importlib.util import find_spec
import io
import json
import os
import struct
from pathlib import Path
import ssl
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch
from uuid import UUID

if find_spec("wavefront") is None:
    import hue_area_control as hue
else:
    from wavefront import hue_control as hue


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
        self.assertEqual(json.loads(body)["devicetype"], "wavefront#engine")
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

    def test_light_restore_rate_limit_rechecks_mode_before_retry(self):
        light = hue.Fixture(BULB, "Desk", True, True)
        bridge = hue.HueBridge(KEY)
        normal = {"data": [{"id": BULB, "mode": "normal"}], "errors": []}
        busy = {"data": [{"id": BULB, "mode": "streaming"}], "errors": []}
        limited = Mock(status=429)
        self.response.read.side_effect = [json.dumps(normal).encode(), json.dumps(busy).encode()]
        self.conn.getresponse.side_effect = [self.response, limited, self.response]
        with patch.object(hue.bridge, "time") as clock:
            clock.monotonic.return_value = 0.0
            with self.assertRaisesRegex(hue.HueError, "streaming"):
                bridge.set_light(light, on=True)
        clock.sleep.assert_called_once_with(0.25)
        self.assertEqual([c.args[0] for c in self.conn.request.call_args_list], ["GET", "PUT", "GET"])

    def test_invalid_host_or_key(self):
        with self.assertRaises(ValueError):
            hue.pair("https://host:443/")
        with self.assertRaises(ValueError):
            hue.Pairing(HOST, KEY.fingerprint, "key\r\n", KEY.clientkey)
        self.conn.connect.assert_not_called()

    def test_tls_floor_and_missing_peer_certificate(self):
        https = http.client.HTTPSConnection
        for cert in (None, b""):
            self.conn.sock.getpeercert.return_value = cert
            with self.assertRaisesRegex(hue.HueError, "certificate"):
                hue.HueBridge(KEY).areas()
            context = https.call_args.kwargs["context"]
            self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.conn.request.assert_not_called()

    def test_cli_defaults_to_wavefront_config_directory(self):
        cli = importlib.import_module(f"{hue.__name__}.__main__")
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.object(Path, "home", return_value=home), patch.object(cli, "pair", return_value=KEY), \
                patch.object(sys, "argv", ["hue_control", "pair", HOST]), patch.object(sys, "stdout", io.StringIO()):
            cli.main()
        self.assertEqual(hue.Pairing.load(home / ".config/wavefront/hue-pairing.json"), KEY)

    def test_cli_pair_prints_fingerprint_without_secrets(self):
        self.response.read.return_value = json.dumps([{"success": {
            "username": KEY.username, "clientkey": KEY.clientkey,
        }}]).encode()
        cli = importlib.import_module(f"{hue.__name__}.__main__")
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "hue-pairing.json"
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["hue_control", "--file", str(path), "pair", HOST]), \
                patch.object(sys, "stdout", stdout):
            cli.main()
        output = stdout.getvalue()
        self.assertIn(str(path), output)
        self.assertIn(KEY.fingerprint, output)
        self.assertNotIn(KEY.username, output)
        self.assertNotIn(KEY.clientkey, output)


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
        elif path.startswith("/clip/v2/resource/entertainment_configuration/"):
            area_id = path.rsplit("/", 1)[-1]
            data = [r for r in self.resources if r.get("id") == area_id]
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
        self.devices = [
            {"metadata": {"name": "Empty"}, "services": None},
            {"metadata": {"name": "Bad"}, "services": [{"rid": "not-a-uuid", "rtype": "entertainment"}]},
            {"metadata": {"name": "Shelf"}, "services": [{"rid": STRIP.upper(), "rtype": "entertainment"}]},
        ]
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
                if hue.stream.version("hue-entertainment") == "0.7.0":
                    delivered.clear()
                    stream.finish([hue.LightState(True, 50, (.5, .25)), None, hue.LightState(False, 100, (.25, .5))])
                    self.assertTrue(delivered.wait(2))
                    final = transport.return_value.send.call_args.args[0]
                    self.assertEqual(final[14], 1)
                    self.assertEqual(final[52:], bytes.fromhex("00 800040008000 07 400080000000"))
            finally:
                stream.close()

    def test_other_sdk_versions_use_public_sender(self):
        sdk = Mock()
        with patch.dict(sys.modules, {"hue_entertainment": sdk}), \
                patch.object(hue.stream, "version", return_value="0.7.1"):
            self.assertIs(hue.stream._sender_type(), sdk.HueDtlsStreamer)

    def test_finish_native_xy_keeps_xy_mode_and_encoding_for_late_sender_ticks(self):
        import types

        class FakeColorMode:
            RGB = 0
            XY = 1

        class FakeCommand:
            def __init__(self, channel_id, red, green, blue):
                self.channel_id = channel_id
                self.red = red
                self.green = green
                self.blue = blue

        class FakeStreamer:
            def __init__(self):
                self.color_mode = FakeColorMode.RGB
                self.sent = []
                self.super_encoded = []

            def set_color_mode(self, mode):
                self.color_mode = mode

            def send_colors(self, commands):
                self.sent.append(commands)

            def _encode_channel(self, cmd):
                self.super_encoded.append(cmd)
                return b"super"

        fake_sdk = types.ModuleType("hue_entertainment")
        fake_sdk.ColorMode = FakeColorMode
        fake_sdk.HueDtlsStreamer = FakeStreamer
        fake_sdk.LightColorCommand = FakeCommand
        fake_constants = types.ModuleType("hue_entertainment.constants")
        fake_constants.HUE_ENTERTAINMENT_PORT = 2100
        fake_dtls = types.ModuleType("hue_entertainment.dtls")
        fake_dtls._DtlsConnection = object

        mod_name = hue.__name__ + "._dtls"
        # A submodule import also assigns the child on the parent package.
        # Restore both references so later tests patch the actual transport.
        prev = sys.modules.get(mod_name)
        with patch.object(hue, "_dtls", None, create=True):
            with patch.dict(sys.modules, {
                "hue_entertainment": fake_sdk,
                "hue_entertainment.constants": fake_constants,
                "hue_entertainment.dtls": fake_dtls,
            }), patch("time.sleep"):
                sys.modules.pop(mod_name, None)
                adapter = importlib.import_module(mod_name)
                sender = adapter.HueSender()
                # Plain RGB commands always delegate to super(), even in XY mode.
                rgb_cmd = FakeCommand(0, 65535, 0, 0)
                self.assertEqual(sender._encode_channel(rgb_cmd), b"super")
                sender.finish_native_xy([
                    (0, hue.LightState(True, 50, (0.5, 0.25))),
                    (7, hue.LightState(False, 100, (0.25, 0.5))),
                ])
                # After finish_native_xy returns (before disconnect), XY mode stays active
                # and late ticks/keepalives still pack native XY with 0 brightness for off lights.
                self.assertEqual(sender.color_mode, FakeColorMode.XY)
                self.assertEqual(len(sender.sent), 6)
                encoded = b"".join(sender._encode_channel(cmd) for cmd in sender.sent[-1])
                self.assertEqual(encoded, bytes.fromhex("00 800040008000 07 400080000000"))
                self.assertEqual(sender.super_encoded, [rgb_cmd])
        self.assertIs(sys.modules.get(mod_name), prev)
        self.assertIs(getattr(hue, "_dtls", None), prev)
        self.assertEqual(hasattr(hue, "_dtls"), prev is not None)

    def test_stream_refuses_writes_after_finish(self):
        stream = self.stream()
        stream.open()
        type(self.sender).finish_native_xy = Mock()
        try:
            stream.finish([hue.LightState(True, 50, (0.5, 0.25)), None, None])
            with self.assertRaisesRegex(hue.HueError, "not connected"):
                stream.write([(255, 0, 0), (0, 255, 0), (0, 0, 255)])
        finally:
            delattr(type(self.sender), "finish_native_xy")
            stream.close()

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

    def test_area_ignores_unrelated_broken_areas(self):
        broken_unmappable = {
            "id": OTHER, "metadata": {"name": "Broken"}, "status": "inactive",
            "channels": [
                {"channel_id": 0, "position": {"x": float("nan"), "y": 0, "z": 0},
                 "members": [{"service": {"rid": "multi-light-svc", "rtype": "entertainment"}}]},
            ],
        }
        self.resources = [room(), broken_unmappable]
        area = self.bridge.area(ROOM, require_idle_bridge=True)
        self.assertEqual(area.id, ROOM)
        self.assertEqual(area.light_ids, (BULB, STRIP))
        broken_unmappable["status"] = "active"
        with self.assertRaisesRegex(hue.HueError, "in use"):
            self.bridge.area(ROOM, require_idle_bridge=True)
        self.assertEqual(self.bridge.area(ROOM).id, ROOM)

        # Target area using device-service fallback still succeeds alongside a broken unrelated area.
        broken_unmappable["status"] = "inactive"
        del self.resources[0]["light_services"]
        self.devices = [
            {"services": [{"rtype": "entertainment", "rid": "lamp"}, {"rtype": "light", "rid": BULB}]},
            {"services": [{"rtype": "entertainment", "rid": "bar"}, {"rtype": "light", "rid": STRIP}]},
            {"services": [{"rtype": "entertainment", "rid": "multi-light-svc"},
                          {"rtype": "light", "rid": BULB}, {"rtype": "light", "rid": STRIP}]},
        ]
        self.assertEqual(self.bridge.area(ROOM).light_ids, (BULB, STRIP))

    def test_stop_ignores_removed_lights_and_unrelated_areas(self):
        stream = self.stream()
        area = self.bridge.area(ROOM)
        stream.open()
        self.resources[0]["channels"] = []
        self.resources[0]["light_services"] = []
        self.resources.append({
            "id": OTHER, "metadata": {"name": "Broken"}, "status": "inactive",
            "channels": [{"channel_id": -1, "position": {"x": 2, "y": 0, "z": 0}, "members": []}],
        })
        stream.close()
        self.assertEqual(self.puts, [
            (f"/clip/v2/resource/entertainment_configuration/{ROOM}", {"action": "start"}),
            (f"/clip/v2/resource/entertainment_configuration/{ROOM}", {"action": "stop"}),
        ])
        self.puts.clear()
        self.resources[0]["status"] = "inactive"
        self.bridge.stop(area, "ours")
        self.assertEqual(self.puts, [])
        self.resources[0]["status"] = "active"
        self.resources[0]["active_streamer"] = {"rid": "someone else"}
        self.bridge.stop(area, "ours")
        self.assertEqual(self.puts, [])
        self.resources.clear()
        with self.assertRaisesRegex(hue.HueError, "invalid Entertainment area status"):
            self.bridge.stop(area, "ours")

    def test_stream_write_and_close_sanitize_sender_errors(self):
        stream = self.stream()
        stream.open()
        self.sender.send_colors.side_effect = RuntimeError(f"dtls failure {KEY.clientkey}")
        with self.assertRaisesRegex(hue.HueError, "frame send") as raised:
            stream.write([(255, 0, 0), (0, 255, 0), (0, 0, 255)])
        self.assertNotIn(KEY.clientkey, str(raised.exception))
        self.sender.disconnect.side_effect = RuntimeError(f"disconnect failure {KEY.username}")
        with self.assertRaisesRegex(hue.HueError, "disconnect") as raised:
            stream.close()
        self.assertNotIn(KEY.username, str(raised.exception))
        self.assertFalse(stream.connected)
        self.assertEqual([body for _, body in self.puts], [{"action": "start"}, {"action": "stop"}])
        stream.close()
        self.assertEqual(self.sender.disconnect.call_count, 1)


class TestFixtureRoutes(unittest.TestCase):
    def test_bulk_idle_states_preserve_native_values_and_isolate_bad_rows(self):
        bulb = dict(self.light, on={"on": False}, dimming={"brightness": 31.27},
                    color={"xy": {"x": .42, "y": .35}},
                    color_temperature={"mirek": 344, "mirek_valid": True})
        strip = dict(bulb, id=STRIP, color_temperature={"mirek": 344, "mirek_valid": False})
        good = hue.LightState(False, 31.27, (.42, .35))
        self.gets["light"] = [bulb, strip, {"id": OTHER}]
        self.assertEqual(self.bridge.light_states(), {BULB: hue.LightState(False, 31.27, (.42, .35), 344),
                                                     STRIP: good})
        self.assertEqual(hue.bridge._request.call_count, 1)
        for change in ({"mode": "streaming"}, {"on": {"on": 1}}, {"color": {}},
                       {"dimming": {"brightness": float("nan")}}, {"dimming": {"brightness": True}},
                       {"color_temperature": {"mirek": None, "mirek_valid": True}}):
            self.gets["light"] = [dict(bulb, **change), strip]
            self.assertEqual(self.bridge.light_states(), {STRIP: good})
        self.gets["light"] = [bulb, strip, bulb]
        self.assertEqual(self.bridge.light_states(), {STRIP: good})
        self.assertEqual(self.writes, [])

    def setUp(self):
        self.bridge = hue.HueBridge(KEY)
        self.route = hue.FixtureRoute(self.bridge)
        self.first = hue.Fixture(BULB, "Desk", True, True, str(UUID(int=10)))
        self.second = hue.Fixture(STRIP, "Shelf", True, True, str(UUID(int=11)))
        self.owner = {"rid": OTHER, "rtype": "device"}
        self.light = {"id": BULB, "owner": self.owner, "metadata": {"name": "Desk"},
                      "mode": "normal", "dimming": {}, "color": {}}
        self.renderer = {"id": self.first.renderer, "renderer": True, "owner": self.owner,
                         "renderer_reference": {"rtype": "light", "rid": BULB},
                         "segments": {"max_segments": 1}}
        self.areas = []
        self.writes = []
        self.gets = {"light": [self.light], f"light/{BULB}": [self.light],
                     "entertainment": [self.renderer]}
        self.enterContext(patch.object(hue.bridge, "_request", side_effect=self.request))

    def request(self, host, method, path, body=None, pairing=None):
        self.assertEqual((host, pairing), (HOST, KEY))
        path = path.removeprefix("/clip/v2/resource/")
        result = []
        if method == "GET":
            result = self.areas if path == "entertainment_configuration" else self.gets[path]
        else:
            self.writes.append((method, path, body))
            if method == "POST":
                self.assertEqual(path, "entertainment_configuration")
                self.areas.append({"id": ROOM, "status": "inactive", "metadata": body["metadata"]})
                result = [{"rtype": "entertainment_configuration", "rid": ROOM}]
            if method in ("POST", "PUT") and "locations" in body:
                services = [location["service"] for location in body["locations"]["service_locations"]]
                lights = {self.first.renderer: BULB, self.second.renderer: STRIP}
                # The order chosen by the Bridge need not match the POST.
                self.areas[-1].update(
                    light_services=[{"rtype": "light", "rid": lights[s["rid"]]} for s in services],
                    channels=[{"channel_id": 7 - i, "position": {"x": 0, "y": 0, "z": 0},
                               "members": [{"index": 0, "service": s}]} for i, s in enumerate(services)])
            if method == "DELETE":
                self.assertEqual(path, f"entertainment_configuration/{ROOM}")
                self.areas.pop()
        return {"errors": [], "data": result}, KEY.fingerprint, None

    def test_inventory_and_static_control_do_not_require_an_area(self):
        self.gets["light"].append({"id": OTHER, "metadata": {"name": "Hall"}, "dimming": {}})
        with patch.object(self.bridge, "areas", side_effect=AssertionError):
            first, hall = self.bridge.fixtures()
            self.assertEqual(first, self.first)
            self.assertEqual(hall, hue.Fixture(OTHER, "Hall", True, False))
            self.bridge.set_light(first, on=True, brightness=30, xy=(0.1, 0.4))
            with self.assertRaises(ValueError):
                self.bridge.set_light(hall, xy=(0.1, 0.4))
            self.light["mode"] = "streaming"
            with self.assertRaisesRegex(hue.HueError, "streaming"):
                self.bridge.set_light(first, on=False)
        self.assertEqual(self.writes, [("PUT", f"light/{BULB}", {
            "on": {"on": True}, "dimming": {"brightness": 30}, "color": {"xy": {"x": 0.1, "y": 0.4}},
        })])

    def test_only_acquisition_resolves_near_white_xy_with_one_pinned_mode_lookup(self):
        white = dict(self.light, on={"on": True}, dimming={"brightness": 45.25},
                     color={"xy": {"x": .4462, "y": .4086}},
                     color_temperature={"mirek": 348, "mirek_valid": True})
        self.gets["light"] = [dict(white, id_v1="/lights/1"), dict(white, id=STRIP, id_v1="/lights/2")]
        normal = self.bridge.light_states()
        self.assertEqual(normal[BULB].mirek, 348)
        hue.bridge._request.assert_called_once()
        modes = {"1": {"state": {"colormode": "xy", "bri": 0}}, "2": {"state": {"colormode": "ct"}}}
        with patch.object(self.bridge, "_resource", return_value=self.gets["light"]):
            hue.bridge._request.reset_mock()
            hue.bridge._request.side_effect = [(modes, KEY.fingerprint, None), hue.HueError("unavailable"),
                                               ([{"error": {}}], KEY.fingerprint, None)]
            saved = self.bridge.light_states(resolve_modes_for={BULB, STRIP})
            hue.bridge._request.assert_called_once_with(HOST, "GET", f"/api/{KEY.username}/lights", pairing=KEY)
            self.assertEqual(saved[BULB], hue.LightState(True, 45.25, (.4462, .4086)))
            self.assertEqual(saved[STRIP], normal[STRIP])
            for _ in range(2):
                self.assertEqual(self.bridge.light_states(resolve_modes_for={BULB}), normal)

    def test_native_white_restore_requires_a_supported_idle_light_and_excludes_xy(self):
        self.light["color_temperature"] = {"mirek_valid": False}
        self.bridge.set_light(self.first, on=False, brightness=12.34, mirek=348)
        self.assertEqual(self.writes, [("PUT", f"light/{BULB}", {
            "on": {"on": False}, "dimming": {"brightness": 12.34}, "color_temperature": {"mirek": 348},
        })])
        for settings in ({"mirek": True}, {"mirek": 0}, {"mirek": 300, "xy": (.4, .3)}):
            with self.assertRaises(ValueError):
                self.bridge.set_light(self.first, **settings)
        del self.light["color_temperature"]
        with self.assertRaises(hue.HueError):
            self.bridge.set_light(self.first, mirek=348)
        self.assertEqual(len(self.writes), 1)

    def test_conditional_restore_rechecks_native_state_even_after_rate_limit(self):
        state = hue.LightState(True, 45.25, (.4462, .4086), 348)
        white = dict(self.light, on={"on": True}, dimming={"brightness": 45.25},
                     color={"xy": {"x": .4462, "y": .4086}},
                     color_temperature={"mirek": 348, "mirek_valid": True})
        path = f"light/{BULB}"
        body = {"color_temperature": {"mirek": 348}}
        with patch.object(hue.bridge, "time") as clock, patch.object(self.bridge, "_resource") as resource:
            clock.monotonic.return_value = 0.0
            resource.side_effect = [[white], [], [white], hue.bridge._RateLimited("429"),
                                    [dict(white, dimming={"brightness": 45.24})]]
            self.bridge.set_light(self.first, mirek=348, expected=state)
            self.bridge.set_light(self.first, mirek=348, expected=state)
            self.assertEqual(resource.call_args_list,
                             [call(path), call(path, body), call(path), call(path, body), call(path)])
            resource.reset_mock()
            resource.side_effect = [[dict(white, on={"on": False})], [self.light],
                                    [dict(white, mode="streaming")]]
            self.bridge.set_light(self.first, mirek=348, expected=state)
            for _ in range(2):
                with self.assertRaises(hue.HueError):
                    self.bridge.set_light(self.first, mirek=348, expected=state)
            self.assertEqual(resource.call_args_list, [call(path)] * 3)

    def test_paced_light_commands_retry_only_explicit_rate_limits_with_a_bound(self):
        limited = hue.bridge._RateLimited("429")
        with patch.object(hue.bridge, "time") as clock, patch.object(self.bridge, "_resource") as resource:
            clock.monotonic.return_value = 0.0
            resource.side_effect = [[self.light], limited, [self.light], [], [self.light], []]
            self.bridge.set_light(self.first, on=True)
            self.bridge.set_light(self.first, on=False)
            self.assertEqual(clock.sleep.call_args_list, [call(0.25), call(0.1)])
            self.assertEqual(resource.call_args_list[1], resource.call_args_list[3])
            resource.reset_mock()
            resource.side_effect = limited
            with self.assertRaisesRegex(hue.HueError, "429"):
                self.bridge.set_light(self.first, on=False)
            self.assertEqual(resource.call_count, 3)
            resource.reset_mock()
            resource.side_effect = [[self.light], hue.HueError("timeout")]
            with self.assertRaisesRegex(hue.HueError, "timeout"):
                self.bridge.set_light(self.first, on=False)
            self.assertEqual(resource.call_count, 2)

    def test_conflicting_or_ambiguous_renderers_remain_static_only(self):
        for services in ([], [dict(self.renderer, owner={"rid": ROOM, "rtype": "device"})],
                         [self.renderer, dict(self.renderer, id=STRIP)],
                         [dict(self.renderer, segments={"max_segments": 3})],
                         [dict(self.renderer, renderer=False)]):
            self.gets["entertainment"] = services
            light, = self.bridge.fixtures()
            self.assertIsNone(light.renderer)
            with self.assertRaises(ValueError):
                self.route.select([light])
            with self.assertRaisesRegex(hue.HueError, "renderer changed"):
                self.route.select([self.first])
        self.assertFalse(self.writes)

    def test_resize_and_order_by_channel_then_delete_only_owned_area(self):
        self.bridge.fixtures = Mock(return_value=(self.first, self.second))
        original = dict(room(), id=OTHER, metadata={"name": "Wavefront user area"})
        self.areas.append(original)
        area, order = self.route.select([self.first])
        self.assertEqual(order, (BULB,))
        changed, order = self.route.select([self.first, self.second])
        self.assertEqual(area.id, changed.id)
        self.assertEqual(order, (STRIP, BULB))
        self.assertEqual(self.route.select([self.second, self.first]), (changed, order))
        self.route.close()
        self.route.close()
        self.assertEqual(self.areas, [original])
        self.assertEqual([(m, p) for m, p, _ in self.writes], [
            ("POST", "entertainment_configuration"), ("PUT", f"entertainment_configuration/{ROOM}"),
            ("DELETE", f"entertainment_configuration/{ROOM}"),
        ])

    def test_read_timeout_after_successful_create_can_still_clean_up(self):
        with patch.object(self.bridge, "area", side_effect=hue.HueError("timeout")):
            with self.assertRaisesRegex(hue.HueError, "timeout"):
                self.route.select([self.first])
        self.assertEqual(len(self.areas), 1)
        self.route.close()
        self.assertEqual(self.areas, [])

    def test_pending_area_with_edited_position_is_left_intact(self):
        with patch.object(self.bridge, "area", side_effect=hue.HueError("timeout")):
            with self.assertRaisesRegex(hue.HueError, "timeout"):
                self.route.select([self.first])
        self.areas[0]["channels"][0]["position"]["x"] = 0.5
        self.route.close()
        self.assertEqual(len(self.areas), 1)

    def test_misrouted_area_is_never_returned_for_playback(self):
        with patch.object(self.bridge, "area", wraps=self.bridge.area) as read:
            def wrong(area_id):
                self.areas[0]["channels"][0]["members"][0]["index"] = 2
                return hue.HueBridge.area(self.bridge, area_id)
            read.side_effect = wrong
            with self.assertRaisesRegex(hue.HueError, "exactly"):
                self.route.select([self.first])
        self.assertEqual(self.areas, [])

    def test_exact_existing_area_borrowed_without_edits_even_with_wavefront_name(self):
        other = hue.FixtureRoute(self.bridge)
        area, order = other.select([self.first])
        self.writes.clear()
        self.assertEqual(self.route.select([self.first]), (area, order))
        self.route.close()
        self.areas[0]["status"] = "active"
        with self.assertRaisesRegex(hue.HueError, "in use"):
            self.route.select([self.first])
        with self.assertRaisesRegex(hue.HueError, "in use"):
            other.close()
        self.assertFalse(self.writes)
        self.areas[0]["status"] = "inactive"
        self.areas[0]["channels"][0]["position"]["x"] = 0.3
        with self.assertRaisesRegex(hue.HueError, "edited"):
            other.close()
        self.assertFalse(self.writes)
