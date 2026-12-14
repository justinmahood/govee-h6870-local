"""Interpret saved maps and count-only scan requests that predate layout metadata."""

from .devices import CalibrationLayout, DeviceCapabilities

# The original map format always paired the first eight and last six LEDs.
# Keep this file format fixed even when installed without the LAN driver.
# A parity test checks every address against the control library.
LEGACY_LAYOUT = CalibrationLayout(250, (
    (0, 1), (2, 3), (4, 5), (6, 7),
    *((i,) for i in range(8, 244)),
    (244, 245), (246, 247), (248, 249),
))
LEGACY_SKU = "H6870"


def calibration_layout_for(capabilities: DeviceCapabilities) -> CalibrationLayout | None:
    """An explicit layout takes precedence, even if it has the legacy counts."""
    if capabilities.calibration_layout is not None:
        return capabilities.calibration_layout
    if (capabilities.pixel_count == LEGACY_LAYOUT.pixel_count
            and capabilities.calibration_pixel_count == LEGACY_LAYOUT.address_count):
        return LEGACY_LAYOUT
    return None
