"""Register upright display models against a shared camera reconstruction."""

from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import median

from ..rendering import Point3D
from ..rendering.geometry import SpaceTransform
from .fixtures import measure_channels


@dataclass(frozen=True, slots=True)
class Model:
    """Local points centered at the bottom of the display, keyed by optical code."""

    samples: dict[int, Point3D]
    height: float


@dataclass(frozen=True, slots=True)
class Fit:
    origin: Point3D
    yaw: float
    width_scale: float
    height_scale: float
    mirror: bool
    errors: tuple[float, ...]


def _fit(pairs: list[tuple[Point3D, Point3D]], mirror: bool) -> Fit:
    """Least squares rotation and uniform scale in XY, independent scale in Z."""
    local, world = zip(*pairs)
    x0, y0, z0 = (sum(axis) / len(local) for axis in zip(*local))
    u0, v0, w0 = (sum(axis) / len(world) for axis in zip(*world))
    sign = -1 if mirror else 1
    a = b = c = planar = vertical = 0.
    for (x, y, z), (u, v, w) in pairs:
        x, y, z = x - x0, sign * (y - y0), z - z0
        a += x * (u - u0) + y * (v - v0)
        b += x * (v - v0) - y * (u - u0)
        c += z * (w - w0)
        planar += x*x + y*y
        vertical += z*z
    if planar < 1e-8:
        raise ValueError("Scan the display layout first. The visible lights share one position.")
    a, b = a / planar, b / planar
    width = math.hypot(a, b)
    height = c / vertical if vertical > .01 * planar else width
    dx, dy, dz = u0 - a*x0 + b*sign*y0, v0 - b*x0 - a*sign*y0, w0 - height*z0
    errors = tuple(math.dist((dx + a*x - b*sign*y, dy + b*x + a*sign*y, dz + height*z), point)
                   for (x, y, z), point in pairs)
    return Fit((dx, dy, dz), math.degrees(math.atan2(b, a)), width, height, mirror, errors)


def _register(model: Model, measured: dict[int, Point3D]) -> Fit:
    pairs = [(local, measured[i]) for i, local in model.samples.items() if i in measured]
    if len(model.samples) == 1:
        if not pairs:
            raise ValueError("Show each single-light display in overlapping views")
        return Fit(pairs[0][1], 0, 1, 1, False, (0.,))
    if len(pairs) < 4:
        raise ValueError("Show at least four lights from each display in overlapping views")
    normal, reflected = _fit(pairs, False), _fit(pairs, True)
    # On a symmetric display the wrong handedness can have zero XY scale.
    # Reject degenerate scales only after comparing both fits.
    fit = reflected if median(reflected.errors) < .8 * median(normal.errors) else normal
    # A few wrong IDs or poorly constrained tree points should not move the model.
    cutoff = max(.002, 2.5 * median(fit.errors))
    kept = [pair for pair, err in zip(pairs, fit.errors) if err <= cutoff]
    if len(kept) >= max(4, .7 * len(pairs)):
        fit = _fit(kept, fit.mirror)
        pairs = kept
    if min(fit.width_scale, fit.height_scale) <= 1e-6:
        raise ValueError("Check that the display is upright and visible")
    span = math.hypot(*(max(axis) - min(axis) for axis in zip(*(v for _, v in pairs))))
    if span <= 1e-6 or median(fit.errors) > .12 * span or max(fit.errors) > .4 * span:
        raise ValueError("The observed lights do not match the display layout. Check its local scan.")
    return fit


def register_displays(
    frames: list[dict], models: dict[str, Model], reference: str, height_m: float, *, fast_preview: bool = False,
) -> dict:
    """Use a measured vertical span to scale the shared view. Preserve every local model."""
    if (type(height_m) not in (int, float) or not .01 <= height_m <= 1000 or
            reference not in models or models[reference].height <= 1e-6):
        raise ValueError("Choose a reference display and enter its measured light height in meters")
    cloud = measure_channels(
        frames, sum(len(model.samples) for model in models.values()),
        fast_preview=fast_preview, canonical_front=False,
    )
    points = {r["index"]: tuple(r["point"]) for r in cloud["channels"] if r["point"] is not None}
    anchor = models[reference]
    seen = [p[2] for i, p in anchor.samples.items() if i in points]
    if not seen or max(seen) - min(seen) < .4 * anchor.height:
        raise ValueError("Show more of the reference display from top to bottom")
    fits = {key: _register(model, points) for key, model in models.items()}
    origin = fits[reference].origin
    meters = height_m / (anchor.height * fits[reference].height_scale)
    placements, quality = {}, {}
    for key, fit in fits.items():
        position = [round((v - base) * meters, 5) for v, base in zip(fit.origin, origin)]
        size = [round(fit.width_scale * meters, 5)] * 2 + [round(fit.height_scale * meters, 5)]
        if len(models[key].samples) == 1:
            size = [1., 1., 1.]
        placement = dict(position=position, scale=size, rotation=[0, 0, round(fit.yaw, 5)])
        if fit.mirror:
            placement["mirror_depth"] = True
        SpaceTransform(**placement).place(list(models[key].samples.values()))
        placements[key] = placement
        quality[key] = {"matched": len(fit.errors), "median_error_m": round(median(fit.errors) * meters, 4)}
    return {"placements": placements, "quality": quality, "stats": cloud["stats"],
            "captures_used": cloud["captures_used"]}
