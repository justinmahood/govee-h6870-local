"""Speech HTTP contracts against virtual targets and a loopback announcement service."""

import asyncio
from pathlib import Path
import tempfile
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from govee_h6870.engine import EngineConfig, RuntimeTarget
from govee_h6870.engine.server import KEY_RUNTIME, _arm_announcement, create_app


class TestSpeechHTTP(AioHTTPTestCase):
    async def get_application(self):
        self.calls = []
        self.started, self.resume = asyncio.Event(), asyncio.Event()
        self.resume.set()
        self.ma_status = self.tts_status = 200

        async def service(request):
            self.calls.append(request.path)
            if request.path == "/api/tts_get_url":
                self.started.set()
                await self.resume.wait()
                return web.json_response({"url": "/test.mp3"})
            if request.path == "/api/services/music_assistant/play_announcement":
                return web.json_response({}, status=self.ma_status)
            if request.path == "/api/services/tts/speak":
                return web.json_response({}, status=self.tts_status)
            raise web.HTTPNotFound()

        ha = web.Application()
        ha.router.add_post("/api/{path:.*}", service)
        supervisor = await self.enterAsyncContext(TestServer(ha))
        self.enterContext(patch.dict("os.environ", {
            "SUPERVISOR_TOKEN": "test", "H6870_HA_API_URL": str(supervisor.make_url("/api")),
        }))
        self.payload = {
            "message": "Hi", "media_player_entity_id": "media_player.hall", "tts_entity_id": "tts.test",
        }
        self.device = {"driver": "virtual", "device_id": "desk", "pixel_count": 37}
        return create_app(EngineConfig(
            data_dir=Path(self.enterContext(tempfile.TemporaryDirectory())),
            auto_discover=False, ddp_port=0, artnet_port=0,
            sendspin_enabled=False, wled_enabled=False, devices=[self.device],
        ))

    async def test_device_and_group_share_token_and_response_contract(self):
        runtime = self.app[KEY_RUNTIME]
        group = await runtime.create_group(name="Room", member_ids=["desk"])
        for kind, target in (("device", runtime.devices["desk"]), ("group", group)):
            url = f"/api/{kind}s/{target.id}/speech/arm"
            first = await (await self.client.post(url)).json()
            self.assertEqual(set(first), {kind, "moods", "token"})
            self.assertIn("santa", first["moods"])
            self.assertEqual(first[kind]["speech_mood"], "cheerful")
            second = await (await self.client.post(url, json={"mood": "santa", "ttl_s": "20"})).json()
            self.assertTrue(second["token"])
            self.assertNotEqual(first["token"], second["token"])
            self.assertEqual(second[kind], await target.snapshot())
            stale = await self.client.post(url, json={"disarm": True, "token": first["token"]})
            self.assertEqual((await stale.json())[kind]["speech_mood"], "santa")
            cleared = await self.client.post(url, json={"disarm": True, "token": second["token"]})
            result = await cleared.json()
            self.assertIsNone(result["token"])
            self.assertFalse(result[kind]["speech_active"])

    async def test_bad_input_missing_target_and_shutdown(self):
        url = "/api/devices/desk/speech/arm"
        for body in ({"ttl_s": 10**400}, {"ttl_s": "nan"}, {"ttl_s": True}, {"disarm": "false"}, []):
            self.assertEqual((await self.client.post(url, json=body)).status, 400)
        self.assertEqual((await self.client.post("/api/groups/missing/speech/arm")).status, 404)
        for missing in ("missing", "group:missing"):
            response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id=missing))
            self.assertEqual(response.status, 404)
        self.assertFalse((await self.app[KEY_RUNTIME].devices["desk"].snapshot())["speech_active"])
        await self.app[KEY_RUNTIME].stop()
        self.assertEqual((await self.client.post(url)).status, 503)
        self.assertEqual((await self.client.post("/api/speech/say", json=self.payload)).status, 503)
        self.assertFalse(self.calls)

    async def test_replacement_while_parsing_body_never_receives_old_arm(self):
        runtime = self.app[KEY_RUNTIME]
        read = web.Request.json

        async def replace(request):
            await runtime.devices["desk"].remove()
            await runtime.add_device(self.device)
            return await read(request)

        with patch.object(web.Request, "json", replace):
            response = await self.client.post("/api/devices/desk/speech/arm", json={"mood": "santa"})
        self.assertEqual(response.status, 404)
        self.assertFalse((await runtime.devices["desk"].snapshot())["speech_active"])

    async def test_announcement_tail_cannot_end_newer_speech(self):
        runtime = self.app[KEY_RUNTIME]
        group = await runtime.create_group(name="Room", member_ids=["desk"])
        self.resume.clear()
        released = asyncio.Event()
        disarm = RuntimeTarget.disarm_speech

        async def observe(target, *, token):
            result = await disarm(target, token=token)
            released.set()
            return result

        with (
            patch("govee_h6870.engine.server._ANNOUNCEMENT_TAIL", 0),
            patch.object(RuntimeTarget, "disarm_speech", observe),
        ):
            request = asyncio.create_task(self.client.post("/api/speech/say", json=self.payload))
            try:
                await asyncio.wait_for(self.started.wait(), 2)
                self.assertTrue((await group.snapshot())["speech_active"])
                await group.arm_speech("sleepy")
            finally:
                self.resume.set()
            self.assertEqual((await request).status, 200)
            await asyncio.wait_for(released.wait(), 2)
        self.assertEqual((await group.snapshot())["speech_mood"], "sleepy")

    async def test_tts_fallback_keeps_override_and_playback_failure_releases_it(self):
        runtime = self.app[KEY_RUNTIME]
        group = await runtime.create_group(name="Room", member_ids=["desk"])
        self.ma_status = 404
        for target_id in (group.id, "group:" + group.id):
            response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id=target_id))
            self.assertEqual((await response.json())["method"], "tts.speak")
            self.assertTrue((await group.snapshot())["speech_active"])
            await group.disarm_speech()
        self.tts_status = 500
        response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id="desk"))
        self.assertEqual(response.status, 502)
        self.assertFalse((await runtime.devices["desk"].snapshot())["speech_active"])

    async def test_server_cleanup_drains_the_tail_before_closing_the_runtime(self):
        target = self.app[KEY_RUNTIME].devices["desk"]
        observed = []
        disarm = RuntimeTarget.disarm_speech

        async def observe(handle, *, token):
            result = await disarm(handle, token=token)
            observed.append((handle.id, result["speech_active"]))
            return result

        with (
            patch("govee_h6870.engine.server._ANNOUNCEMENT_TAIL", 60),
            patch.object(RuntimeTarget, "disarm_speech", observe),
        ):
            response = await self.client.post("/api/speech/say", json=self.payload)
            self.assertEqual(response.status, 200)
            self.assertTrue((await target.snapshot())["speech_active"])
            await asyncio.wait_for(self.client.close(), 3)
        self.assertEqual(observed, [("desk", False)])

    async def test_cancelled_arm_releases_its_token_when_worker_finishes(self):
        target = self.app[KEY_RUNTIME].devices["desk"]
        armed, resume = asyncio.Event(), asyncio.Event()
        arm = target.arm_speech

        async def pause(*args):
            result = await arm(*args)
            armed.set()
            await resume.wait()
            return result

        with patch.object(target, "arm_speech", pause):
            caller = asyncio.create_task(_arm_announcement(target, "santa", 25))
            try:
                await asyncio.wait_for(armed.wait(), 2)
                caller.cancel()
                await asyncio.sleep(0)
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await caller
        self.assertFalse((await target.snapshot())["speech_active"])
