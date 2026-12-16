"""Source locations shared by the application build and a bare checkout."""

from pathlib import Path

# Each entry is a direct child of wavefront. Its directory must match
# the child's name because checkout imports search the directory's parent.
PACKAGE_DIRS = {
    "wavefront.hue_control": "packages/hue-control/src/hue_control",
    "wavefront.protocol": "packages/govee-h6870-control/src/protocol",
    "wavefront.rendering": "packages/rendering/src/rendering",
    "wavefront.server": "apps/server/src/server",
}

# These directories provide additional modules alongside application-owned files.
_ENGINE = Path("packages/engine/src/wavefront_engine")
SHARED_MODULES = {
    "wavefront": _ENGINE,
    "wavefront.engine": _ENGINE / "engine",
    "wavefront.effects": _ENGINE / "effects",
    "wavefront.bridges": Path("packages/bridges/src/wavefront_bridges"),
}


def extend_package(paths: list[str], name: str) -> None:
    """Mirror the wheel's import order when running from the source tree."""
    # A sibling devices.py marks a complete install for all four packages.
    # Check before following strict editable symlinks back into the checkout.
    if Path(__file__).with_name("devices.py").is_file():
        return

    root = Path(__file__).resolve().parents[1]
    folders = []
    if name == "wavefront":
        # Prefer the bundled libraries over the engine's standalone adapters.
        folders.extend(Path(folder).parent for folder in PACKAGE_DIRS.values())
    folders.append(SHARED_MODULES[name])
    for folder in folders:
        source = root / folder
        if source.is_dir() and str(source) not in paths:
            paths.append(str(source))
