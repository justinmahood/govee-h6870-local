"""Locate the sources that the application wheel combines at build time."""

from pathlib import Path

ENGINE = Path("packages/engine/src/govee_h6870_engine")
# Each entry pairs a shared source directory with a file present in an installed app.
SOURCES = {
    "govee_h6870": [
        (Path("packages/rendering/src"), "rendering/__init__.py"),
        (Path("packages/govee-h6870-control/src"), "protocol/__init__.py"),
        (ENGINE, "devices.py"),
    ],
    "govee_h6870.bridges": [(Path("packages/bridges/src/govee_h6870_bridges"), "_api.py")],
    "govee_h6870.engine": [(ENGINE / "engine", "_api.py")],
    "govee_h6870.effects": [(ENGINE / "effects", "calibration.py")],
}


def extend_package(paths: list[str], name: str, filename: str) -> None:
    """Support a checkout without site packages, including direct CLI use."""
    here = Path(filename).absolute().parent
    for folder, marker in SOURCES[name]:
        # Look in the installed tree before following strict editable symlinks.
        if (here / marker).is_file():
            continue
        src = Path(__file__).resolve().parents[1] / folder
        if (src / marker).is_file() and str(src) not in paths:
            paths.append(str(src))
