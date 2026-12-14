"""Compatibility imports and single-strand defaults for existing H6870 clients."""

from ..rendering import PALETTES, RGB, Point3D, geometry
from ..rendering.geometry import compose_unified_points, normalize_yaw_deg, rotate_points_z
from ..rendering.spatial import (
    STREAM_EFFECTS,
    EffectBuilder,
    EffectRenderer,
    clamp8,
    compute_face_frame,
    density_scale,
    export_xlights_xml as _export_xlights_xml,
    lerp_palette,
    render_3d_face,
    scale_rgb,
)
from ..protocol import LED_COUNT, RAZER_COUNT, razer_index_to_physical_250
from .calibration import triangulate_captures

__all__ = [
    "LED_COUNT", "PALETTES", "RAZER_COUNT", "RGB", "STREAM_EFFECTS", "EffectBuilder", "EffectRenderer", "Point3D",
    "clamp8", "compose_unified_points", "compute_face_frame", "density_scale", "export_xlights_xml",
    "generate_cone_spiral", "geometry", "lerp_palette", "normalize_yaw_deg", "razer_index_to_physical_250",
    "render_3d_face", "rotate_points_z", "scale_rgb", "triangulate_captures",
]


def generate_cone_spiral(
    count: int = LED_COUNT,
    turns: float = 11.0,
    top_down: bool = False,
    clockwise: bool = True,
) -> list[Point3D]:
    """Compatibility entry point with the original single-strand default."""
    return geometry.generate_cone_spiral(count, turns, top_down, clockwise)


def export_xlights_xml(points: list[Point3D], name: str = "Govee H6870 Tree 3D", grid_xy: int = 40, grid_z: int = 60) -> str:
    return _export_xlights_xml(points, name, grid_xy, grid_z)
