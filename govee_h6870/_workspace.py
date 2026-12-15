"""Source locations shared by the application build and a bare checkout."""

from pathlib import Path

# Each entry is a direct child of govee_h6870. Its directory must match
# the child's name because checkout imports search the directory's parent.
PACKAGE_DIRS = {
    "govee_h6870.hue_control": "packages/hue-control/src/hue_control",
    "govee_h6870.protocol": "packages/govee-h6870-control/src/protocol",
    "govee_h6870.rendering": "packages/rendering/src/rendering",
    "govee_h6870.server": "apps/server/src/server",
}

# These directories provide additional modules alongside application-owned files.
_ENGINE = Path("packages/engine/src/govee_h6870_engine")
SHARED_MODULES = {
    "govee_h6870": _ENGINE,
    "govee_h6870.engine": _ENGINE / "engine",
    "govee_h6870.effects": _ENGINE / "effects",
    "govee_h6870.bridges": Path("packages/bridges/src/govee_h6870_bridges"),
}


def extend_package(paths: list[str], name: str) -> None:
    """Mirror the wheel's import order when running from the source tree."""
    # A sibling devices.py marks a complete install for all four packages.
    # Check before following strict editable symlinks back into the checkout.
    if Path(__file__).with_name("devices.py").is_file():
        return

    root = Path(__file__).resolve().parents[1]
    folders = []
    if name == "govee_h6870":
        # Prefer the bundled libraries over the engine's standalone adapters.
        folders.extend(Path(folder).parent for folder in PACKAGE_DIRS.values())
    folders.append(SHARED_MODULES[name])
    for folder in folders:
        source = root / folder
        if source.is_dir() and str(source) not in paths:
            paths.append(str(source))
