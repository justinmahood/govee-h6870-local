"""Prepare a versioned branch, then explicitly publish its tested commit."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import tomllib

APP = Path("addon_h6870_engine")
REPO = "justinmahood/wavefront"
CONFIG = APP / "config.yaml"
DOCKER = APP / "Dockerfile"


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


def manifest_version(ref):
    text = git("show", f"{ref}:{CONFIG}")
    (version,) = re.findall(r'^version: "([^"]+)"$', text, re.MULTILINE)
    return version


def stamp(version, note):
    old = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    if version_key(version) <= version_key(old):
        raise ValueError(f"Release must be newer than {old}")
    edits = {
        Path("pyproject.toml"): f'version = "{old}"',
        Path("uv.lock"): f'name = "govee-h6870"\nversion = "{old}"',
        Path("govee_h6870/__init__.py"): f'__version__ = "{old}"',
        Path("custom_components/govee_h6870/manifest.json"): f'"version": "{old}"',
        CONFIG: f'version: "{old}"',
    }
    changes = {}
    for path, token in edits.items():
        text = path.read_text()
        if text.count(token) != 1:
            raise ValueError(f"Check version in {path}")
        changes[path] = text.replace(token, token.replace(old, version))
    changelog = APP / "CHANGELOG.md"
    previous = changelog.read_text() if changelog.exists() else ""
    changes[changelog] = f"## {version}\n\n{note.strip()}\n\n{previous}".rstrip() + "\n"
    for path, text in changes.items():
        path.write_text(text)
    return list(changes)


def prepare(version, note, branch):
    # The source cannot contain its own hash. Only the Dockerfile changes in the second commit.
    git("switch", "-c", branch)
    paths = stamp(version, note)
    git("add", "--", *paths)
    git("commit", "-m", f"Version Wavefront {version}")
    source = git("rev-parse", "HEAD")
    dockerfile, count = re.subn(r"^ARG GOVEE_H6870_REF=[0-9a-f]{40}$",
                                f"ARG GOVEE_H6870_REF={source}", DOCKER.read_text(), flags=re.MULTILINE)
    if count != 1:
        raise ValueError("Expected a single app source pin")
    DOCKER.write_text(dockerfile)
    git("commit", "-m", f"Pin Supervisor to the Wavefront {version} sources", "--", DOCKER)
    git("push", "-u", "origin", branch)


def publish(version, branch):
    sha = git("rev-parse", "HEAD")
    if git("rev-parse", f"origin/{branch}") != sha or manifest_version(sha) != version:
        raise ValueError("Check out the pushed release candidate")
    if git("diff", "--name-only", "HEAD^", "HEAD") != str(DOCKER):
        raise ValueError("The last commit must only pin the release archive")
    runs = json.loads(command("gh", "run", "list", "-R", REPO, "--workflow", "release-checks.yml",
                              "--branch", branch, "--commit", sha, "--event", "push",
                              "--limit", "1", "--json", "conclusion"))
    if not runs or runs[0]["conclusion"] != "success":
        raise ValueError("Wait for successful release checks on the exact candidate")
    tag = f"v{version}"
    existing = git("ls-remote", "--tags", "origin", f"refs/tags/{tag}")
    if existing and existing.split()[0] != sha:
        raise ValueError(f"Refusing to move {tag}")
    if not existing:
        git("push", "origin", f"{sha}:refs/tags/{tag}")
    gh = ["gh", "release", "-R", REPO]
    view = [*gh, "view", tag, "--json", "isDraft,isPrerelease,tagName"]
    try:
        status = json.loads(command(*view))
    except subprocess.CalledProcessError:
        flags = ["--prerelease", "--latest=false"] if "b" in version else ["--latest"]
        notes = (APP / "CHANGELOG.md").read_text().split("\n## ", 1)[0].strip()
        print(command(*gh, "create", tag, "--verify-tag", "--title", f"Wavefront {version}",
                      "--notes", notes, "--generate-notes", *flags))
        status = json.loads(command(*view))
    if status != {"isDraft": False, "isPrerelease": "b" in version, "tagName": tag}:
        raise ValueError("Expected a published GitHub release on the matching channel")
    return sha


def advance_beta(version, sha):
    """Publish a fast-forward-only store snapshot without switching the checkout."""
    previous = git("branch", "-r", "--list", "origin/beta")
    parents = []
    if previous:
        current = manifest_version(previous)
        if version_key(version) <= version_key(current):
            print(f"Keeping beta at {current}")
            return
        parents = ["-p", git("rev-parse", previous)]
    repo = git("show", f"{sha}:repository.yaml")
    if not repo.startswith("name: Wavefront\n"):
        raise ValueError("Unexpected repository name")
    beta = repo.replace("name: Wavefront", "name: Wavefront (beta)", 1) + "\n"
    blob = git("hash-object", "-w", "--stdin", stdin=beta)
    # The app tree is byte-for-byte identical to the published tag.
    app = git("ls-tree", sha, APP)
    tree = git("mktree", stdin=f"{app}\n100644 blob {blob}\trepository.yaml\n")
    commit = git("commit-tree", tree, *parents, "-p", sha, "-m", f"Offer Wavefront {version} on beta")
    git("push", "origin", f"{commit}:refs/heads/beta")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "publish"])
    parser.add_argument("version")
    parser.add_argument("--note", help="Short user-facing changelog entry for prepare")
    args = parser.parse_args()
    version = args.version
    key = version_key(version)
    if git("status", "--porcelain"):
        parser.error("Run in a clean checkout at the repository root")
    if git("remote", "get-url", "--push", "origin").removesuffix(".git") not in {
        f"https://github.com/{REPO}", f"git@github.com:{REPO}",
    }:
        parser.error(f"Expected origin to push to {REPO}")
    git("fetch", "origin")
    if key <= version_key(manifest_version("origin/main")):
        parser.error("Version must advance the stable channel")
    branch = f"codex/release-{version}"
    if args.action == "prepare":
        if not (args.note or "").strip():
            parser.error("Supply --note for the Home Assistant changelog")
        if "b" in version and git("branch", "-r", "--list", "origin/beta"):
            if key <= version_key(manifest_version("origin/beta")):
                parser.error("Version must advance the beta channel")
        prepare(version, args.note, branch)
    else:
        sha = publish(version, branch)
        advance_beta(version, sha)
        if "b" not in version:
            print(f"Open a PR from {branch} to main for stable Home Assistant users.")


if __name__ == "__main__":
    main()
