"""Start the Home Assistant app with its optional private Hue pairing."""

import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from govee_h6870.hue import parse_light_ids
from govee_h6870.hue_control import Pairing
from govee_h6870.server import main


def _read_pairing(folder: Path) -> tuple[Pairing, str | None]:
    key = folder / "hue-pairing.json"
    lights = folder / "light-ids"
    if folder.is_symlink() or key.is_symlink() or not key.is_file() or lights.is_symlink():
        raise ValueError("Expected regular Hue provisioning files")
    pairing = Pairing.load(key)
    if not lights.exists():
        # A legacy area-id is inert. Reuse the pairing without importing the area.
        return pairing, None
    if not lights.is_file() or (folder / "area-id").exists():
        raise ValueError("Invalid Hue light selection")
    return pairing, ",".join(parse_light_ids(lights.read_text()))


def hue_environment(data: Path, incoming: Path) -> dict[str, str]:
    """Use an existing installation first. Import new credentials only once."""
    private = data / "hue"
    if private.exists() or private.is_symlink():
        try:
            _, lights = _read_pairing(private)
        except (ValueError, OSError):
            raise SystemExit("Invalid saved Hue setup. Restore /data/hue from backup.") from None
    elif incoming.is_dir():
        try:
            pairing, lights = _read_pairing(incoming)
        except (ValueError, OSError):
            logging.getLogger(__name__).warning(
                "Skipping Hue setup. Check hue-pairing.json and optional light-ids in /config/.hue-provision."
            )
            return {}
        # Publish the files together on the data volume. A failed import
        # cannot leave a half-configured driver or change the original files.
        with TemporaryDirectory(dir=data) as tmp:
            staged = Path(tmp) / "hue"
            pairing.save(staged / "hue-pairing.json")
            if lights is not None:
                (staged / "light-ids").write_text(lights + "\n")
            staged.rename(private)
    else:
        return {}
    env = {"H6870_HUE_PAIRING_FILE": str(private / "hue-pairing.json")}
    if lights is not None:
        env["H6870_HUE_LIGHT_IDS"] = lights
    return env


if __name__ == "__main__":
    # The base image's init process can clear Docker's environment before CMD.
    revision = Path(__file__).with_name("revision")
    if revision.is_file():
        os.environ["WAVEFRONT_REVISION"] = revision.read_text().strip()
    data = Path(os.environ.get("H6870_DATA_DIR", "/data"))
    os.environ.update(hue_environment(data, Path("/config/.hue-provision")))
    main()
