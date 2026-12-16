"""Optional Home Assistant Supervisor client for Talking Tree announcements."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
from typing import Any

import aiohttp

from .._async import drain
from ..engine import atomic_write_json
from ..engine.config import env_key
from ..rendering.audio import SPEECH_MOODS

_LOGGER = logging.getLogger(__name__)
_S6_ENV = Path("/run/s6/container_environment")
_PREFERENCES = ("media_player_entity_id", "tts_entity_id", "mood", "use_pre_announce")


class SpeechUnavailable(RuntimeError):
    """The current host has no Supervisor credentials."""


class PlaybackError(RuntimeError):
    """A playback error suitable for returning to the caller."""


@dataclass(frozen=True)
class _Supervisor:
    base: str
    token: str = field(repr=False)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


def _supervisor() -> _Supervisor | None:
    token = os.environ.get("SUPERVISOR_TOKEN", "").strip() or os.environ.get("HASSIO_TOKEN", "").strip()
    if not token:
        for name in ("SUPERVISOR_TOKEN", "HASSIO_TOKEN"):
            try:
                token = (_S6_ENV / name).read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                continue
            if token:
                break
    if not token:
        return None
    base = os.environ.get(env_key(os.environ, "HA_API_URL"), "").strip().rstrip("/") or "http://supervisor/core/api"
    return _Supervisor(base, token)


def _volume(raw: Any) -> int | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, str) or (isinstance(raw, float) and raw.is_integer()):
        try:
            raw = int(raw)
        except ValueError:
            pass
    if type(raw) is not int or not 0 <= raw <= 100:
        raise ValueError("announcement_volume must be an integer between 0 and 100")
    return raw


@dataclass(frozen=True)
class Announcement:
    """Validated playback settings, resolved before the server arms any lights."""

    message: str
    mood: str
    media_player_entity_id: str
    tts_entity_id: str
    use_pre_announce: bool
    volume: int | None
    _api: _Supervisor = field(repr=False)


@dataclass(frozen=True)
class Playback:
    method: str
    finished: bool


class HomeAssistantSpeech:
    """Share one HTTP session per host. Resolve credentials per request."""

    def __init__(self, data_dir: Path) -> None:
        self._prefs = data_dir / "speech_prefs.json"
        self._client: aiohttp.ClientSession | None = None

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        if self._client is not None:
            raise RuntimeError("Speech client is already running")
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
            self._client = session
            try:
                yield
            finally:
                self._client = None

    @property
    def _session(self) -> aiohttp.ClientSession:
        if self._client is None:
            raise RuntimeError("Speech client is not running")
        return self._client

    async def available(self) -> bool:
        return await asyncio.to_thread(_supervisor) is not None

    def _settings(self) -> tuple[_Supervisor | None, dict[str, Any]]:
        prefs = {}
        try:
            raw = json.loads(self._prefs.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in _PREFERENCES:
                    expected = bool if key == "use_pre_announce" else str
                    if isinstance(raw.get(key), expected):
                        prefs[key] = raw[key]
        except (OSError, ValueError):
            pass
        return _supervisor(), prefs

    async def options(self) -> dict[str, Any]:
        api, prefs = await asyncio.to_thread(self._settings)
        voices: list[dict[str, Any]] = []
        players: list[dict[str, Any]] = []
        result: dict[str, Any] = {
            "available": False, "tts_entities": voices, "media_players": players,
            "moods": list(SPEECH_MOODS), "prefs": prefs,
        }
        if api is None:
            return result
        try:
            async with self._session.get(
                f"{api.base}/states", headers=api.headers, timeout=aiohttp.ClientTimeout(total=6),
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    result["error"] = f"Home Assistant entity lookup failed (HTTP {response.status})."
                    return result
                states = await response.json()
                if not isinstance(states, list):
                    raise ValueError("Expected a list of entities")
        except (aiohttp.ClientError, TimeoutError, ValueError):
            result["error"] = "Could not load speakers and voices from Home Assistant."
            return result

        for state in states:
            if not isinstance(state, dict) or not isinstance(state.get("entity_id"), str):
                continue
            entity = state["entity_id"]
            attrs = state.get("attributes")
            if not isinstance(attrs, dict):
                attrs = {}
            name = str(attrs.get("friendly_name") or entity)
            if entity.startswith("tts."):
                voices.append({"entity_id": entity, "name": name})
            elif entity.startswith("media_player.") and state.get("state") != "unavailable":
                players.append({
                    "entity_id": entity, "name": name, "state": str(state.get("state", "")),
                    "is_ma": attrs.get("app_id") == "music_assistant" or "mass_player_type" in attrs,
                    "is_group": attrs.get("mass_player_type") == "group" or bool(attrs.get("group_members")),
                })

        # Music Assistant groups first, then individual MA players, then other speakers.
        players.sort(key=lambda p: (not p["is_ma"], not (p["is_ma"] and p["is_group"]), p["name"].lower()))
        voices.sort(key=lambda v: v["name"].lower())
        result["available"] = True
        return result

    async def prepare(self, body: Mapping[str, Any]) -> Announcement:
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("Message text is required")
        message = message.strip()
        if len(message) > 800:
            raise ValueError("Message must be 800 characters or fewer")
        api, prefs = await asyncio.to_thread(self._settings)
        if api is None:
            raise SpeechUnavailable(
                "Home Assistant API is unavailable (enable homeassistant_api in the app or use wavefront.speak in Home Assistant)"
            )
        mood = str(body.get("mood") or prefs.get("mood") or "cheerful").strip().lower()
        player = str(body.get("media_player_entity_id") or prefs.get("media_player_entity_id") or "").strip()
        voice = str(body.get("tts_entity_id") or prefs.get("tts_entity_id") or "").strip()
        if not player:
            raise ValueError("Select a speaker or Sync Group first")
        if not player.startswith("media_player."):
            raise ValueError("media_player_entity_id must start with media_player.")
        if not voice:
            raise ValueError("Select a Home Assistant TTS voice first")
        if not voice.startswith("tts."):
            raise ValueError("tts_entity_id must start with tts.")
        chime = body.get("use_pre_announce")
        if chime is None:
            chime = prefs.get("use_pre_announce", False)
        if isinstance(chime, str):
            chime = {"true": True, "false": False}.get(chime.strip().lower())
        if type(chime) is not bool:
            raise ValueError("use_pre_announce must be a boolean")
        return Announcement(
            message=message, mood=mood if mood in SPEECH_MOODS else "cheerful",
            media_player_entity_id=player, tts_entity_id=voice,
            use_pre_announce=chime,
            volume=_volume(body.get("announcement_volume")), _api=api,
        )

    async def play(self, announcement: Announcement) -> Playback:
        prefs = {key: getattr(announcement, key) for key in _PREFERENCES}
        try:
            await drain(asyncio.to_thread(atomic_write_json, self._prefs, prefs))
        except OSError as exc:
            _LOGGER.warning("Could not persist speech preferences: %s", exc)

        try:
            return await self._play(announcement)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            # A lost response may follow successful playback. Avoid repeating it.
            raise PlaybackError("Home Assistant announcement failed") from exc

    async def _play(self, announcement: Announcement) -> Playback:
        api = announcement._api
        timeout = aiohttp.ClientTimeout(total=15)
        url = ""
        async with self._session.post(
            f"{api.base}/tts_get_url", headers=api.headers, timeout=timeout, allow_redirects=False,
            json={"engine_id": announcement.tts_entity_id, "message": announcement.message},
        ) as response:
            if response.status == 200:
                data = await response.json()
                if isinstance(data, dict) and isinstance(data.get("url"), str):
                    url = data["url"].strip()
            elif response.status not in (400, 404):
                raise PlaybackError(f"Home Assistant TTS URL request failed (HTTP {response.status})")

        if url:
            payload: dict[str, Any] = {
                "entity_id": announcement.media_player_entity_id, "url": url,
                "use_pre_announce": announcement.use_pre_announce,
            }
            if announcement.volume is not None:
                payload["announce_volume"] = announcement.volume
            async with self._session.post(
                f"{api.base}/services/music_assistant/play_announcement", headers=api.headers,
                json=payload, timeout=aiohttp.ClientTimeout(total=95), allow_redirects=False,
            ) as response:
                if 200 <= response.status < 300:
                    return Playback("music_assistant.play_announcement", finished=True)
                # A proxy error can arrive after the speaker has played the
                # message. Only fall back for a rejected or missing service.
                if response.status not in (400, 404):
                    raise PlaybackError(f"Music Assistant announcement failed (HTTP {response.status})")

        async with self._session.post(
            f"{api.base}/services/tts/speak", headers=api.headers, timeout=timeout, allow_redirects=False,
            json={
                "entity_id": announcement.tts_entity_id,
                "media_player_entity_id": announcement.media_player_entity_id,
                "message": announcement.message,
            },
        ) as response:
            if not 200 <= response.status < 300:
                raise PlaybackError(f"Home Assistant TTS failed (HTTP {response.status})")
            return Playback("tts.speak", finished=False)
