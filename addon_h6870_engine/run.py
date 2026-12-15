"""Start the Home Assistant app with its optional private Hue pairing."""

import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from govee_h6870.hue_control import Pairing
from govee_h6870.server import main


def _read_pairing(folder: Path) -> tuple[Pairing, str]:
    key = folder / "hue-pairing.json"
    area = folder / "area-id"
    if folder.is_symlink() or any(p.is_symlink() or not p.is_file() for p in (key, area)):
        raise ValueError("Expected regular Hue provisioning files")
    return Pairing.load(key), str(UUID(area.read_text().strip()))


def hue_environment(data: Path, incoming: Path) -> dict[str, str]:
    """Use an existing installation first. Import new credentials only once."""
    private = data / "hue"
    if private.exists() or private.is_symlink():
        try:
            _, area_id = _read_pairing(private)
        except (ValueError, OSError):
            raise SystemExit("Invalid saved Hue setup. Restore /data/hue from backup.") from None
    elif incoming.is_dir():
        try:
            pairing, area_id = _read_pairing(incoming)
        except (ValueError, OSError):
            logging.getLogger(__name__).warning(
                "Skipping Hue setup. Check hue-pairing.json and area-id in /config/.hue-provision."
            )
            return {}
        # Publish both files together on the data volume. A failed import
        # cannot leave a half-configured driver or change the original files.
        with TemporaryDirectory(dir=data) as tmp:
            staged = Path(tmp) / "hue"
            pairing.save(staged / "hue-pairing.json")
            (staged / "area-id").write_text(area_id + "\n")
            staged.rename(private)
    else:
        return {}
    return {
        "H6870_HUE_PAIRING_FILE": str(private / "hue-pairing.json"),
        "H6870_HUE_AREA_ID": area_id,
    }


if __name__ == "__main__":
    # The base image's init process can clear Docker's environment before CMD.
    data = Path(os.environ.get("H6870_DATA_DIR", "/data"))
    os.environ.update(hue_environment(data, Path("/config/.hue-provision")))
    main()
