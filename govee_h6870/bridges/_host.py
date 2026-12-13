"""Adapt the public runtime and standalone manager constructors for bridge hosts."""

from collections.abc import Callable
from typing import Any

from ._bindings import DeviceManager, EngineRuntime


def status_publisher(host: EngineRuntime | DeviceManager, name: str) -> Callable[[dict[str, Any]], None]:
    """Keep the legacy event envelope for standalone managers."""
    if isinstance(host, EngineRuntime):
        return lambda status: host.publish_bridge_status(name, status)
    return lambda status: host.broadcast(f"{name}_status", {name: status})
