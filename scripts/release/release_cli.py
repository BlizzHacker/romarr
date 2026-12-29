#!/usr/bin/env python3
"""Command line for .github/workflows/release-pipeline.yml.

Every subcommand reads or edits the checkout in --root, prints what it did and,
inside GitHub Actions, also writes step outputs. A failure exits non-zero with
a message meant for the maintainer, not a traceback.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rel_notes  # noqa: E402
import rel_packaging  # noqa: E402
import rel_sources  # noqa: E402
import rel_versions  # noqa: E402
from rel_versions import ReleaseError  # noqa: E402

DEFAULT_REPO = rel_sources.REPO
OFFICIAL_TAG_REMOTE = f"https://github.com/{DEFAULT_REPO}.git"


def emit(**values) -> None:
    """Print step outputs, and write them to GITHUB_OUTPUT when running in Actions."""
    target = os.environ.get("GITHUB_OUTPUT")
    for key, value in values.items():
        line = f"{key}={str(value).lower() if isinstance(value, bool) else value}"
        print(f"output: {line}")
        if target:
            with open(target, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")


def gh_json(path: str) -> dict:
    """GET a GitHub API path with the gh CLI (authenticated by GH_TOKEN in Actions)."""
    run = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    if run.returncode != 0:
        raise ReleaseError(f"GitHub API {path} failed: {run.stderr.strip() or run.stdout.strip()}")
    return json.loads(run.stdout)


def asset_names(version: str) -> dict:
    """The three release assets every channel is built from."""
    return {
        "zip": f"ROMarr-{version}-win-x64.zip",
        "msix": f"ROMarr-{version}-win-x64-unsigned.msix",
        "sums": "SHA256SUMS.txt",
    }


def cmd_resolve(args) -> None:
    """Validate the tag and the tagged source, then publish the facts later jobs need."""
    parts = rel_versions.parse_tag(args.tag)
    root = Path(args.root)
    if args.official_tags:
        previous, previous_gradle = official_previous_release(root, parts["version"])
    else:
        previous = rel_versions.previous_stable_tag(rel_versions.git_tags(root), parts["version"])
        previous_gradle = rel_versions.git_show(root, previous, rel_versions.GRADLE) if previous else None
    checked = rel_versions.check_versions(root, parts["version"], previous_gradle)
    print(f"PASS: {args.tag} matches {rel_versions.CSPROJ} and {rel_versions.GRADLE}"
          f" (versionCode {checked['version_code']}, previous release {previous or 'none'}).")
    emit(version=parts["version"], prerelease=parts["prerelease"], version_code=checked["version_code"])


def cmd_source_tag(args) -> None:
    """Resolve the candidate's version without consulting mutable fork tags."""
    root = Path(args.root)
    version = rel_versions.csproj_version(rel_versions.read(root, rel_versions.CSPROJ))
    tag = "v" + (version or "")
    parts = rel_versions.parse_tag(tag)
    checked = rel_versions.check_versions(root, parts["version"])
    emit(tag=tag, version=parts["version"], prerelease=parts["prerelease"],
         version_code=checked["version_code"])


def cmd_release_info(args) -> None:
    """Wait for the release assets, then save the release record and SHA256SUMS.txt."""
    parts = rel_versions.parse_tag(args.tag)
    names = asset_names(parts["version"])
    deadline = time.time() + args.wait_minutes * 60
    while True:
        release = gh_json(f"repos/{args.repo}/releases/tags/{args.tag}")
        present = {asset["name"] for asset in release.get("assets", [])}
        missing = [name for name in names.values() if name not in present]
        if not missing:
            break
        if time.time() >= deadline:
            raise ReleaseError(f"Release {args.tag} is missing {', '.join(missing)}. "
                               "windows.yml attaches them once the desktop build passes; re-run when it has.")
        print(f"waiting for release assets: {', '.join(missing)}")
        time.sleep(20)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with rel_sources.open_url(rel_sources.release_download_url(parts["version"], names["sums"])) as response:
        sums_text = response.read().decode("utf-8")
    (out / "SHA256SUMS.txt").write_text(sums_text, encoding="utf-8")
    sums = rel_sources.parse_sums(sums_text)
    for kind in ("zip", "msix"):
        rel_sources.required_sum(sums, names[kind])
    record = {"tag": args.tag, "published_at": release.get("published_at", ""),
              "prerelease": bool(release.get("prerelease")), "body": release.get("body") or ""}
    (out / "release.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    emit(published=record["published_at"][:10], zip_sha256=sums[names["zip"]], msix_sha256=sums[names["msix"]],
         release_prerelease=record["prerelease"])


def load_record(directory: Path) -> tuple[dict, dict]:
    """The release record and checksums saved by release-info."""
    record = json.loads((directory / "release.json").read_text(encoding="utf-8"))
    sums = rel_sources.parse_sums((directory / "SHA256SUMS.txt").read_text(encoding="utf-8"))
    return record, sums


def verify_prerelease_receipt(tag: str, directory: Path, record: dict, sums: dict) -> None:
    """Only rehearse from an exact, locally signed pre-release asset receipt."""
    parts = rel_versions.parse_tag(tag)
    if not parts["prerelease"] or record.get("tag") != tag or record.get("prerelease") is not True:
        raise ReleaseError("The local release record does not name this exact pre-release.")
    names = asset_names(parts["version"])
    expected = rel_sources.required_sum(sums, names["zip"])
    sum_file = directory / names["sums"]
    zip_file = directory / names["zip"]
    selected = [line.split(None, 1) for line in sum_file.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    entries = [name for _hash, name in (entry for entry in selected if len(entry) == 2)
               if name.lstrip("*") == names["zip"]]
    if len(entries) != 1:
        raise ReleaseError("The signed checksum list must name the exact pre-release ZIP once.")
    identity = (r"^https://github\.com/BlizzHacker/romarr/\.github/workflows/"
                r"sign-release-assets\.yml@refs/(tags/" + re.escape(tag) + r"|heads/main)$")
    for file in (sum_file, zip_file):
        bundle = file.with_name(file.name + ".sigstore.json")
        for required in (file, bundle):
            if not required.is_file() or required.is_symlink():
                raise ReleaseError(f"Missing regular local signed pre-release input: {required.name}")
        if file == zip_file:
            with file.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != expected:
                raise ReleaseError("The exact pre-release ZIP bytes do not match its signed SHA-256.")
        try:
            subprocess.run([
                "cosign", "verify-blob", "--offline", "--bundle", str(bundle),
                "--certificate-identity-regexp", identity,
                "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com",
                str(file),
            ], check=True, timeout=60, capture_output=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ReleaseError(f"Offline signature verification did not pass for {file.name}.") from exc


def build_facts(tag: str, directory: Path) -> rel_packaging.Facts:
    """Gather every fact the packaging repeats, from the published release."""
    parts = rel_versions.parse_tag(tag)
    version = parts["version"]
    record, sums = load_record(directory)
    if parts["prerelease"]:
        verify_prerelease_receipt(tag, directory, record, sums)
    return rel_packaging.Facts(
        source=rel_sources.source_hashes(version),
        digest=rel_sources.image_digest(version),
        zip_sha256=rel_sources.required_sum(sums, asset_names(version)["zip"]),
        date=record["published_at"][:10],
        notes=tuple(rel_notes.bullets(record["body"])),
    )


def summarise(label: str, files: list[str]) -> None:
    print(f"{label}: {len(files)} file(s)")
    for relative in files:
        print(f"  {relative}")


def cmd_bump(args) -> None:
    """Rewrite the packaging tree for the tag. A tree already at the tag is left alone."""
    parts = rel_versions.parse_tag(args.tag)
    version = parts["version"]
    root = Path(args.root)
    current = rel_packaging.detect_version(root)
    if current == version and not parts["prerelease"]:
        print(f"Packaging already names {version}; nothing to do.")
        emit(changed=0)
        return
    facts = build_facts(args.tag, Path(args.release_dir))
    files = rel_packaging.bump(root, version, facts, current)
    problems = rel_packaging.verify(root, version, facts)
    summarise(f"Bumped {current} -> {version}", files)
    if problems:
        raise ReleaseError("The bumped tree is inconsistent:\n  - " + "\n  - ".join(problems))
    print("PASS: the bumped packaging is consistent with the release.")
    emit(changed=len(files))


def advance_to_default_branch(root: Path, branch: str) -> None:
    """Fetch the default branch tip and check it out, so a merged packaging PR is seen."""
    subprocess.run(["git", "-C", str(root), "fetch", "-q", "--depth", "1", "origin", f"refs/heads/{branch}"], check=True)
    subprocess.run(["git", "-C", str(root), "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)


def cmd_prepare(args) -> None:
    """Make the checkout carry packaging for the tag, waiting for the packaging PR if asked.

    A real release waits for the reviewed packaging PR to land, then publishes
    exactly what it merged. A dry run (--render) may instead render the same
    files in place from the release facts, so every step can be rehearsed.
    """
    if args.render and args.branch:
        raise ReleaseError("--render uses the checked-out tree; do not pass --branch for a rehearsal.")
    version = rel_versions.parse_tag(args.tag)["version"]
    root = Path(args.root)
    deadline = time.time() + args.wait_minutes * 60
    facts = None
    while True:
        if args.branch:
            advance_to_default_branch(root, args.branch)
        if rel_packaging.detect_version(root) == version:
            if args.render:
                print(f"The rehearsal checkout already names {version}: verifying it in place.")
                source = "checkout"
            else:
                print(f"Packaging on the default branch names {version}: using the merged files.")
                source = "merged"
            break
        if time.time() >= deadline:
            if not args.render:
                raise ReleaseError(f"The packaging PR for {version} has not merged on the default branch. "
                                   "Merge it, then re-run this workflow for the tag.")
            print(f"::notice::Rendering {version} in the rehearsal checkout.")
            facts = build_facts(args.tag, Path(args.release_dir))
            rel_packaging.bump(root, version, facts)
            source = "rendered"
            break
        print(f"waiting for the packaging PR for {version} to merge")
        time.sleep(30)
    facts = facts or build_facts(args.tag, Path(args.release_dir))
    problems = rel_packaging.verify(root, version, facts)
    if args.check_zip:
        members = rel_sources.zip_members(rel_sources.release_download_url(version, asset_names(version)["zip"]))
        wanted = f"ROMarr-{version}-win-x64/ROMarr.exe"
        if wanted not in {m.replace("\\", "/") for m in members}:
            problems.append(f"{asset_names(version)['zip']} does not contain {wanted}")
    if problems:
        raise ReleaseError("Packaging is inconsistent:\n  - " + "\n  - ".join(problems))
    print(f"PASS: packaging for {version} ({source}) matches the release checksums, digest and ZIP layout.")
    emit(packaging_source=source,
         winget_dir=f"{rel_packaging.WINGET_ROOT}/{version}", formula=rel_packaging.FORMULA)


def cmd_notes(args) -> None:
    """Print release notes in a store's format; --out writes them to a file."""
    record = json.loads((Path(args.release_dir) / "release.json").read_text(encoding="utf-8"))
    items = rel_notes.bullets(record["body"])
    text = rel_notes.play_changelog(items, args.version) if args.kind == "play" else "\n".join(f"- {i}" for i in items)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)


def remote_tags(root: Path, remote: str = "origin") -> list[str]:
    """v* tags on the selected remote, without needing them in a shallow checkout."""
    run = subprocess.run(["git", "-C", str(root), "-c", "http.followRedirects=false", "ls-remote",
                          "--tags", "--refs", remote, "v*"],
                         capture_output=True, text=True)
    if run.returncode != 0:
        raise ReleaseError(f"cannot list release tags on selected remote: {run.stderr.strip()}")
    return [line.split("refs/tags/", 1)[1] for line in run.stdout.splitlines() if "refs/tags/" in line]


def fetch_tag_gradle(root: Path, remote: str, tag: str) -> str | None:
    """Read the fetched tag without trusting or replacing a local tag of the same name."""
    subprocess.run(["git", "-C", str(root), "-c", "http.followRedirects=false", "fetch", "-q",
                    "--no-tags", "--depth", "1", remote, f"refs/tags/{tag}"], check=True)
    return rel_versions.git_show(root, "FETCH_HEAD", rel_versions.GRADLE)


def official_gradle(root: Path, tag: str) -> str:
    """Require readable, matching version metadata from an authoritative stable tag."""
    text = fetch_tag_gradle(root, OFFICIAL_TAG_REMOTE, tag)
    name, code = rel_versions.gradle_defaults(text or "")
    if text is None or name != tag[1:] or code is None:
        raise ReleaseError(f"cannot verify Android version metadata for official tag {tag}")
    return text


def official_previous_release(root: Path, version: str) -> tuple[str | None, str | None]:
    """Check the latest official release and return the previous stable release's metadata."""
    tags = remote_tags(root, OFFICIAL_TAG_REMOTE)
    latest = rel_versions.latest_stable_tag(tags)
    if latest is None:
        raise ReleaseError("cannot verify the latest official stable release")
    latest_gradle = official_gradle(root, latest)
    problems = rel_versions.check_forward(rel_versions.read(root, rel_versions.CSPROJ),
                                          rel_versions.read(root, rel_versions.GRADLE), latest, latest_gradle)
    if problems:
        raise ReleaseError("Version mismatch:\n  - " + "\n  - ".join(problems))
    previous = rel_versions.previous_stable_tag(tags, version)
    previous_gradle = None
    if previous:
        previous_gradle = latest_gradle if previous == latest else official_gradle(root, previous)
    return previous, previous_gradle


def cmd_check_bump(args) -> None:
    root = Path(args.root).resolve()
    remote = OFFICIAL_TAG_REMOTE if args.official_tags else "origin"
    latest = rel_versions.latest_stable_tag(remote_tags(root, remote))
    latest_gradle = fetch_tag_gradle(root, remote, latest) if latest else None
    problems = rel_versions.check_forward(rel_versions.read(root, rel_versions.CSPROJ),
                                          rel_versions.read(root, rel_versions.GRADLE), latest, latest_gradle)
    if problems:
        raise ReleaseError("The next release would be refused by Google Play:\n  - " + "\n  - ".join(problems))
    name, code = rel_versions.gradle_defaults(rel_versions.read(root, rel_versions.GRADLE))
    print(f"PASS: {name} (versionCode {code}) moves forward from {latest or 'no release'}.")


def cmd_next(args) -> None:
    """Print the next tag to cut for a stage, from the version the source names."""
    root = Path(args.root).resolve()
    source = rel_versions.csproj_version(rel_versions.read(root, rel_versions.CSPROJ))
    tag = rel_versions.next_tag(remote_tags(root), source or "", args.stage)
    emit(tag=tag, prerelease=args.stage != "stable")


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__)
    sub = top.add_subparsers(dest="command", required=True)

    def add(name, handler, *flags):
        command = sub.add_parser(name)
        command.add_argument("--tag", required=True)
        command.add_argument("--root", default=".")
        for flag, options in flags:
            command.add_argument(flag, **options)
        command.set_defaults(handler=handler)

    add("resolve", cmd_resolve, ("--official-tags", {"action": "store_true",
                                                    "help": "compare with official stable release tags"}))
    source = sub.add_parser("source-tag")
    source.add_argument("--root", default=".")
    source.set_defaults(handler=cmd_source_tag)
    add("release-info", cmd_release_info, ("--repo", {"default": DEFAULT_REPO}),
        ("--wait-minutes", {"type": float, "default": 0}), ("--out", {"required": True}))
    add("bump", cmd_bump, ("--release-dir", {"required": True}))
    add("prepare", cmd_prepare, ("--release-dir", {"required": True}),
        ("--wait-minutes", {"type": float, "default": 0}), ("--branch", {"default": ""}),
        ("--render", {"action": "store_true"}), ("--check-zip", {"action": "store_true"}))
    check = sub.add_parser("check-bump")
    check.add_argument("--root", default=".")
    check.add_argument("--official-tags", action="store_true", help="compare with the official release tags")
    check.set_defaults(handler=cmd_check_bump)
    nxt = sub.add_parser("next")
    nxt.add_argument("--root", default=".")
    nxt.add_argument("--stage", required=True, choices=rel_versions.STAGES + ("stable",))
    nxt.set_defaults(handler=cmd_next)
    notes = sub.add_parser("notes")
    notes.add_argument("--release-dir", required=True)
    notes.add_argument("--version", required=True)
    notes.add_argument("--kind", choices=("play", "text"), default="text")
    notes.add_argument("--out", default="")
    notes.set_defaults(handler=cmd_notes)
    return top


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        args.handler(args)
    except ReleaseError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
