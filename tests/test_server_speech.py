"""Speech HTTP contracts against virtual targets and a loopback announcement service."""

import asyncio
import json
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer, make_mocked_request

from govee_h6870.engine import EngineConfig, RuntimeTarget
from govee_h6870.server import KEY_HA_SPEECH, KEY_RUNTIME, create_app
from govee_h6870.server.app import _arm_announcement, _delayed_disarm


class TestSpeechHTTP(AioHTTPTestCase):
    async def get_application(self):
        self.calls = []
        self.payloads = []
        self.headers = []
        self.states = []
        self.states_status = 200
        self.pause_path = "/api/tts_get_url"
        self.started, self.resume = asyncio.Event(), asyncio.Event()
        self.resume.set()
        self.url_status = self.ma_status = self.tts_status = 200
        self.drop_playback = False

        async def service(request):
            self.calls.append(request.path)
            self.headers.append(request.headers.get("Authorization"))
            if request.path == "/api/states":
                return web.json_response(self.states, status=self.states_status)
            self.payloads.append(await request.json())
            if request.path == self.pause_path:
                self.started.set()
                await self.resume.wait()
            if request.path == "/api/tts_get_url":
                return web.json_response({"url": "/test.mp3"}, status=self.url_status)
            if request.path == "/api/services/music_assistant/play_announcement":
                if self.drop_playback:
                    # The service received the POST, then the connection was lost.
                    request.transport.close()
                if self.ma_status == 302:
                    raise web.HTTPFound("/api/states")
                return web.json_response({"debug": "private upstream details"}, status=self.ma_status)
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

    async def test_url_lookup_errors_only_fall_back_when_service_is_missing_or_rejected(self):
        for status in (400, 404, 403, 503):
            self.calls.clear()
            self.url_status = status
            response = await self.client.post("/api/speech/say", json=self.payload)
            if status in (400, 404):
                self.assertEqual(response.status, 200)
                self.assertEqual(self.calls, ["/api/tts_get_url", "/api/services/tts/speak"])
            else:
                self.assertEqual(response.status, 502)
                self.assertEqual(self.calls, ["/api/tts_get_url"])

    async def test_rejected_music_service_falls_back_once(self):
        self.ma_status = 400
        response = await self.client.post("/api/speech/say", json=self.payload)
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["method"], "tts.speak")
        self.assertEqual(self.calls, [
            "/api/tts_get_url", "/api/services/music_assistant/play_announcement", "/api/services/tts/speak",
        ])

    async def test_failed_playback_never_follows_redirect_or_replays_an_uncertain_post(self):
        for status in (302, 401, 403, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.calls.clear()
                self.ma_status = status
                response = await self.client.post("/api/speech/say", json=self.payload)
                self.assertEqual(response.status, 502)
                self.assertNotIn("private upstream details", await response.text())
                self.assertEqual(self.calls, ["/api/tts_get_url", "/api/services/music_assistant/play_announcement"])
                self.assertFalse((await self.app[KEY_RUNTIME].devices["desk"].snapshot())["speech_active"])

    async def test_connection_dropped_after_post_does_not_trigger_fallback(self):
        self.drop_playback = True
        response = await self.client.post("/api/speech/say", json=self.payload)
        self.assertEqual(response.status, 502)
        self.assertEqual(self.calls, ["/api/tts_get_url", "/api/services/music_assistant/play_announcement"])
        self.assertFalse((await self.app[KEY_RUNTIME].devices["desk"].snapshot())["speech_active"])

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
            result = await self.client.post("/api/speech/say", json=dict(self.payload, target_id="device:desk"))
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

    async def test_device_and_display_share_token_and_response_contract(self):
        runtime = self.app[KEY_RUNTIME]
        display = await runtime.assemble_display(name="Room", member_ids=["desk"])
        for target in (runtime.devices["desk"], display):
            kind = "display"
            url = f"/api/displays/{target.display_id}/live/speech/arm"
            first = await (await self.client.post(url)).json()
            self.assertEqual(set(first), {kind, "moods", "token"})
            self.assertIn("santa", first["moods"])
            self.assertEqual(first[kind]["speech_mood"], "cheerful")
            second = await (await self.client.post(url, json={"mood": "santa", "ttl_s": "20"})).json()
            self.assertTrue(second["token"])
            self.assertNotEqual(first["token"], second["token"])
            self.assertEqual(second[kind]["id"], target.display_id)
            self.assertEqual(second[kind]["speech_mood"], (await target.snapshot())["speech_mood"])
            stale = await self.client.post(url, json={"disarm": True, "token": first["token"]})
            self.assertEqual((await stale.json())[kind]["speech_mood"], "santa")
            cleared = await self.client.post(url, json={"disarm": True, "token": second["token"]})
            result = await cleared.json()
            self.assertIsNone(result["token"])
            self.assertFalse(result[kind]["speech_active"])

    async def test_bad_input_missing_target_and_shutdown(self):
        url = "/api/devices/desk/speech/arm"
        for body in (
            {"ttl_s": 10**400}, {"ttl_s": "nan"}, {"ttl_s": "soon"}, {"ttl_s": True}, {"disarm": "false"},
            {"disarm": True, "token": 42}, {"mood": False}, [],
        ):
            self.assertEqual((await self.client.post(url, json=body)).status, 400)
        for invalid in (False, 0, []):
            response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id=invalid))
            self.assertEqual(response.status, 400)
        self.assertEqual((await self.client.post("/api/displays/display:missing/live/speech/arm")).status, 404)
        for missing in ("missing", "display:missing", "device:missing"):
            response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id=missing))
            self.assertEqual(response.status, 404)
        self.assertFalse((await self.app[KEY_RUNTIME].devices["desk"].snapshot())["speech_active"])
        await self.app[KEY_RUNTIME].stop()
        self.assertEqual((await self.client.post(url)).status, 503)
        self.assertEqual((await self.client.post("/api/speech/say", json=self.payload)).status, 503)
        self.assertFalse(self.calls)

    async def test_null_options_and_unconditional_disarm(self):
        url = "/api/devices/desk/speech/arm"
        response = await self.client.post(url, json={"mood": None, "ttl_s": None})
        self.assertEqual((await response.json())["device"]["speech_mood"], "cheerful")
        response = await self.client.post(url, json={"disarm": True})
        self.assertFalse((await response.json())["device"]["speech_active"])
        self.ma_status = 404
        response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id=None, mood="sleepy"))
        self.assertEqual(response.status, 200)
        self.assertEqual((await self.app[KEY_RUNTIME].devices["desk"].snapshot())["speech_mood"], "sleepy")

    async def test_arm_io_error_logs_target_and_returns_generic_error(self):
        with (
            patch.object(RuntimeTarget, "arm_speech", side_effect=OSError("offline")),
            self.assertLogs("wavefront.server", "WARNING") as logged,
        ):
            result = await self.client.post("/api/devices/desk/speech/arm")
        self.assertEqual(result.status, 502)
        self.assertEqual(await result.json(), {"error": "Speech command failed"})
        self.assertIn("device desk", logged.output[0])

    async def test_empty_inventory_still_supports_audio_only_playback(self):
        await self.app[KEY_RUNTIME].devices["desk"].remove()
        response = await self.client.post("/api/speech/say", json=self.payload)
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["method"], "music_assistant.play_announcement")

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
        display = await runtime.assemble_display(name="Room", member_ids=["desk"])
        self.resume.clear()
        released = asyncio.Event()
        disarm = RuntimeTarget.disarm_speech

        async def observe(target, *, token):
            result = await disarm(target, token=token)
            released.set()
            return result

        with (
            patch("govee_h6870.server.app._ANNOUNCEMENT_TAIL", 0),
            patch.object(RuntimeTarget, "disarm_speech", observe),
        ):
            request = asyncio.create_task(self.client.post("/api/speech/say", json=self.payload))
            try:
                await asyncio.wait_for(self.started.wait(), 2)
                self.assertTrue((await display.snapshot())["speech_active"])
                await display.arm_speech("sleepy")
            finally:
                self.resume.set()
            self.assertEqual((await request).status, 200)
            await asyncio.wait_for(released.wait(), 2)
        self.assertEqual((await display.snapshot())["speech_mood"], "sleepy")

    async def test_tts_fallback_keeps_override_and_playback_failure_releases_it(self):
        runtime = self.app[KEY_RUNTIME]
        display = await runtime.assemble_display(name="Room", member_ids=["desk"])
        self.ma_status = 404
        stale = await self.client.post("/api/speech/say", json=dict(self.payload, target_id=display.id))
        self.assertEqual(stale.status, 404)
        response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id=display.display_id))
        self.assertEqual((await response.json())["method"], "tts.speak")
        self.assertTrue((await display.snapshot())["speech_active"])
        await display.disarm_speech()
        response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id="device:desk"))
        self.assertEqual((await response.json())["method"], "tts.speak")
        self.assertTrue((await runtime.devices["desk"].snapshot())["speech_active"])
        self.assertFalse((await display.snapshot())["speech_active"])
        self.tts_status = 500
        response = await self.client.post("/api/speech/say", json=dict(self.payload, target_id="device:desk"))
        self.assertEqual(response.status, 502)
        self.assertNotIn("private upstream details", await response.text())
        self.assertFalse((await runtime.devices["desk"].snapshot())["speech_active"])

    async def test_cancelling_http_handler_mid_playback_releases_speech_before_propagating(self):
        target = self.app[KEY_RUNTIME].devices["desk"]
        for path in ("/api/tts_get_url", "/api/services/music_assistant/play_announcement"):
            self.pause_path = path
            self.started.clear()
            self.resume.clear()
            # Own the request task so we can assert cancellation propagates.
            # The handler still makes real HTTP requests to the blocked service.
            request = make_mocked_request("POST", "/api/speech/say", app=self.app)
            route = await self.app.router.resolve(request)
            with patch("govee_h6870.server.app._json_object", return_value=self.payload):
                caller = asyncio.create_task(route.handler(request))
                try:
                    await asyncio.wait_for(self.started.wait(), 2)
                    self.assertTrue((await target.snapshot())["speech_active"])
                    caller.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(caller, 2)
                    self.assertFalse((await target.snapshot())["speech_active"])
                finally:
                    self.resume.set()

    async def test_removal_during_playback_does_not_disarm_replacement(self):
        runtime = self.app[KEY_RUNTIME]
        self.resume.clear()
        self.ma_status, self.tts_status = 404, 500
        request = asyncio.create_task(self.client.post("/api/speech/say", json=self.payload))
        try:
            await asyncio.wait_for(self.started.wait(), 2)
            await runtime.devices["desk"].remove()
            replacement = await runtime.add_device(self.device)
            await replacement.arm_speech("sleepy")
        finally:
            self.resume.set()
        self.assertEqual((await request).status, 502)
        self.assertEqual((await replacement.snapshot())["speech_mood"], "sleepy")

    async def test_shutdown_before_first_tail_step_still_releases_its_token(self):
        target = self.app[KEY_RUNTIME].devices["desk"]
        token = (await target.arm_speech())["token"]
        stopping = asyncio.Event()
        with patch("govee_h6870.server.app._ANNOUNCEMENT_TAIL", 60):
            tail = asyncio.create_task(_delayed_disarm(target, token, stopping))
            stopping.set()
            await asyncio.wait_for(tail, 2)
        self.assertFalse((await target.snapshot())["speech_active"])

    async def test_server_cleanup_drains_the_tail_before_closing_the_runtime(self):
        target = self.app[KEY_RUNTIME].devices["desk"]
        observed = []
        disarm = RuntimeTarget.disarm_speech

        async def observe(handle, *, token):
            result = await disarm(handle, token=token)
            observed.append((handle.id, result["speech_active"]))
            return result

        with (
            patch("govee_h6870.server.app._ANNOUNCEMENT_TAIL", 60),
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
