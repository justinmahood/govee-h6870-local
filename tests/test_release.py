"""Exercise the release process with a disposable local remote and no credentials."""

from contextlib import chdir
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts import release

ROOT = Path(__file__).resolve().parents[1]


class TestRelease(unittest.TestCase):
    def test_order(self):
        versions = ["0.3.9", "0.4.0b1", "0.4.0b2", "0.4.0b11", "0.4.0", "0.5.0b1"]
        self.assertEqual(sorted(reversed(versions), key=release.version_key), versions)
        for bad in ["0.01.0", "1.0", "v1.0.0", "1.0.0b0", "1.0.0b01", "1.0.0rc1", "1.2.3/other"]:
            with self.subTest(version=bad), self.assertRaises(ValueError):
                release.version_key(bad)

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(tmp))
        git = release.git
        git("init", "--bare", "remote")
        Path("repo").mkdir()
        self.enterContext(chdir("repo"))
        git("init", "-b", "main")
        git("config", "user.name", "Release Test")
        git("config", "user.email", "test@example.invalid")
        git("config", "commit.gpgsign", "false")
        git("remote", "add", "origin", str(tmp / "remote"))
        for path in ["pyproject.toml", "uv.lock", "govee_h6870/__init__.py", "repository.yaml",
                     "custom_components/govee_h6870/manifest.json", release.CONFIG, release.DOCKER]:
            Path(path).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / path, path)
        git("add", ".")
        git("commit", "-m", "initial")
        git("push", "origin", "main")

    def test_release_pins_only_the_versioned_source(self):
        git = release.git
        old = release.manifest_version("main")
        version = "999.0.0b1"
        branch = f"codex/release-{version}"
        release.prepare(version, "A preview.", branch)
        self.assertEqual(release.manifest_version("origin/main"), old)
        self.assertEqual(release.manifest_version("HEAD^"), version)
        self.assertIn(f"ARG GOVEE_H6870_REF={git('rev-parse', 'HEAD^')}", release.DOCKER.read_text())
        self.assertEqual(git("diff", "--name-only", "HEAD^", "HEAD"), str(release.DOCKER))
        self.assertEqual(git("rev-parse", f"origin/{branch}"), git("rev-parse", "HEAD"))
        self.assertFalse(git("status", "--porcelain"))
        real = release.command
        with patch.object(release, "command", side_effect=lambda *a: "[]" if a[0] == "gh" else real(*a)):
            with self.assertRaisesRegex(ValueError, "successful"):
                release.publish(version, branch)
        self.assertFalse(git("ls-remote", "--tags", "origin"))

    def test_existing_draft_cannot_advance_the_store(self):
        version = "999.0.0b1"
        branch = f"codex/release-{version}"
        release.prepare(version, "Preview", branch)
        release.git("push", "origin", f"HEAD:refs/tags/v{version}")
        real = release.command

        def command(*args):
            if args[0] == "git":
                return real(*args)
            if args[1] == "run":
                return '[{"conclusion":"success"}]'
            return '{"isDraft":true,"isPrerelease":true,"tagName":"v999.0.0b1"}'

        with patch.object(release, "command", side_effect=command):
            with self.assertRaisesRegex(ValueError, "published GitHub release"):
                release.publish(version, branch)

    def test_beta_advances_to_final_and_never_rolls_back(self):
        git = release.git
        old = release.manifest_version("origin/main")
        for version in ("999.0.0b1", "999.0.0", "999.1.0b1", "999.0.1"):
            git("switch", "main")
            release.prepare(version, "Test version", f"codex/release-{version}")
            sha = git("rev-parse", "HEAD")
            release.advance_beta(version, sha)
            beta = git("rev-parse", "origin/beta")
            release.advance_beta(version, sha)
            self.assertEqual(git("rev-parse", "origin/beta"), beta)
            self.assertIn("Wavefront (beta)", git("show", "origin/beta:repository.yaml"))
            self.assertEqual(release.manifest_version("origin/main"), old)
            if version == "999.0.1":
                self.assertEqual(release.manifest_version("origin/beta"), "999.1.0b1")
            else:
                self.assertEqual(release.manifest_version("origin/beta"), version)
                self.assertFalse(git("diff", "origin/beta", sha, "--", release.APP))

    def test_inconsistent_version_does_not_partially_stamp(self):
        release.CONFIG.write_text('version: "bad"\n')
        with self.assertRaisesRegex(ValueError, "config.yaml"):
            release.stamp("999.0.0", "A release.")
        self.assertEqual(release.git("diff", "--name-only"), str(release.CONFIG))
