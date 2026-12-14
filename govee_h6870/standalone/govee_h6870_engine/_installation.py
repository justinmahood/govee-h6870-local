"""Only the standalone engine can be installed without the LAN library."""

from importlib.util import find_spec

# Probe the top-level package only. Errors inside an installed control
# library must propagate instead of silently disabling configured devices.
CONTROL_AVAILABLE = find_spec("govee_h6870_control") is not None
