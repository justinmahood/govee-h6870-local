"""Start the Wavefront app with optional first-run data and Hue provisioning."""

import logging
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from govee_h6870.engine.config import env_key
from govee_h6870.engine.inventory import DATABASE, read_inventory
from govee_h6870.engine.inventory_json import read_json_inventory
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
            raise SystemExit("Invalid saved Hue setup. Restore the hue directory from backup.") from None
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
    env = {"WAVEFRONT_HUE_PAIRING_FILE": str(private / "hue-pairing.json")}
    if lights is not None:
        env["WAVEFRONT_HUE_LIGHT_IDS"] = lights
    return env


def import_installation(data: Path, source: Path) -> None:
    """Transfer an offline app backup only into a fresh Supervisor data volume."""
    pending = data / ".wavefront-importing"
    if pending.exists() or pending.is_symlink():
        raise SystemExit("Incomplete Wavefront migration. Restore the original or retry on a fresh install.")
    if (data / DATABASE).exists() or (not source.exists() and not source.is_symlink()):
        return
    if source.is_symlink() or not source.is_dir() or any(p.name != "options.json" for p in data.iterdir()):
        raise SystemExit("Wavefront migration requires a fresh installation and a private backup directory.")
    try:
        # Keep Supervisor's own options. Copy links as links so they can never
        # cause reads outside the supplied directory, then reject them.
        with TemporaryDirectory(dir=data) as tmp:
            stage = Path(tmp) / "data"
            shutil.copytree(source, stage, symlinks=True, ignore=shutil.ignore_patterns("options.json"))
            if (stage / pending.name).exists() or any(p.is_symlink() for p in stage.rglob("*")):
                raise ValueError("Unsafe backup")
            for path in stage.rglob("*"):
                path.chmod(0o700 if path.is_dir() else 0o600)
            if (stage / DATABASE).exists():
                read_inventory(stage)
            elif (stage / "devices.json").is_file():
                read_json_inventory(stage)
            else:
                raise ValueError("Missing inventory")
            if (stage / "hue").exists():
                _read_pairing(stage / "hue")
            # Fail closed across a power loss while publishing several files.
            pending.touch(exist_ok=False)
            for path in stage.iterdir():
                path.rename(data / path.name)
            pending.unlink()
    except (OSError, ValueError):
        raise SystemExit("Wavefront migration failed. Check the offline app backup.") from None


if __name__ == "__main__":
    # The base image's init process can clear Docker's environment before CMD.
    revision = Path(__file__).with_name("revision")
    if revision.is_file():
        os.environ["WAVEFRONT_REVISION"] = revision.read_text().strip()
    data = Path(os.environ.get(env_key(os.environ, "DATA_DIR"), "/data"))
    import_installation(data, Path("/config/.wavefront-import"))
    os.environ.update(hue_environment(data, Path("/config/.hue-provision")))
    main()
