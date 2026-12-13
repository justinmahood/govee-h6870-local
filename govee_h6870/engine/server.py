"""Compatibility imports and launcher for the original server module."""

from ..server import (
    KEY_CONFIG, KEY_DDP_RX, KEY_HA_SPEECH, KEY_MANAGER, KEY_OPTIONS, KEY_RUNTIME, KEY_SENDSPIN, KEY_WLED,
    STATIC_DIR, VERSION, create_app, load_options, main, runtime_errors,
)

__all__ = [
    "KEY_CONFIG", "KEY_DDP_RX", "KEY_HA_SPEECH", "KEY_MANAGER", "KEY_OPTIONS", "KEY_RUNTIME", "KEY_SENDSPIN",
    "KEY_WLED", "STATIC_DIR", "VERSION", "create_app", "load_options", "main", "runtime_errors",
]


if __name__ == "__main__":
    main()
