"""Built-in RGB palettes for scenes and visual effects."""

from types import MappingProxyType

RGB = tuple[int, int, int]

# Keep both names and colors read-only across independent installations.
PALETTES: MappingProxyType[str, tuple[RGB, ...]] = MappingProxyType({
    "Default": (),
    "Christmas Classic": ((255, 16, 10), (10, 220, 35), (255, 175, 25), (255, 235, 190)),
    "Candy Cane": ((255, 10, 10), (255, 235, 210)),
    "Warm Starlight": ((255, 165, 35), (255, 210, 90), (255, 120, 20), (255, 240, 185)),
    "Winter Ice": ((80, 180, 255), (20, 90, 255), (225, 245, 255), (140, 80, 255)),
    "Aurora": ((0, 255, 120), (0, 190, 255), (120, 50, 255), (255, 40, 180)),
    "Cyberpunk": ((255, 0, 140), (0, 220, 255), (130, 0, 255), (255, 210, 0)),
    "Cozy Fireplace": ((255, 35, 0), (255, 110, 0), (255, 185, 30), (180, 15, 0)),
})
