"""Adapt the public runtime and standalone manager constructors for bridge hosts."""

from collections.abc import Callable
from typing import Any, cast

from ._bindings import DeviceManager, EngineRuntime

# Keep the historical WLED and DDP advertisement until a real target supplies a size.
EMPTY_INVENTORY_PIXELS = 250


def resolve_runtime(host: EngineRuntime | DeviceManager, owner: str) -> EngineRuntime | None:
    """Only a local standalone manager can bypass the runtime input reservations."""
    if isinstance(host, EngineRuntime):
        return host
    if isinstance(host, DeviceManager):
        return None
    raise TypeError(f"Use EngineRuntime or DeviceManager from the same installation as {owner}")


def status_publisher(host: EngineRuntime | DeviceManager, name: str) -> Callable[[dict[str, Any]], None]:
    """Keep the legacy event envelope for standalone managers."""
    runtime = resolve_runtime(host, "status_publisher")
    if runtime is not None:
        return lambda status: runtime.publish_bridge_status(name, status)
    manager = cast(DeviceManager, host)
    return lambda status: manager.broadcast(f"{name}_status", {name: status})
