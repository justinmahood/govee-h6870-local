"""Start the Home Assistant app with its optional private Hue pairing."""

import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from govee_h6870.hue import parse_light_ids
from govee_h6870.hue_control import Pairing
from govee_h6870.server import main


def _read_pairing(folder: Path) -> tuple[Pairing, str, str]:
    key = folder / "hue-pairing.json"
    targets = [p for p in (folder / "area-id", folder / "light-ids") if p.is_symlink() or p.exists()]
    if folder.is_symlink() or len(targets) != 1 or any(p.is_symlink() or not p.is_file() for p in (key, *targets)):
        raise ValueError("Expected regular Hue provisioning files")
    target, = targets
    text = target.read_text().strip()
    value = str(UUID(text)) if target.name == "area-id" else ",".join(parse_light_ids(text))
    return Pairing.load(key), target.name, value


def hue_environment(data: Path, incoming: Path) -> dict[str, str]:
    """Use an existing installation first. Import new credentials only once."""
    private = data / "hue"
    if private.exists() or private.is_symlink():
        try:
            _, target, value = _read_pairing(private)
        except (ValueError, OSError):
            raise SystemExit("Invalid saved Hue setup. Restore /data/hue from backup.") from None
    elif incoming.is_dir():
        try:
            pairing, target, value = _read_pairing(incoming)
        except (ValueError, OSError):
            logging.getLogger(__name__).warning(
                "Skipping Hue setup. Check the pairing and either light-ids or area-id in /config/.hue-provision."
            )
            return {}
        # Publish both files together on the data volume. A failed import
        # cannot leave a half-configured driver or change the original files.
        with TemporaryDirectory(dir=data) as tmp:
            staged = Path(tmp) / "hue"
            pairing.save(staged / "hue-pairing.json")
            (staged / target).write_text(value + "\n")
            staged.rename(private)
    else:
        return {}
    selection = "H6870_HUE_LIGHT_IDS" if target == "light-ids" else "H6870_HUE_AREA_ID"
    return {
        "H6870_HUE_PAIRING_FILE": str(private / "hue-pairing.json"),
        selection: value,
    }


if __name__ == "__main__":
    # The base image's init process can clear Docker's environment before CMD.
    data = Path(os.environ.get("H6870_DATA_DIR", "/data"))
    os.environ.update(hue_environment(data, Path("/config/.hue-provision")))
    main()
