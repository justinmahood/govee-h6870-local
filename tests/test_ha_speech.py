"""Home Assistant speech configuration and validation without a running server."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from govee_h6870.bridges import ha_speech


class TestSpeechSettings(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = self.enterContext(patch.dict("os.environ", {
            "SUPERVISOR_TOKEN": "test", "HASSIO_TOKEN": "", "H6870_HA_API_URL": "",
        }))
        self.enterContext(patch.object(ha_speech, "_S6_ENV", directory))
        self.bridge = ha_speech.HomeAssistantSpeech(directory)
        self.prefs = directory / "speech_prefs.json"
        self.body = {"message": "Hi", "media_player_entity_id": "media_player.desk", "tts_entity_id": "tts.voice"}

    def test_blank_values_use_legacy_token_then_s6_files_and_the_default_api(self):
        self.env.update(SUPERVISOR_TOKEN="   ", HASSIO_TOKEN=" legacy ")
        api = ha_speech._supervisor()
        self.assertEqual(api.base, "http://supervisor/core/api")
        self.assertEqual(api.headers["Authorization"], "Bearer legacy")
        self.assertNotIn("legacy", repr(api))
        self.env.update(HASSIO_TOKEN="", H6870_HA_API_URL=" http://localhost/api/ ")
        self.assertIsNone(ha_speech._supervisor())
        (ha_speech._S6_ENV / "HASSIO_TOKEN").write_text("fallback\n")
        (ha_speech._S6_ENV / "SUPERVISOR_TOKEN").write_text("  ")
        self.assertEqual(ha_speech._supervisor().headers["Authorization"], "Bearer fallback")
        (ha_speech._S6_ENV / "SUPERVISOR_TOKEN").write_text("primary\n")
        api = ha_speech._supervisor()
        self.assertEqual(api.headers["Authorization"], "Bearer primary")
        self.assertEqual(api.base, "http://localhost/api")
        self.env["WAVEFRONT_HA_API_URL"] = "http://localhost:8123/api/"
        self.assertEqual(ha_speech._supervisor().base, "http://localhost:8123/api")

    async def test_chime_distinguishes_explicit_false_from_missing_and_null(self):
        self.prefs.write_text(json.dumps({"use_pre_announce": True}))
        self.assertTrue((await self.bridge.prepare(self.body)).use_pre_announce)
        for value, expected in ((None, True), (False, False), ("false", False), (" True ", True)):
            announcement = await self.bridge.prepare(dict(self.body, use_pre_announce=value))
            self.assertIs(announcement.use_pre_announce, expected)
        for value in (1, [], "maybe"):
            with self.assertRaisesRegex(ValueError, "use_pre_announce"):
                await self.bridge.prepare(dict(self.body, use_pre_announce=value))

    async def test_corrupt_or_mistyped_preferences_do_not_override_defaults(self):
        for raw in ('{', '[]', '{"use_pre_announce": "false", "mood": 42, "message": "private"}'):
            self.prefs.write_text(raw)
            self.assertEqual(self.bridge._settings()[1], {})
            announcement = await self.bridge.prepare(self.body)
            self.assertEqual(announcement.mood, "cheerful")
            self.assertFalse(announcement.use_pre_announce)
            with self.assertRaisesRegex(ValueError, "speaker"):
                await self.bridge.prepare({"message": "Hi"})

    async def test_prepare_rejects_bad_inputs_without_saving_preferences(self):
        for invalid in (
            {"message": " "}, {"message": 1}, {"message": "a" * 801},
            {"media_player_entity_id": "light.tree"}, {"tts_entity_id": "sensor.voice"},
            {"announcement_volume": False}, {"announcement_volume": 12.5}, {"announcement_volume": 101},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                await self.bridge.prepare({**self.body, **invalid})
        self.assertFalse(self.prefs.exists())
