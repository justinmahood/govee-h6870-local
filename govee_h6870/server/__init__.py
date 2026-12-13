"""HTTP, WebSocket and browser components for the local lighting server."""

from typing import TYPE_CHECKING, Any

from .. import __version__ as VERSION

if TYPE_CHECKING:
    from .app import (
        KEY_CONFIG, KEY_DDP_RX, KEY_HA_SPEECH, KEY_MANAGER, KEY_OPTIONS, KEY_RUNTIME, KEY_SENDSPIN, KEY_WLED,
        create_app, load_options, main, runtime_errors,
    )
    from .ui import STATIC_DIR

__all__ = [
    "KEY_CONFIG", "KEY_DDP_RX", "KEY_HA_SPEECH", "KEY_MANAGER", "KEY_OPTIONS", "KEY_RUNTIME", "KEY_SENDSPIN",
    "KEY_WLED", "STATIC_DIR", "VERSION", "create_app", "load_options", "main", "runtime_errors",
]


def __getattr__(name: str) -> Any:
    """Keep the UI usable without importing the application and its bridges."""
    if name == "STATIC_DIR":
        from .ui import STATIC_DIR as value
    elif name in __all__:
        from . import app

        value = getattr(app, name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
