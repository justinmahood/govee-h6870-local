"""Speech HTTP contracts against virtual targets and a loopback announcement service."""

import asyncio
import json
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

from govee_h6870.engine import EngineConfig, RuntimeTarget
from govee_h6870.engine.server import KEY_HA_SPEECH, KEY_RUNTIME, _arm_announcement, create_app


class TestSpeechHTTP(AioHTTPTestCase):
    async def get_application(self):
        self.calls = []
        self.payloads = []
        self.headers = []
        self.states = []
        self.states_status = 200
        self.started, self.resume = asyncio.Event(), asyncio.Event()
        self.resume.set()
        self.ma_status = self.tts_status = 200

        async def service(request):
            self.calls.append(request.path)
            self.headers.append(request.headers.get("Authorization"))
            if request.path == "/api/states":
                return web.json_response(self.states, status=self.states_status)
            self.payloads.append(await request.json())
            if request.path == "/api/tts_get_url":
                self.started.set()
                await self.resume.wait()
                return web.json_response({"url": "/test.mp3"})
            if request.path == "/api/services/music_assistant/play_announcement":
                return web.json_response({}, status=self.ma_status)
            if request.path == "/api/services/tts/speak":
                return web.json_response({"debug": "private upstream details"}, status=self.tts_status)
            raise web.HTTPNotFound()

        ha = web.Application()
        ha.router.add_get("/api/states", service)
        ha.router.add_post("/api/{path:.*}", service)
        supervisor = await self.enterAsyncContext(TestServer(ha))
        self.enterContext(patch.dict("os.environ", {
            "SUPERVISOR_TOKEN": "test", "H6870_HA_API_URL": str(supervisor.make_url("/api")),
        }))
        self.payload = {
            "message": "Hi", "media_player_entity_id": "media_player.hall", "tts_entity_id": "tts.test",
        }
        self.device = {"driver": "virtual", "device_id": "desk", "pixel_count": 37}
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        return create_app(EngineConfig(
            data_dir=self.directory,
            auto_discover=False, ddp_port=0, artnet_port=0,
            sendspin_enabled=False, wled_enabled=False, devices=[self.device],
        ))

    async def test_options_rank_groups_filter_players_and_report_supervisor_failures(self):
        self.states = [
            {"entity_id": "media_player.tv", "state": "idle"},
            {"entity_id": "tts.z", "attributes": {"friendly_name": "Zed"}},
            {"entity_id": "media_player.hidden", "state": "unavailable"},
            {"entity_id": "media_player.ma", "attributes": {"app_id": "music_assistant"}},
            {"entity_id": "media_player.room", "attributes": {"mass_player_type": "group"}},
            {"entity_id": "tts.a", "attributes": {"friendly_name": "Ann"}},
        ]
        data = await (await self.client.get("/api/speech/options")).json()
        self.assertTrue(data["available"])
        self.assertEqual([v["name"] for v in data["tts_entities"]], ["Ann", "Zed"])
        self.assertEqual([p["entity_id"] for p in data["media_players"]],
                         ["media_player.room", "media_player.ma", "media_player.tv"])
        self.assertTrue(data["media_players"][0]["is_group"])
        self.assertEqual(self.headers, ["Bearer test"])
        for status in (401, 403, 500):
            self.states_status = status
            failed = await (await self.client.get("/api/speech/options")).json()
            self.assertFalse(failed["available"])
            self.assertIn(str(status), failed["error"])
            self.assertEqual(failed["media_players"], [])
        self.states_status = 200
        self.states = {"error": "wrong shape"}
        failed = await (await self.client.get("/api/speech/options")).json()
        self.assertFalse(failed["available"])
        self.assertIn("error", failed)

    async def test_no_supervisor_still_allows_headless_speech_control(self):
        with patch("govee_h6870.bridges.ha_speech._supervisor", return_value=None):
            info = await (await self.client.get("/api/info")).json()
            options = await (await self.client.get("/api/speech/options")).json()
            self.assertFalse(info["ha_speech_available"])
            self.assertFalse(options["available"])
            self.assertNotIn("error", options)
            response = await self.client.post("/api/speech/say", json=self.payload)
            self.assertEqual(response.status, 503)
            target = self.app[KEY_RUNTIME].devices["desk"]
            self.assertFalse((await target.snapshot())["speech_active"])
            self.assertEqual((await self.client.post("/api/devices/desk/speech/arm")).status, 200)
            self.assertFalse(self.calls)

    async def test_shared_session_and_preferences_round_trip_without_message_or_volume(self):
        bridge = self.app[KEY_HA_SPEECH]
        session = bridge._session
        request = dict(self.payload, announcement_volume="45", use_pre_announce=True, mood="santa")
        response = await self.client.post("/api/speech/say", json=request)
        self.assertEqual((await response.json())["method"], "music_assistant.play_announcement")
        self.assertEqual(self.payloads, [
            {"engine_id": "tts.test", "message": "Hi"},
            {"entity_id": "media_player.hall", "url": "/test.mp3", "use_pre_announce": True, "announce_volume": 45},
        ])
        prefs = json.loads((self.directory / "speech_prefs.json").read_text())
        self.assertEqual(prefs, {k: v for k, v in request.items() if k not in ("message", "announcement_volume")})
        options = await (await self.client.get("/api/speech/options")).json()
        self.assertEqual(options["prefs"], prefs)
        with patch.dict("os.environ", {"SUPERVISOR_TOKEN": "rotated"}):
            second = await self.client.post("/api/speech/say", json={"message": "Again"})
        self.assertEqual((await second.json())["mood"], "santa")
        self.assertNotIn("announce_volume", self.payloads[-1])
        self.assertEqual(self.headers, ["Bearer test"] * 3 + ["Bearer rotated"] * 2)
        self.assertIs(bridge._session, session)
        await self.client.close()
        self.assertTrue(session.closed)

    async def test_preference_io_runs_off_loop_and_write_failure_does_not_prevent_playback(self):
        bridge = self.app[KEY_HA_SPEECH]
        read = bridge._settings
        loop_thread = threading.get_ident()
        threads = []

        def settings():
            threads.append(threading.get_ident())
            return read()

        def write(*args):
            threads.append(threading.get_ident())
            raise OSError("read-only directory")

        with (
            patch.object(bridge, "_settings", settings),
            patch("govee_h6870.bridges.ha_speech.atomic_write_json", write),
            self.assertLogs("govee_h6870.bridges.ha_speech", "WARNING"),
        ):
            response = await self.client.post("/api/speech/say", json=self.payload)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(threads), 2)
        self.assertNotIn(loop_thread, threads)

    async def test_replacement_during_announcement_preparation_cannot_receive_speech(self):
        runtime = self.app[KEY_RUNTIME]
        bridge = self.app[KEY_HA_SPEECH]
        prepare = bridge.prepare

        async def replace(body):
            await runtime.devices["desk"].remove()
            await runtime.add_device(self.device)
            return await prepare(body)

        with patch.object(bridge, "prepare", replace):
            result = await self.client.post("/api/speech/say", json=dict(self.payload, target_id="desk"))
        self.assertEqual(result.status, 404)
        self.assertFalse(self.calls)
        self.assertFalse((await runtime.devices["desk"].snapshot())["speech_active"])

    async def test_ambiguous_playback_timeout_does_not_repeat_the_message(self):
        bridge = self.app[KEY_HA_SPEECH]
        post = bridge._session.post

        def lose_response(url, **kwargs):
            if url.endswith("/play_announcement"):
                raise TimeoutError("private upstream details")
            return post(url, **kwargs)

        with patch.object(bridge._session, "post", side_effect=lose_response) as send:
            response = await self.client.post("/api/speech/say", json=self.payload)
        self.assertEqual(response.status, 502)
        self.assertNotIn("private upstream details", await response.text())
        self.assertEqual(send.call_count, 2)
        self.assertFalse((await self.app[KEY_RUNTIME].devices["desk"].snapshot())["speech_active"])

    async def test_empty_inventory_still_supports_audio_only_playback(self):
        await self.app[KEY_RUNTIME].devices["desk"].remove()
        response = await self.client.post("/api/speech/say", json=self.payload)
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["method"], "music_assistant.play_announcement")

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
        self.assertNotIn("private upstream details", await response.text())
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
