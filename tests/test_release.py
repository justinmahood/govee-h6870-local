"""Run the real tag and feed operations against a disposable bare Git remote."""

from contextlib import chdir
import json
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import release
from scripts.release import git

ROOT = Path(__file__).resolve().parents[1]


class TestVersions(unittest.TestCase):
    def test_order(self):
        versions = ["0.3.9", "0.4.0b1", "0.4.0b2", "0.4.0b11", "0.4.0", "0.5.0b1"]
        self.assertEqual(sorted(reversed(versions), key=release.version_key), versions)
        for bad in ["v0.01.0", "v1.0", "1.0.0", "v1.0.0b0", "v1.0.0b01", "v1.0.0rc1",
                    "v1.2.3/other", "v1.2.3\n", "v1.2.3;exit"]:
            with self.subTest(tag=bad), self.assertRaises(ValueError):
                release.tag_version(bad)


class TestRelease(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(tmp))
        git("init", "--bare", "remote")
        Path("repo").mkdir()
        self.enterContext(chdir("repo"))
        git("init", "-b", "main")
        git("config", "user.name", "Release Test")
        git("config", "user.email", "test@example.invalid")
        git("config", "commit.gpgsign", "false")
        git("config", "tag.gpgsign", "false")
        git("remote", "add", "origin", str(tmp / "remote"))
        files = {
            Path("pyproject.toml"): '[project]\nversion = "0.3.6"',
            Path("uv.lock"): '[[package]]\nname = "wavefront"\nversion = "0.3.6"',
            Path("wavefront/__init__.py"): '__version__ = "0.3.6"',
            Path("repository.yaml"): 'name: Wavefront\nmaintainer: test',
            release.INTEGRATION / "manifest.json": '{"version": "0.3.6"}',
            release.INTEGRATION / "translations/en.json": '{}',
            release.CONFIG: 'version: "0.3.6"',
            release.DOCKER: 'ARG WAVEFRONT_REF=\nARG WAVEFRONT_TAG=',
        }
        for path, content in files.items():
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(content + "\n")
        git("add", ".")
        git("commit", "-m", "initial")
        git("push", "origin", "main")
        self.sha = git("rev-parse", "HEAD")
        self.releases = {}
        self.real_command = release.command
        self.enterContext(patch.object(release, "command", side_effect=self.command))

    def command(self, *args, **kwargs):
        if args[0] == "git":
            return self.real_command(*args, **kwargs)
        self.assertEqual(args[:4], ("gh", "release", "-R", release.REPO))
        action, tag = args[4:6]
        if action == "view":
            if tag not in self.releases:
                raise subprocess.CalledProcessError(1, args)
            return json.dumps(self.releases[tag])
        self.assertEqual(action, "create")
        self.assertNotIn(tag, self.releases)
        self.assertIn("--verify-tag", args)
        self.assertIn("--generate-notes", args)
        self.assertIn("--latest=false" if "b" in tag else "--latest", args)
        asset = args[6]
        self.assertEqual(asset.name, "wavefront.zip")
        self.assertEqual(asset.name, json.loads((ROOT / "hacs.json").read_text())["filename"])
        with ZipFile(asset) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["version"], tag[1:])
            self.assertIn("translations/en.json", archive.namelist())
        self.releases[tag] = {"isDraft": False, "tagName": tag, "isPrerelease": "--prerelease" in args,
                              "assets": [{"name": asset.name, "state": "uploaded"}]}
        return "Published test release"

    def tag(self, tag, *flags):
        git("tag", *flags, tag)
        git("push", "origin", f"refs/tags/{tag}")

    def publish(self, tag):
        # Each Actions attempt starts from a fresh clone of the same source.
        with tempfile.TemporaryDirectory() as clone:
            git("clone", "--branch", tag, "--quiet", "../remote", clone)
            with chdir(clone):
                git("config", "user.name", "Release Test")
                git("config", "user.email", "test@example.invalid")
                release.publish(tag, self.sha)
        git("fetch", "origin")
        self.assertEqual(git("rev-parse", f"{tag}^{{commit}}"), self.sha)
        self.assertEqual(git("rev-parse", "origin/main"), self.sha)

    def check_channel(self, channel, tag):
        ref = f"origin/{channel}"
        self.assertEqual(git("ls-tree", "--name-only", ref).splitlines(), [str(release.APP), "repository.yaml"])
        self.assertIn(f"Wavefront ({channel})", git("show", f"{ref}:repository.yaml"))
        self.assertEqual(git("show", f"{ref}:{release.CONFIG}"), f'version: "{tag[1:]}"')
        dockerfile = git("show", f"{ref}:{release.DOCKER}")
        self.assertIn(f"ARG WAVEFRONT_REF={self.sha}", dockerfile)
        self.assertIn(f"ARG WAVEFRONT_TAG={tag}", dockerfile)

    def test_channel_advances_across_an_app_directory_rename(self):
        self.tag("v0.4.0b2")
        self.publish("v0.4.0b2")
        git("switch", "-c", "beta", "origin/beta")
        git("mv", release.APP, "previous_app")
        git("commit", "-m", "Simulate the previous app directory")
        git("push", "origin", "beta")
        previous = git("rev-parse", "HEAD")
        git("switch", "main")
        self.tag("v0.4.0b3")
        self.publish("v0.4.0b3")
        self.check_channel("beta", "v0.4.0b3")
        self.assertEqual(git("rev-parse", "origin/beta^"), previous)

    def test_tagged_beta_then_stable_and_newer_beta(self):
        self.tag("v0.4.0b3")
        self.publish("v0.4.0b3")
        self.check_channel("beta", "v0.4.0b3")
        self.assertFalse(git("ls-remote", "origin", "refs/heads/stable"))
        self.tag("v0.4.0", "-a", "-m", "Stable release")
        self.publish("v0.4.0")
        self.check_channel("stable", "v0.4.0")
        self.check_channel("beta", "v0.4.0")
        previous = git("ls-remote", "--heads", "origin")
        self.publish("v0.4.0")
        self.assertEqual(git("ls-remote", "--heads", "origin"), previous)
        self.tag("v0.5.0b1")
        self.publish("v0.5.0b1")
        self.check_channel("stable", "v0.4.0")
        self.tag("v0.4.1")
        self.publish("v0.4.1")
        self.check_channel("stable", "v0.4.1")
        self.check_channel("beta", "v0.5.0b1")
        for tag in ("v0.3.9", "v0.4.1b1"):
            self.tag(tag)
            with self.assertRaisesRegex(ValueError, "downgrade"):
                self.publish(tag)
            self.assertNotIn(tag, self.releases)

    def test_missing_or_mismatched_tag_cannot_publish(self):
        with self.assertRaisesRegex(ValueError, "deleted or moved"):
            release.publish("v0.4.0", self.sha)
        git("commit", "--allow-empty", "-m", "another version")
        self.tag("v0.4.0")
        git("switch", "--detach", self.sha)
        with self.assertRaisesRegex(ValueError, "deleted or moved"):
            release.publish("v0.4.0", self.sha)
        self.assertFalse(self.releases)

    def test_draft_or_incomplete_release_cannot_advance_feeds(self):
        tag = "v0.4.0"
        self.tag(tag)
        for draft in (True, False):
            self.releases[tag] = {"isDraft": draft, "isPrerelease": False, "tagName": tag, "assets": []}
            with self.assertRaisesRegex(ValueError, "published release"):
                self.publish(tag)
        self.assertFalse(git("ls-remote", "origin", "refs/heads/stable", "refs/heads/beta"))

    def test_git_free_staging_and_consistent_package_metadata(self):
        release.stage("v0.4.0b3", self.sha)
        project = tomllib.loads(Path("pyproject.toml").read_text())
        self.assertEqual(project["project"]["version"], "0.4.0b3")
        lock = tomllib.loads(Path("uv.lock").read_text())
        self.assertEqual(lock["package"][0]["version"], "0.4.0b3")

    def test_inconsistent_version_does_not_partially_stamp(self):
        release.CONFIG.write_text('version: "bad"\n')
        with self.assertRaisesRegex(ValueError, "config.yaml"):
            release.stage("v0.4.0", self.sha)
        self.assertEqual(git("diff", "--name-only"), str(release.CONFIG))
