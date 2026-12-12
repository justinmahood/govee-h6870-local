"""Physical H6870 strand layout and conversion to Razer pixel order."""

from typing import Sequence

from .colors import RGB

LED_COUNT = 250
RAZER_COUNT = 243


def razer_index_to_physical_250(idx_243: int) -> list[int]:
    """Return the physical LEDs driven by a single H6870 Razer pixel."""
    if not 0 <= idx_243 < RAZER_COUNT:
        raise ValueError(f"Expected a Razer index in 0..{RAZER_COUNT - 1}, got {idx_243}")
    if idx_243 < 4:
        return [2 * idx_243, 2 * idx_243 + 1]
    if idx_243 < 240:
        return [idx_243 + 4]
    tail = idx_243 - 240
    return [244 + 2 * tail, 244 + 2 * tail + 1]


def map_250_to_243(leds_250: Sequence[RGB]) -> list[RGB]:
    """Map a 250-LED frame onto the H6870's 243-pixel razer layout.

    Verified H6870 firmware mapping at count=243 (rem = 250 - 243 = 7):
      - Indices   0..3   -> 2 physical LEDs each (physical 0..7)
      - Indices   4..239 -> 1 physical LED each  (physical 8..243)
      - Indices 240..242 -> 2 physical LEDs each (physical 244..249)
    Paired physical LEDs are averaged so animations written for 250 LEDs stay spatially aligned.
    """
    if len(leds_250) != LED_COUNT:
        raise ValueError(f"Expected {LED_COUNT} LEDs, got {len(leds_250)}")

    def avg(a: RGB, b: RGB) -> RGB:
        return ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2, (a[2] + b[2]) // 2)

    out: list[RGB] = []
    # First 4 indices cover physical LEDs 0..7 in pairs
    for i in range(4):
        out.append(avg(leds_250[2 * i], leds_250[2 * i + 1]))
    # Middle 236 indices map 1-to-1 to physical LEDs 8..243
    out.extend(leds_250[8:244])
    # Final 3 indices cover physical LEDs 244..249 in pairs
    for i in range(3):
        out.append(avg(leds_250[244 + 2 * i], leds_250[244 + 2 * i + 1]))
    return out
