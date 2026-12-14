"""Only the standalone engine can be installed without the LAN library."""

from importlib.util import find_spec

# Probe the top-level package only. Errors inside an installed control
# library must propagate instead of silently disabling configured devices.
# An empty directory left behind after uninstall is a namespace package.
# It has no control implementation, even if Python already imported it.
_spec = find_spec("govee_h6870_control")
CONTROL_AVAILABLE = _spec is not None and not (
    _spec.origin is None and _spec.submodule_search_locations is not None
)
