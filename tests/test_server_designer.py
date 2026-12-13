"""Designer protocol, runtime targets and shutdown on real loopback WebSockets."""

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import patch

from aiohttp import WSCloseCode, WSMsgType
from aiohttp.test_utils import AioHTTPTestCase

from govee_h6870.bridges import BridgeServices
from govee_h6870.engine import EngineConfig
from govee_h6870.engine.server import KEY_RUNTIME, create_app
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
            for selection in ({"device_id": "unknown"}, {"group_id": "missing"}, {"device_id": "group:gone"}):
                await ws.send_json({**selection, "send_to_tree": True})
                refusal = await self.event(ws, "tree_output")
                self.assertFalse(refusal["enabled"])
                self.assertIn("available", refusal["message"])
                await self.frame(ws, 250)
                self.assertEqual((await desk.snapshot())["mode"], "color")

    async def test_group_alias_removal_and_explicit_reselection(self):
        engine = self.app[KEY_RUNTIME]
        group = await engine.create_group(name="Room", member_ids=["desk", "wall"])
        await group.command({"rgb": [4, 5, 6]})
        desk, wall = engine.devices.values()
        async with self.client.ws_connect("/ws/designer") as ws:
            await ws.send_json({"device_id": "group:" + group.id, "send_to_tree": True})
            await self.frame(ws, 5)
            for device in (desk, wall):
                self.assertEqual((await device.snapshot())["mode"], "designer")
            await group.remove()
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
            close = await ws.receive()
            self.assertEqual(close.type, WSMsgType.CLOSE)
            self.assertEqual(close.data, WSCloseCode.GOING_AWAY)
