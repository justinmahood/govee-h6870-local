"""Compare a 2D sweep and a 3D ripple on four lights, without hardware."""

import math
from importlib.util import find_spec

if find_spec("govee_h6870") is None:
    from govee_h6870_rendering.spatial import lerp_palette
else:
    from govee_h6870.rendering.spatial import lerp_palette


def diagonal(points, get_speed, get_pal):
    """Project onto an upright wall. Lights at different depths line up."""
    offsets = [x + z - 0.5 for x, _y, z in points]
    return _moving_bands(offsets, get_speed, get_pal)


def ripple(points, get_speed, get_pal):
    """Send color out in spherical shells from the middle of the layout."""
    offsets = [math.dist(point, (0, 0, 0.5)) for point in points]
    return _moving_bands(offsets, get_speed, get_pal)


def _moving_bands(offsets, get_speed, get_pal):
    phase = previous = 0.0

    def render(t):
        nonlocal phase, previous
        # Integrate the speed over each interval so a slider change keeps the current phase.
        phase = (phase + (t - previous) * get_speed() / 100) % 1.0
        previous = t
        palette = get_pal()
        return [lerp_palette(palette, offset - phase) for offset in offsets]

    return render


if __name__ == "__main__":
    # Center, half a unit to the right, half a unit up, half a unit forward.
    points = [(0, 0, 0.5), (0.5, 0, 0.5), (0, 0, 1), (0, 0.5, 0.5)]
    blue, orange = (0, 80, 255), (255, 120, 0)
    for build, expected in (
        (diagonal, [blue, orange, orange, blue]),
        (ripple, [blue, orange, orange, orange]),
    ):
        render = build(points, lambda: 50, lambda: [blue, orange])
        frame = render(0.0)
        assert frame == expected
        assert render(1.0)[0] == orange
        print(f"{build.__name__}: {frame}")
