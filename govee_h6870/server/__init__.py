"""HTTP, WebSocket and browser components for the local lighting server."""

from .. import __version__ as VERSION
from .app import (
    KEY_CONFIG, KEY_DDP_RX, KEY_HA_SPEECH, KEY_MANAGER, KEY_OPTIONS, KEY_RUNTIME, KEY_SENDSPIN, KEY_WLED,
    create_app, load_options, main, runtime_errors,
)
from .ui import STATIC_DIR

__all__ = [
    "KEY_CONFIG", "KEY_DDP_RX", "KEY_HA_SPEECH", "KEY_MANAGER", "KEY_OPTIONS", "KEY_RUNTIME", "KEY_SENDSPIN",
    "KEY_WLED", "STATIC_DIR", "VERSION", "create_app", "load_options", "main", "runtime_errors",
]
