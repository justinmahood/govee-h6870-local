"""Designer protocol, runtime targets and shutdown on real loopback WebSockets."""

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import patch

from aiohttp import WSCloseCode, WSMsgType, web
from aiohttp.test_utils import AioHTTPTestCase

from govee_h6870.bridges import BridgeServices
from govee_h6870.engine import DesignerSession, EngineConfig
from govee_h6870.server import KEY_RUNTIME, create_app
from govee_h6870.rendering.audio_features import AudioState


class TestDesignerSocket(AioHTTPTestCase):
    async def get_application(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        return create_app(EngineConfig(
            data_dir=directory, auto_discover=False, ddp_port=0, artnet_port=0,
            sendspin_enabled=False, wled_enabled=False,
            devices=[{"driver": "virtual", "device_id": "desk", "pixel_count": 2},
                     {"driver": "virtual", "device_id": "wall", "pixel_count": 3}],
        ))

    async def event(self, ws, kind):
        async with asyncio.timeout(2):
            async for msg in ws:
                if msg.type == WSMsgType.TEXT and msg.json()["type"] == kind:
                    return msg.json()
        self.fail(f"Designer closed before {kind}")

    async def frame(self, ws, count):
        async with asyncio.timeout(2):
            async for msg in ws:
                if msg.type == WSMsgType.BINARY and len(msg.data) == 3 * count:
                    return msg.data
        self.fail(f"Designer closed before a {count}-pixel frame")

    async def assert_close(self, ws, code):
        async with asyncio.timeout(2):
            while (msg := await ws.receive()).type in (WSMsgType.TEXT, WSMsgType.BINARY):
                continue
            self.assertEqual(msg.type, WSMsgType.CLOSE)
            self.assertEqual(msg.data, code)

    async def test_connection_error_in_audio_callback_logs_and_closes_as_internal_error(self):
        with (
            patch.object(BridgeServices, "live_audio", side_effect=ConnectionError("audio feed lost")),
            self.assertLogs("wavefront.server", "ERROR") as logged,
        ):
            async with self.client.ws_connect("/ws/designer") as ws:
                await ws.send_json({"audio_mode": "live"})
                await self.assert_close(ws, WSCloseCode.INTERNAL_ERROR)
        self.assertIn("audio feed lost", logged.output[0])

    async def test_connection_error_sending_a_frame_is_a_disconnect(self):
        with (
            patch.object(web.WebSocketResponse, "send_bytes", side_effect=ConnectionResetError()),
            self.assertNoLogs("wavefront.server", "ERROR"),
        ):
            async with self.client.ws_connect("/ws/designer") as ws:
                await self.assert_close(ws, WSCloseCode.GOING_AWAY)

    async def test_validation_reply_waits_for_inflight_frame_and_meter(self):
        blocked, resume, rejected = asyncio.Event(), asyncio.Event(), asyncio.Event()
        send_bytes = web.WebSocketResponse.send_bytes
        configure = DesignerSession.configure
        count = 0

        async def hold_third_frame(socket, data):
            nonlocal count
            count += 1
            if count == 3:
                blocked.set()
                await resume.wait()
            await send_bytes(socket, data)

        async def observe_validation(session, settings):
            try:
                await configure(session, settings)
            except ValueError:
                rejected.set()
                raise

        with (
            patch.object(web.WebSocketResponse, "send_bytes", hold_third_frame),
            patch.object(DesignerSession, "configure", observe_validation),
        ):
            async with self.client.ws_connect("/ws/designer") as ws, asyncio.timeout(3):
                try:
                    await blocked.wait()
                    await ws.send_json({"speed": "invalid"})
                    await rejected.wait()
                finally:
                    resume.set()
                for _ in range(3):
                    self.assertEqual(len(await ws.receive_bytes()), 6)
                self.assertEqual((await ws.receive_json())["type"], "meter")
                self.assertEqual((await ws.receive_json())["type"], "error")
                self.assertEqual(len(await ws.receive_bytes()), 6)

    async def test_live_audio_and_one_meter_per_three_packed_frames(self):
        audio = AudioState(loudness=0.33333, bass=0.25, mids=0.125, highs=0.5, peak_flash=0.9, downbeat_flash=1.0)
        with patch.object(BridgeServices, "live_audio", return_value=("wled", audio)):
            async with self.client.ws_connect("/ws/designer") as ws, asyncio.timeout(3):
                await ws.send_json({"audio_mode": "live"})
                for _ in range(3):
                    for _ in range(3):
                        self.assertEqual(len(await ws.receive_bytes()), 6)
                    meter = await ws.receive_json()
                    if meter["live_source"] == "wled":
                        break
                self.assertEqual(meter, {
                    "type": "meter", "live_source": "wled", "loudness": 0.333,
                    "bass": 0.25, "mids": 0.125, "highs": 0.5, "peak": 0.9, "downbeat": 1.0,
                })

    async def test_invalid_config_keeps_session_and_recovers_with_partial_edits(self):
        async with self.client.ws_connect("/ws/designer") as ws:
            await ws.send_json({"type": "config", "device_id": "wall", "paused": True})
            for raw in ("{", "[]", '{"bpm":null}', '{"manual":"bad"}', '{"device_id":[]}', '{"preset":{}}'):
                await ws.send_str(raw)
                self.assertTrue((await self.event(ws, "error"))["message"])
            await ws.send_json({"type": "tap_beat"})
            await ws.send_json({"type": "tap_downbeat"})
            await ws.send_json({"paused": False, "audio_mode": "manual", "manual": {"bass": 0.123}})
            await self.frame(ws, 3)
            meter = await self.event(ws, "meter")
            self.assertEqual(meter["bass"], 0.123)
            self.assertGreater(meter["downbeat"], 0)

    async def test_default_target_and_missing_explicit_ids_never_enable_unrelated_lights(self):
        engine = self.app[KEY_RUNTIME]
        desk = engine.devices["desk"]
        async with self.client.ws_connect("/ws/designer") as ws:
            await ws.send_json({"send_to_tree": True})
            refusal = await self.event(ws, "tree_output")
            self.assertFalse(refusal["enabled"])
            self.assertIn("Turn on", refusal["message"])
            await desk.command({"rgb": [1, 2, 3]})
            for selection in ({"group_id": "gone", "device_id": "desk"},
                              {"device_id": "unknown"}, {"display_id": "display:missing"},
                              {"display_id": "desk", "device_id": "desk"}, {"display_id": ""},
                              {"display_id": "display:gone"}, {"display_id": None},
                              {"device_id": "display:gone"}, {"device_id": "display:"}):
                await ws.send_json({**selection, "send_to_tree": True})
                refusal = await self.event(ws, "tree_output")
                self.assertFalse(refusal["enabled"])
                self.assertIn("available", refusal["message"])
                await self.frame(ws, 250)
                self.assertEqual((await desk.snapshot())["mode"], "color")
            await ws.send_json({"device_id": "", "send_to_tree": True})
            await self.frame(ws, 2)
            self.assertEqual((await desk.snapshot())["mode"], "designer")

    async def test_empty_inventory_allows_preview_without_live_output(self):
        engine = self.app[KEY_RUNTIME]
        for device in engine.devices.values():
            await device.remove()
        async with self.client.ws_connect("/ws/designer") as ws:
            await self.frame(ws, 250)
            await ws.send_json({"send_to_tree": True})
            self.assertFalse((await self.event(ws, "tree_output"))["enabled"])
            await self.frame(ws, 250)

    async def test_transient_driver_failure_recovers_then_disconnect_releases_output(self):
        engine = self.app[KEY_RUNTIME]
        wall = engine.devices["wall"]
        await wall.command({"rgb": [1, 2, 3], "brightness": 100})
        output = engine.manager.devices["wall"]._output
        write = output.write_frame
        attempts = 0

        def flaky(frame):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionError("temporary device failure")
            write(frame)

        with patch.object(output, "write_frame", flaky):
            async with self.client.ws_connect("/ws/designer") as ws:
                await ws.send_json({"device_id": "wall", "send_to_tree": True})
                await self.frame(ws, 3)
                await self.frame(ws, 3)
                self.assertGreaterEqual(attempts, 2)
                self.assertEqual((await wall.snapshot())["mode"], "designer")
            # Restoration must precede the normal two-second lease expiry.
            async with asyncio.timeout(1):
                while (await wall.snapshot())["mode"] != "color":
                    await asyncio.sleep(0.01)
            self.assertEqual(await wall.virtual_frame(), ((1, 2, 3),) * 3)

    async def test_display_removal_and_explicit_reselection(self):
        engine = self.app[KEY_RUNTIME]
        display = await engine.assemble_display(name="Room", member_ids=["desk", "wall"])
        await display.command({"rgb": [4, 5, 6]})
        desk, wall = engine.devices.values()
        async with self.client.ws_connect("/ws/designer") as ws:
            await ws.send_json({"display_id": display.display_id, "send_to_tree": True})
            await self.frame(ws, 5)
            for device in (desk, wall):
                self.assertEqual((await device.snapshot())["mode"], "designer")
            await display.remove()
            self.assertFalse((await self.event(ws, "tree_output"))["enabled"])
            for device in (desk, wall):
                self.assertEqual((await device.snapshot())["mode"], "color")
            await ws.send_json({"device_id": "wall", "send_to_tree": True})
            await self.frame(ws, 3)
            self.assertEqual((await wall.snapshot())["mode"], "designer")
            await ws.send_json({"paused": True})
            # A validation reply fences the preceding pause without a sleep.
            await ws.send_json({"speed": "invalid"})
            await self.event(ws, "error")
            self.assertEqual((await wall.snapshot())["mode"], "color")

    async def test_stopping_runtime_closes_paused_designer(self):
        engine = self.app[KEY_RUNTIME]
        async with self.client.ws_connect("/ws/designer") as ws, asyncio.timeout(3):
            await ws.send_json({"paused": True})
            await ws.send_json({"speed": "invalid"})
            await self.event(ws, "error")
            await engine.stop()
            await self.assert_close(ws, WSCloseCode.GOING_AWAY)

    async def test_stopping_runtime_releases_active_designer_before_device_close(self):
        engine = self.app[KEY_RUNTIME]
        wall = engine.devices["wall"]
        await wall.command({"rgb": [1, 2, 3]})
        device = engine.manager.devices["wall"]
        close = device.close
        modes = []

        def observe_close():
            modes.append(device.mode)
            close()

        with patch.object(device, "close", observe_close):
            async with self.client.ws_connect("/ws/designer") as ws, asyncio.timeout(3):
                await ws.send_json({"device_id": "wall", "send_to_tree": True})
                await self.frame(ws, 3)
                self.assertEqual((await wall.snapshot())["mode"], "designer")
                await engine.stop()
                await self.assert_close(ws, WSCloseCode.GOING_AWAY)
        self.assertEqual(modes, ["color"])
