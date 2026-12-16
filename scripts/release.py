"""Build a tagged checkout and publish its Home Assistant distribution branches."""

import argparse
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import tomllib

APP = Path("addon_wavefront")
REPO = "justinmahood/wavefront"
CONFIG = APP / "config.yaml"
DOCKER = APP / "Dockerfile"
INTEGRATION = Path("custom_components/wavefront")
ASSET = "wavefront.zip"


def command(*args, stdin=None):
    return subprocess.run(args, input=stdin, text=True, check=True, stdout=subprocess.PIPE).stdout.strip()


def git(*args, **kwargs):
    return command("git", *args, **kwargs)


def version_key(value):
    match = re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:b([1-9][0-9]*))?", value)
    if not match:
        raise ValueError("Expected X.Y.Z or X.Y.ZbN")
    major, minor, patch, beta = match.groups()
    return int(major), int(minor), int(patch), beta is None, int(beta or 0)


def tag_version(tag):
    if not tag.startswith("v"):
        raise ValueError("Release tags must start with v")
    version_key(tag[1:])
    return tag[1:]


def stage(tag, source):
    """Stamp only the working copy. Also used in the Git-free Supervisor image build."""
    version = tag_version(tag)
    if not re.fullmatch("[0-9a-f]{40}", source):
        raise ValueError("Expected a full commit SHA")
    old = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    if version_key(version) <= version_key(old):
        raise ValueError(f"Release must be newer than {old}")
    edits = {
        Path("pyproject.toml"): f'version = "{old}"',
        Path("uv.lock"): f'name = "govee-h6870"\nversion = "{old}"',
        Path("govee_h6870/__init__.py"): f'__version__ = "{old}"',
        INTEGRATION / "manifest.json": f'"version": "{old}"',
        CONFIG: f'version: "{old}"',
    }
    changes = {}
    for path, token in edits.items():
        text = path.read_text()
        if text.count(token) != 1:
            raise ValueError(f"Check version in {path}")
        changes[path] = text.replace(token, token.replace(old, version))
    dockerfile, count = re.subn(r"^ARG WAVEFRONT_REF=[0-9a-f]{40}\nARG WAVEFRONT_TAG=$",
                                f"ARG WAVEFRONT_REF={source}\nARG WAVEFRONT_TAG={tag}",
                                DOCKER.read_text(), flags=re.MULTILINE)
    if count != 1:
        raise ValueError("Expected a single app source pin")
    changes[DOCKER] = dockerfile
    changes[APP / "CHANGELOG.md"] = (
        f"## {version}\n\n[Release notes](https://github.com/{REPO}/releases/tag/{tag})\n"
    )
    for path, text in changes.items():
        path.write_text(text)
    return list(changes)


def verify_tag(tag, source):
    # ls-remote returns both the annotated tag object and its peeled commit.
    ref = f"refs/tags/{tag}"
    refs = {}
    for line in git("ls-remote", "--tags", "origin", ref, ref + "^{}").splitlines():
        sha, name = line.split()
        refs[name] = sha
    if refs.get(ref + "^{}", refs.get(ref)) != source:
        raise ValueError("Release tag was deleted or moved")


def channel_updates(version, tree):
    """Plan fast-forward updates, including the first stable release."""
    updates = []
    channels = ["beta"] if "b" in version else ["stable", "beta"]
    for channel in channels:
        ref = f"refs/remotes/origin/{channel}"
        previous = git("for-each-ref", "--format=%(objectname)", ref)
        parents = []
        if previous:
            # Each channel contains one app. The previous release can predate a folder rename.
            previous_app, = git("ls-tree", "-d", "--name-only", previous).splitlines()
            config = git("show", f"{previous}:{previous_app}/config.yaml")
            current, = re.findall(r'^version: "([^"]+)"$', config, re.MULTILINE)
            if version_key(version) < version_key(current):
                if channel == "beta" and "b" not in version:
                    continue
                raise ValueError(f"Refusing to downgrade {channel} from {current}")
            if version == current:
                if previous_app != str(APP) or git("rev-parse", f"{previous}:{APP}") != git("rev-parse", f"{tree}:{APP}"):
                    raise ValueError(f"Conflicting {channel} build for {version}")
                continue
            parents = ["-p", previous]
        repo = git("show", f"{tree}:repository.yaml")
        if not repo.startswith("name: Wavefront\n"):
            raise ValueError("Unexpected repository name")
        repo = repo.replace("name: Wavefront", f"name: Wavefront ({channel})", 1) + "\n"
        blob = git("hash-object", "-w", "--stdin", stdin=repo)
        app = git("ls-tree", tree, APP)
        snapshot = git("mktree", stdin=f"{app}\n100644 blob {blob}\trepository.yaml\n")
        commit = git("commit-tree", snapshot, *parents, "-m", f"Offer Wavefront {version} on {channel}")
        updates.append(f"{commit}:refs/heads/{channel}")
    return updates


def github_release(tag, tree):
    """A tag points at the unmodified source. HACS installs the versioned ZIP."""
    beta = "b" in tag
    gh = ["gh", "release", "-R", REPO]
    view = [*gh, "view", tag, "--json", "isDraft,isPrerelease,tagName,assets"]
    try:
        status = json.loads(command(*view))
    except subprocess.CalledProcessError:
        flags = ["--prerelease", "--latest=false"] if beta else ["--latest"]
        with TemporaryDirectory() as tmp:
            asset = Path(tmp) / ASSET
            git("archive", "--format=zip", f"--output={asset}", f"{tree}:{INTEGRATION}")
            print(command(*gh, "create", tag, asset, "--verify-tag", "--title", f"Wavefront {tag[1:]}",
                          "--generate-notes", *flags))
        status = json.loads(command(*view))
    if (status["isDraft"] or status["isPrerelease"] != beta or status["tagName"] != tag
            or not any(a["name"] == ASSET and a["state"] == "uploaded" for a in status["assets"])):
        raise ValueError("Expected a published release on the matching channel with the HACS ZIP")


def publish(tag, source):
    version = tag_version(tag)
    if git("status", "--porcelain") or git("rev-parse", "HEAD") != source:
        raise ValueError("Expected a clean checkout of the tagged commit")
    verify_tag(tag, source)
    git("fetch", "origin", "--no-tags", "+refs/heads/*:refs/remotes/origin/*")
    git("merge-base", "--is-ancestor", source, "origin/main")
    paths = stage(tag, source)
    git("add", "--", *paths)
    tree = git("write-tree")
    updates = channel_updates(version, tree)
    github_release(tag, tree)
    verify_tag(tag, source)
    if updates:
        git("push", "--atomic", "origin", *updates)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["stage", "publish"])
    parser.add_argument("tag")
    parser.add_argument("source")
    args = parser.parse_args()
    if args.action == "stage":
        stage(args.tag, args.source)
    else:
        if git("remote", "get-url", "--push", "origin").removesuffix(".git") not in {
            f"https://github.com/{REPO}", f"git@github.com:{REPO}",
        }:
            parser.error(f"Expected origin to push to {REPO}")
        publish(args.tag, args.source)


if __name__ == "__main__":
    main()
