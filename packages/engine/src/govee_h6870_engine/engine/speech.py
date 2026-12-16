"""Temporary Sendspin speech overrides shared by devices and displays."""

import math
import time
from typing import Any, TypedDict
from uuid import uuid4

from ..rendering.audio import SPEECH_MOODS


class SpeechActivation(TypedDict):
    """Detached target state and the token for this specific announcement."""

    state: dict[str, Any]
    token: str


class SpeechOverride(TypedDict):
    mood: str
    token: str
    expires_at: float
    hard_expires_at: float


def new_speech_override(mood: str, ttl_s: float) -> SpeechOverride:
    mood = str(mood or "").strip().lower()
    try:
        ttl = float(ttl_s)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Expected a finite number for ttl_s") from exc
    if isinstance(ttl_s, bool) or not math.isfinite(ttl):
        raise ValueError("Expected a finite number for ttl_s")
    deadline = time.monotonic() + max(5.0, min(120.0, ttl))
    return {
        "mood": mood if mood in SPEECH_MOODS else "cheerful",
        # An HTTP client can retain a token across removal, ID reuse or restart.
        "token": uuid4().hex,
        "expires_at": deadline,
        "hard_expires_at": deadline,
    }


def speech_mood(override: SpeechOverride | None, now: float | None = None) -> str | None:
    """Inspect without consuming expiry. The lease worker must still publish it."""
    if override is None:
        return None
    t = time.monotonic() if now is None else now
    if t > min(override["expires_at"], override["hard_expires_at"]):
        return None
    return override["mood"]
