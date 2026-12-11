"""Release tag and version-consistency checks for the release pipeline.

A release is one tag, ``vX.Y.Z``. Everything the pipeline publishes must agree
with it, so these checks fail before anything is built or uploaded.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

# Same shape the Windows packager accepts (scripts/desktop-version.ps1), minus
# the legacy four-part stable form: new releases are X.Y.Z or X.Y.Z-<stage>.N.
_NUM = r"(0|[1-9][0-9]*)"
TAG_RE = re.compile(rf"^v{_NUM}\.{_NUM}\.{_NUM}(?:-(alpha|beta|rc)\.{_NUM})?$")
CSPROJ = "desktop/windows/ROMarr.Desktop.csproj"
GRADLE = "desktop/android/app/build.gradle"
_CSPROJ_VERSION = re.compile(r"<Version>([^<]+)</Version>")
_GRADLE_NAME = re.compile(r"versionName\s*\(?\s*System\.getenv\('ROMARR_ANDROID_VERSION'\)\s*\?:\s*'([^']+)'")
_GRADLE_CODE = re.compile(
    r"versionCode\s+Integer\.parseInt\(System\.getenv\('ROMARR_ANDROID_VERSION_CODE'\)\s*\?:\s*'(\d+)'\)")


class ReleaseError(Exception):
    """A release input is missing or inconsistent. The message is for the maintainer."""


def parse_tag(tag: str) -> dict:
    """Return the version parts of a release tag, or raise ReleaseError.

    ``version`` has no leading ``v``; ``prerelease`` is True for -alpha/-beta/-rc.
    """
    match = TAG_RE.fullmatch(tag or "")
    if not match:
        raise ReleaseError(f"'{tag}' is not a release tag. Use vX.Y.Z, optionally -alpha.N, -beta.N or -rc.N.")
    major, minor, patch, stage, number = match.groups()
    return {
        "tag": tag,
        "version": tag[1:],
        "core": (int(major), int(minor), int(patch)),
        "prerelease": stage is not None,
    }


def csproj_version(text: str) -> str | None:
    """The Windows desktop project's <Version>."""
    found = _CSPROJ_VERSION.search(text)
    return found.group(1).strip() if found else None


def gradle_defaults(text: str) -> tuple[str | None, int | None]:
    """The Android build's default versionName and versionCode.

    The defaults are what a plain `bundleRelease` produces, and what the
    release PR bumps; the environment overrides are for ad-hoc builds only.
    """
    name = _GRADLE_NAME.search(text)
    code = _GRADLE_CODE.search(text)
    return (name.group(1) if name else None, int(code.group(1)) if code else None)


def read(root: Path, relative: str) -> str:
    """Read a tracked file, naming it in the error when it is missing."""
    path = root / relative
    if not path.is_file():
        raise ReleaseError(f"{relative} is missing from the tagged source.")
    return path.read_text(encoding="utf-8")


def previous_stable_tag(tags: list[str], version: str) -> str | None:
    """The newest stable tag strictly older than ``version`` (stable or not)."""
    current = parse_tag("v" + version)["core"]
    older = []
    for tag in tags:
        try:
            parts = parse_tag(tag)
        except ReleaseError:
            continue
        if not parts["prerelease"] and parts["core"] < current:
            older.append((parts["core"], tag))
    return max(older)[1] if older else None


def git_tags(root: Path) -> list[str]:
    """Every v* tag in the checkout."""
    out = subprocess.run(["git", "-C", str(root), "tag", "--list", "v*"], check=True,
                         capture_output=True, text=True).stdout
    return out.split()


def git_show(root: Path, tag: str, relative: str) -> str | None:
    """A file as of ``tag``, or None when that tag lacks it."""
    run = subprocess.run(["git", "-C", str(root), "show", f"{tag}:{relative}"],
                         capture_output=True, text=True)
    return run.stdout if run.returncode == 0 else None


def check_versions(root: Path, version: str, previous_gradle: str | None = None) -> dict:
    """Prove the tagged source names ``version`` everywhere, or raise ReleaseError.

    Returns the Android versionCode the build will use. ``previous_gradle`` is
    the build file of the last stable release: Play rejects a versionCode that
    does not increase, so it must not go backwards or repeat.
    """
    problems = []
    # A pre-release tag (v1.26.0-beta.1) is cut from source that already names
    # the release it leads to, the way RomM tags X.Y.Z-beta.N without editing
    # its version files, so the numeric core is enough there. The Windows
    # packager applies the same rule (scripts/desktop-version.ps1).
    accepted = {version}
    if "-" in version:
        accepted.add(version.split("-", 1)[0])
    project = csproj_version(read(root, CSPROJ))
    if project not in accepted:
        problems.append(f"{CSPROJ} <Version> is {project}, the tag is {version}")
    name, code = gradle_defaults(read(root, GRADLE))
    if name not in accepted:
        problems.append(f"{GRADLE} default versionName is {name}, the tag is {version}")
    if code is None:
        problems.append(f"{GRADLE} has no default versionCode the pipeline can read")
    elif previous_gradle is not None:
        _, before = gradle_defaults(previous_gradle)
        if before is not None and code <= before:
            problems.append(f"versionCode {code} does not exceed the previous release's {before}")
    if problems:
        raise ReleaseError("Version mismatch:\n  - " + "\n  - ".join(problems))
    return {"version": version, "version_code": code}


def latest_stable_tag(tags: list[str]) -> str | None:
    """The newest stable vX.Y.Z tag, or None."""
    stable = []
    for tag in tags:
        try:
            parts = parse_tag(tag)
        except ReleaseError:
            continue
        if not parts["prerelease"]:
            stable.append((parts["core"], tag))
    return max(stable)[1] if stable else None


def check_forward(csproj_text: str, gradle_text: str, latest_tag: str | None,
                  latest_gradle: str | None) -> list[str]:
    """Problems that would make the next release fail at Google Play, caught at PR time.

    The desktop and Android versions must agree, must not go backwards, and a
    new version must carry a versionCode above the latest stable release's,
    because Play refuses a versionCode it has seen before.
    """
    problems = []
    project = csproj_version(csproj_text)
    name, code = gradle_defaults(gradle_text)
    if name is None or code is None:
        return [f"{GRADLE} has no default versionName/versionCode the pipeline can read"]
    if project != name:
        problems.append(f"{CSPROJ} <Version> is {project} but {GRADLE} versionName is {name}")
    if latest_tag is None or latest_gradle is None:
        return problems
    latest_version = latest_tag[1:]
    _, latest_code = gradle_defaults(latest_gradle)
    try:
        current = parse_tag("v" + name)
    except ReleaseError as error:
        return problems + [str(error)]
    current_core = current["core"]
    latest_core = parse_tag(latest_tag)["core"]
    if current_core < latest_core or (current["prerelease"] and current_core == latest_core):
        # A prerelease sorts below its own stable release: 1.24.2-rc.1 after 1.24.2 is backwards.
        problems.append(f"versionName {name} is older than the latest release {latest_version}")
    elif name != latest_version and latest_code is not None and code <= latest_code:
        problems.append(
            f"versionName moved to {name} but versionCode is still {code}; "
            f"{latest_version} shipped {latest_code}, so set it to {latest_code + 1} or higher")
    elif latest_code is not None and code < latest_code:
        problems.append(f"versionCode {code} is below {latest_version}'s {latest_code}")
    return problems


STAGES = ("alpha", "beta", "rc")


def next_tag(tags: list[str], source_version: str, stage: str) -> str:
    """The next tag to cut from source that names ``source_version``, RomM-style.

    RomM walks one release through ``X.Y.Z-alpha.N``, then ``-beta.N``, then
    (rarely) ``-rc.N``, then ``X.Y.Z``. ``stage`` is one of alpha, beta, rc or
    stable. A stage never goes backwards (no alpha after a beta of the same
    release), and nothing is cut for a release that is already out.
    """
    if stage not in STAGES + ("stable",):
        raise ReleaseError(f"stage must be one of {', '.join(STAGES)} or stable, not {stage!r}")
    core = parse_tag("v" + source_version.split("-", 1)[0])["core"]
    version = ".".join(map(str, core))
    seen = []
    for tag in tags:
        try:
            parts = parse_tag(tag)
        except ReleaseError:
            continue
        if parts["core"] == core:
            seen.append(tag)
    if f"v{version}" in seen:
        raise ReleaseError(f"v{version} is already released; raise the version in the release PR first.")
    latest = latest_stable_tag(tags)
    if latest and parse_tag(latest)["core"] > core:
        raise ReleaseError(f"{version} is older than the latest release {latest[1:]}.")
    if stage == "stable":
        return f"v{version}"
    reached = max((STAGES.index(t.split("-", 1)[1].split(".")[0]) for t in seen), default=-1)
    if STAGES.index(stage) < reached:
        raise ReleaseError(f"{version} already has a {STAGES[reached]}; a {stage} would go backwards.")
    numbers = [int(t.rsplit(".", 1)[1]) for t in seen if t.startswith(f"v{version}-{stage}.")]
    return f"v{version}-{stage}.{max(numbers, default=0) + 1}"
