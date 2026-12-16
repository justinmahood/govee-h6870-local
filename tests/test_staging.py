"""Exercise the build context shared by package checks and add-on deployment."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest

from govee_h6870 import __version__


ROOT = Path(__file__).resolve().parents[1]


class TestReleaseVersion(unittest.TestCase):
    def test_application_versions_agree(self):
        version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
        self.assertEqual(__version__, version)
        lock = tomllib.loads((ROOT / "uv.lock").read_text())
        self.assertEqual([p["version"] for p in lock["package"] if p["name"] == "govee-h6870"], [version])
        integration = ROOT / "custom_components/wavefront/manifest.json"
        self.assertEqual(json.loads(integration.read_text())["version"], version)
        config = (ROOT / "addon_wavefront/config.yaml").read_text().splitlines()
        self.assertEqual([line for line in config if line.startswith("version:")], [f'version: "{version}"'])


@unittest.skipUnless(os.name == "posix", "the deployment scripts require a POSIX host")
class TestStaging(unittest.TestCase):
    def test_addon_uses_local_server_and_excludes_checkout_tools(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dest = base / "local add-on"
        script = ROOT / "scripts/stage_bundle.sh"
        subprocess.run([script, dest, "--addon"], cwd=base, check=True)
        for name in ("Dockerfile", "build.yaml", "config.yaml", "run.py", ".dockerignore", "DOCS.md", "icon.png", "logo.png"):
            self.assertEqual((dest / name).read_bytes(), (ROOT / "addon_wavefront" / name).read_bytes())
        for path in ("apps/cli", "cli", "tests", "exports", "custom_components", ".env", ".git"):
            self.assertFalse((dest / path).exists(), path)
        server = dest / "apps/server/src/server"
        for path in ("__main__.py", "app.py", "static/index.html", "static/app.js"):
            self.assertTrue((server / path).is_file(), path)

    def test_stage_clean_sources_once(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = base / "source"
        script = repo / "scripts" / "stage_bundle.sh"
        script.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "scripts" / script.name, script)
        for name in ("pyproject.toml", "setup.py", "README.md", "LICENSE"):
            (repo / name).touch()
        workspace = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["workspace"]
        for member in workspace["members"]:
            (repo / member).mkdir(parents=True)
            (repo / member / "pyproject.toml").touch()
        server = Path("apps/server/src/server")
        (repo / server / "static").mkdir(parents=True)
        (repo / server / "app.py").touch()
        (repo / server / "static/index.html").touch()
        nested = repo / "govee_h6870" / "nested"
        nested.mkdir(parents=True)
        (nested / "module.py").touch()
        for name in (".env", ".env.local", "hue-pairing.json", ".hue-provision/area-id", ".wavefront-import/devices.json",
                     "tls.pem", "tls.key", "old.pyo", "old.pyc",
                     ".venv/bin/python", ".pytest_cache/data", "__pycache__/code"):
            path = nested / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

        dest = "-staged app"
        decoy = base / "decoy"
        (decoy / dest).mkdir(parents=True)
        env = dict(os.environ, CDPATH=str(decoy))
        subprocess.run([script, dest], cwd=base, env=env, check=True)
        bundle = base / dest
        self.assertFalse((bundle / "Dockerfile").exists())
        self.assertTrue((bundle / "setup.py").is_file())
        self.assertTrue((bundle / server / "app.py").is_file())
        self.assertTrue((bundle / server / "static/index.html").is_file())
        for member in workspace["members"]:
            with self.subTest(member=member):
                self.assertTrue((bundle / member / "pyproject.toml").is_file())
        staged = bundle / nested.relative_to(repo)
        self.assertEqual(list(staged.iterdir()), [staged / "module.py"])
        self.assertFalse(any((decoy / dest).iterdir()))

        used = base / "used"
        used.mkdir()
        (used / ".hidden").touch()
        result = subprocess.run([script, used], cwd=base, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be empty", result.stderr)
        self.assertEqual(list(used.iterdir()), [used / ".hidden"])
