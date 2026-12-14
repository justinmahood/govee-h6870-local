"""HTTP, WebSocket and browser components for the local lighting server."""

from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import __version__ as VERSION

# Follow the package link in a strict editable install. The asset reader
# still rejects individual symlinks inside the real static directory.
STATIC_DIR = Path(__file__).resolve().with_name("static")

if TYPE_CHECKING:
    from .app import (
        KEY_CONFIG, KEY_DDP_RX, KEY_HA_SPEECH, KEY_MANAGER, KEY_OPTIONS, KEY_RUNTIME, KEY_SENDSPIN, KEY_WLED,
        create_app, load_options, main, runtime_errors,
    )

__all__ = [
    "KEY_CONFIG", "KEY_DDP_RX", "KEY_HA_SPEECH", "KEY_MANAGER", "KEY_OPTIONS", "KEY_RUNTIME", "KEY_SENDSPIN",
    "KEY_WLED", "STATIC_DIR", "VERSION", "create_app", "load_options", "main", "runtime_errors",
]


def __getattr__(name: str) -> Any:
    """Keep the UI usable without importing the application and its bridges."""
    if name in __all__:
        from . import app

        value = getattr(app, name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
