"""Bump every store and NAS package to a release, and prove they agree.

This replaces the hand-edited "packaging PR" (see #322, #336): one version, one
set of facts (source checksums, image digest, ZIP checksum, release notes) and
a fixed list of files. Text edits only: the repository has no YAML parser and
the files carry comments that a round trip through one would lose.
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from pathlib import Path

from rel_notes import metainfo_release, winget_notes
from rel_versions import ReleaseError, parse_tag

AUR = "packaging/aur/PKGBUILD"
AUR_INFO = "packaging/aur/.SRCINFO"
NIX = "packaging/nix/default.nix"
SCOOP = "packaging/scoop/bucket/romarr.json"
CHOCO_SPEC = "packaging/chocolatey/romarr.nuspec"
CHOCO_INSTALL = "packaging/chocolatey/tools/chocolateyinstall.ps1"
COSMOS = "packaging/cosmos/servapps/ROMarr/cosmos-compose.json"
QPKG = "packaging/qnap/qpkg/romarr/qpkg.cfg"
WINGET_ROOT = "packaging/winget/manifests/m/MoveWeight/ROMarr"
WINGET_FILES = ("MoveWeight.ROMarr.yaml", "MoveWeight.ROMarr.locale.en-US.yaml",
                "MoveWeight.ROMarr.installer.yaml")
DIGESTS = "packaging/synology/spksrc/cross/romarr/digests"
FLATPAK = "packaging/flatpak/app.romarr.ROMarr.yml"
METAINFO = "packaging/flatpak/app.romarr.ROMarr.metainfo.xml"
FORMULA = "packaging/homebrew/Formula/romarr.rb"
ASUSTOR_LOG = "packaging/asustor/apk/CONTROL/changelog.txt"
TRUENAS_APP = "packaging/truenas/ix-dev/community/romarr/app.yaml"
HELM_CHART = "packaging/helm/romarr/Chart.yaml"
# Every file whose version text is simply old -> new.
VERSIONED = (
    "homeassistant/romarr/config.yaml",
    "packaging/asustor/apk/CONTROL/config.json",
    "packaging/asustor/portainer/docker-compose.yml",
    "packaging/asustor/test/adm-apk-smoke.sh",
    "packaging/casaos/Apps/ROMarr/docker-compose.yml",
    "packaging/openmediavault/docker-compose.yml",
    "packaging/qnap/container-station/docker-compose.yml",
    QPKG,
    "packaging/qnap/test/qts-qpkg-smoke.sh",
    "packaging/synology/container-manager/docker-compose.yml",
    "packaging/synology/spksrc/cross/romarr/Makefile",
    "packaging/synology/spksrc/spk/romarr/Makefile",
    "packaging/synology/test/dsm-spk-smoke.sh",
    "packaging/terramaster/docker-compose.yml",
    "packaging/truenas/README.md",
    "packaging/truenas/custom-app.yaml",
    TRUENAS_APP,
    "packaging/truenas/ix-dev/community/romarr/ix_values.yaml",
    "packaging/ugreen/docker-compose.yml",
    "packaging/umbrel/romarr/docker-compose.yml",
    "packaging/umbrel/romarr/umbrel-app.yml",
    "packaging/winget/README.md",
    AUR, AUR_INFO, NIX, SCOOP, CHOCO_SPEC, CHOCO_INSTALL, COSMOS,
)
# Touched by the release PR in some releases and the packaging PR in others.
OPTIONAL = ("scripts/build-windows-desktop.ps1",)
# Files where an older release number is history, not a stale reference: the
# changelogs, and the READMEs that record what a past release was validated on.
HISTORICAL = (ASUSTOR_LOG, METAINFO, "packaging/asustor/README.md", "packaging/qnap/README.md")
SCAN_ROOTS = ("packaging", "homeassistant")
_SCAN_SUFFIXES = {".yml", ".yaml", ".json", ".cfg", ".sh", ".md", ".rb", ".xml", ".txt", ".nix", ".nuspec", ".ps1"}
# Capture the entire version-like token, never the stable prefix of an RC.
# Unknown numeric tags are rejected as stale rather than treated as "latest".
_REFERENCES = (
    re.compile(r"blizzhacker/romarr:(\d[0-9A-Za-z_.-]*[0-9A-Za-z_-])(?=[\s`@\"'/?#),;<]|\.(?![0-9A-Za-z_.-])|$)"),
    re.compile(r"refs/tags/v(\d[^/\s\"'<>]*?)\.tar\.gz(?=[\s\"'/?#),;<]|$)"),
    re.compile(r"releases/download/v(\d[^/\s\"'<>]*)/"),
)


def aur_pkgver(version: str) -> str:
    """Arch rejects a hyphen; an adjacent prerelease suffix sorts below stable."""
    parts = parse_tag("v" + version)
    if not parts["prerelease"]:
        return version
    upstream, _, prerelease = version.partition("-")
    return upstream + prerelease.replace(".", "")



@dataclass(frozen=True)
class Facts:
    """What a release publishes that the packaging files must repeat."""
    source: dict  # sha256 / sha1 / md5 of the tag's source tarball
    digest: str  # sha256:... multi-arch index digest of the image
    zip_sha256: str  # from the release's SHA256SUMS.txt
    date: str  # YYYY-MM-DD of publication
    notes: tuple  # headline bullets


class Tree:
    """A checkout whose edits are collected, then written once."""

    def __init__(self, root: Path):
        self.root = root
        self.pending: dict[str, str] = {}
        self.moves: list[tuple[str, str]] = []

    def read(self, relative: str) -> str:
        if relative in self.pending:
            return self.pending[relative]
        path = self.root / relative
        if not path.is_file():
            raise ReleaseError(f"{relative} is missing; the bump script's file list is out of date.")
        return path.read_text(encoding="utf-8")

    def write(self, relative: str, text: str) -> None:
        self.pending[relative] = text

    def exists(self, relative: str) -> bool:
        return relative in self.pending or (self.root / relative).is_file()

    def edit(self, relative: str, change) -> None:
        self.write(relative, change(self.read(relative)))

    def commit(self) -> list[str]:
        """Write every edit that changed a file. Returns the changed paths."""
        changed = []
        for source, target in self.moves:
            for file in sorted((self.root / source).rglob("*")):
                if file.is_file():
                    inside = file.relative_to(self.root / source).as_posix()
                    changed += [f"{source}/{inside}", f"{target}/{inside}"]
            (self.root / target).parent.mkdir(parents=True, exist_ok=True)
            (self.root / source).rename(self.root / target)
        for relative, text in sorted(self.pending.items()):
            path = self.root / relative
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
                changed.append(relative)
        return sorted(set(changed))


def detect_version(root: Path) -> str:
    """The version the packaging currently names, from the QNAP package config."""
    text = (root / QPKG).read_text(encoding="utf-8")
    match = re.search(r'^QPKG_VER="([^"]+)"$', text, re.M)
    if not match:
        raise ReleaseError(f"{QPKG} has no QPKG_VER line.")
    return match.group(1)


def swap(text: str, old: str, new: str) -> str:
    """Replace a whole version number, never part of a longer one (1.17.0 vs 1.17.01)."""
    return re.sub(rf"(?<![0-9.]){re.escape(old)}(?![0-9]|\.[0-9]|-(?:alpha|beta|rc)\.[0-9])", new, text)


def _require(text: str, pattern: str, where: str) -> None:
    if not re.search(pattern, text, re.M):
        raise ReleaseError(f"{where}: expected to find /{pattern}/ and did not.")


def _pin_digests(text: str, old: str, new: str, digest: str) -> str:
    """Move image references that pin a digest: ...:OLD@sha256:HEX and tag: "OLD@sha256:HEX"."""
    text = re.sub(rf'(romarr:){re.escape(old)}@sha256:[0-9a-f]{{64}}', rf"\g<1>{new}@{digest}", text)
    return re.sub(rf'(tag: "){re.escape(old)}@sha256:[0-9a-f]{{64}}(")', rf"\g<1>{new}@{digest}\g<2>", text)


def _bump_patch(text: str, where: str = TRUENAS_APP) -> str:
    """TrueNAS and Helm want their own catalogue/chart version raised for every app change."""
    match = re.search(r"^version: (\d+)\.(\d+)\.(\d+)$", text, re.M)
    if not match:
        raise ReleaseError(f"{where}: no catalogue 'version: X.Y.Z' line to raise.")
    major, minor, patch = match.groups()
    return text.replace(match.group(0), f"version: {major}.{minor}.{int(patch) + 1}", 1)


def _digests(version: str, source: dict) -> str:
    name = f"romarr-{version}.tar.gz"
    return (f"{name} SHA1 {source['sha1']}\n{name} SHA256 {source['sha256']}\n"
            f"{name} MD5 {source['md5']}\n")


def _release_link(text: str, old: str, new: str, sha256: str, kind: str) -> str:
    """Point a source archive reference and the checksum beside it at the new tag."""
    url = r"https://github\.com/BlizzHacker/romarr/archive/refs/tags/v"
    if kind == "flatpak":
        pattern = rf"({url}){re.escape(old)}(\.tar\.gz\n\s+sha256: )[0-9a-f]{{64}}"
    else:
        pattern = rf'(url "{url}){re.escape(old)}(\.tar\.gz"\n\s+sha256 ")[0-9a-f]{{64}}'
    _require(text, pattern, kind)
    return re.sub(pattern, rf"\g<1>{new}\g<2>{sha256}", text)


def _prepend_changelog(text: str, new: str) -> str:
    if re.match(rf"{re.escape(new)}\n", text):
        return text
    return f"{new}\n- Update ROMarr to {new}.\n\n{text}"


def _add_metainfo_release(text: str, new: str, facts: Facts) -> str:
    if f'<release version="{new}"' in text:
        return text
    marker = re.search(r"^(\s*)<releases>\n", text, re.M)
    if not marker:
        raise ReleaseError(f"{METAINFO}: no <releases> element to add the release to.")
    block = metainfo_release(new, facts.date, list(facts.notes))
    return text[: marker.end()] + block + text[marker.end():]


def _bump_winget(tree: Tree, old: str, new: str, facts: Facts) -> None:
    source, target = f"{WINGET_ROOT}/{old}", f"{WINGET_ROOT}/{new}"
    if not (tree.root / source).is_dir():
        raise ReleaseError(f"{source} is missing; there is no winget manifest to carry forward.")
    tree.moves.append((source, target))
    paths = {name: f"{target}/{name}" for name in WINGET_FILES}
    # Edits are staged under the new path, which commit() creates after the move.
    contents = {name: (tree.root / source / name).read_text(encoding="utf-8") for name in WINGET_FILES}
    for name, text in contents.items():
        text = swap(text, old, new)
        if name.endswith("installer.yaml"):
            _require(text, r"^  InstallerSha256: [0-9A-F]{64}$", name)
            text = re.sub(r"^(  InstallerSha256: )[0-9A-F]{64}$", rf"\g<1>{facts.zip_sha256.upper()}", text, flags=re.M)
            text = re.sub(r"^(ReleaseDate: ).*$", rf"\g<1>{facts.date}", text, flags=re.M)
        if name.endswith("locale.en-US.yaml"):
            _require(text, r"^ReleaseNotes: \|-\n(?:  .*\n)+ReleaseNotesUrl:", name)
            text = re.sub(r"^(ReleaseNotes: \|-\n)(?:  .*\n)+(?=ReleaseNotesUrl:)",
                          lambda m: m.group(1) + winget_notes(list(facts.notes)), text, flags=re.M)
        tree.write(paths[name], text)


def _channel_checksums(facts: Facts) -> tuple[tuple[str, str, str], ...]:
    """Hash positions in the new manifests, paired with their release inputs."""
    source = facts.source["sha256"]
    sri = "sha256-" + base64.b64encode(bytes.fromhex(source)).decode("ascii")
    windows = facts.zip_sha256.lower()
    return (
        (AUR, r"^sha256sums=\('([0-9a-f]{64})'", source),
        (AUR_INFO, r"^\tsha256sums = ([0-9a-f]{64})$", source),
        (NIX, r'^\s*hash = "(sha256-[A-Za-z0-9+/]+=?)";$', sri),
        (SCOOP, r'^\s*"hash": "([0-9a-f]{64})",$', windows),
        (CHOCO_INSTALL, r"^\s*Checksum64 = '([0-9a-f]{64})'$", windows),
    )


def _bump_channel_checksums(tree: Tree, facts: Facts) -> None:
    for relative, pattern, checksum in _channel_checksums(facts):
        text = tree.read(relative)
        match = re.search(pattern, text, re.M)
        if not match:
            raise ReleaseError(f"{relative}: package checksum is missing")
        start, end = match.span(1)
        tree.write(relative, text[:start] + checksum + text[end:])


def bump(root: Path, new: str, facts: Facts, old: str | None = None) -> list[str]:
    """Move every package from ``old`` (default: what the tree names) to ``new``.

    Returns the changed paths; an empty list means the tree already names
    ``new`` and nothing was touched, so re-running is safe.
    """
    old = old or detect_version(root)
    if old == new:
        return []
    tree = Tree(root)
    for relative in VERSIONED:
        tree.edit(relative, lambda text: swap(_pin_digests(text, old, new, facts.digest), old, new))
    # The upstream tag/archive and Arch's pkgver are distinct for pre-releases.
    for relative, pattern in ((AUR, r"^(pkgver=)\S+$"), (AUR_INFO, r"^(\tpkgver = )\S+$")):
        tree.edit(relative, lambda text: re.sub(pattern, lambda m: m[1] + aur_pkgver(new), text, count=1, flags=re.M))
    for relative in OPTIONAL:
        if tree.exists(relative):
            tree.edit(relative, lambda text: swap(text, old, new))
    tree.edit(TRUENAS_APP, _bump_patch)
    # Optional: the release rehearsal runs this script against the default
    # branch, which may not have the chart yet.
    if tree.exists(HELM_CHART):
        tree.edit(HELM_CHART, lambda text: _bump_patch(
            re.sub(rf'^(appVersion: "){re.escape(old)}(")$', rf"\g<1>{new}\g<2>", text, flags=re.M),
            HELM_CHART))
    tree.write(DIGESTS, _digests(new, facts.source))
    tree.edit(FLATPAK, lambda text: _release_link(text, old, new, facts.source["sha256"], "flatpak"))
    tree.edit(FORMULA, lambda text: _release_link(text, old, new, facts.source["sha256"], "formula"))
    tree.edit(METAINFO, lambda text: _add_metainfo_release(text, new, facts))
    tree.edit(ASUSTOR_LOG, lambda text: _prepend_changelog(text, new))
    _bump_winget(tree, old, new, facts)
    _bump_channel_checksums(tree, facts)
    return tree.commit()


def _first(text: str, pattern: str) -> str | None:
    match = re.search(pattern, text, re.M)
    return match.group(1) if match else None


def verify(root: Path, version: str, facts: Facts | None = None) -> list[str]:
    """Problems that make the packaging disagree with ``version`` (empty when consistent).

    Without ``facts`` this is the offline check: every file names the version
    and nothing else still points at an older release. With ``facts`` it also
    compares each repeated checksum and digest with what the release published.
    """
    tree = Tree(root)
    problems: list[str] = []

    def expect(relative: str, pattern: str, label: str, expected: str = version) -> str | None:
        try:
            found = _first(tree.read(relative), pattern)
        except ReleaseError as error:
            problems.append(str(error))
            return None
        if found != expected:
            problems.append(f"{relative}: {label} is {found}, expected {expected}")
        return found

    expect(QPKG, r'^QPKG_VER="([^"]+)"$', "QPKG_VER")
    expect("packaging/asustor/apk/CONTROL/config.json", r'"version": "([^"]+)"', "version")
    expect("homeassistant/romarr/config.yaml", r'^version: "([^"]+)"$', "version")
    expect("packaging/umbrel/romarr/umbrel-app.yml", r'^version: "([^"]+)"$', "version")
    expect(TRUENAS_APP, r"^app_version: (\S+)$", "app_version")
    if tree.exists(HELM_CHART):
        expect(HELM_CHART, r'^appVersion: "([^"]+)"$', "appVersion")
    expect("packaging/synology/spksrc/cross/romarr/Makefile", r"^PKG_VERS = (\S+)$", "PKG_VERS")
    expect("packaging/synology/spksrc/spk/romarr/Makefile", r"^SPK_VERS = (\S+)$", "SPK_VERS")
    expect(FLATPAK, r"archive/refs/tags/v(\S+?)\.tar\.gz", "source tag")
    expect(FORMULA, r"archive/refs/tags/v(\S+?)\.tar\.gz", "source tag")
    expect(ASUSTOR_LOG, r"\A(\S+)\n", "top changelog entry")
    expect(METAINFO, r'<release version="([^"]+)"', "newest <release>")
    expect(AUR, r"^pkgver=(\S+)$", "Arch package version", aur_pkgver(version))
    expect(AUR_INFO, r"^\tpkgver = (\S+)$", "Arch package version", aur_pkgver(version))
    expect(AUR, r"^_upstream_version=(\S+)$", "upstream source version")
    expect(AUR_INFO, r"refs/tags/v(\S+?)\.tar\.gz", "upstream source tag")
    for path, pattern in (
        (NIX, r'^\s*version = "([^"]+)";$'), (SCOOP, r'"version": "([^"]+)"'),
        (CHOCO_SPEC, r"<version>([^<]+)</version>"),
        (CHOCO_INSTALL, r"/releases/download/v([^/]+)/"),
        (COSMOS, r"ghcr\.io/blizzhacker/romarr:([^@]+)@"),
    ):
        expect(path, pattern, "package version")
    manifests = root / WINGET_ROOT / version
    for name in WINGET_FILES:
        if not (manifests / name).is_file():
            problems.append(f"{WINGET_ROOT}/{version}/{name} is missing")
        else:
            expect(f"{WINGET_ROOT}/{version}/{name}", r"^PackageVersion: (\S+)$", "PackageVersion")
    problems += _stale_references(root, version)
    if facts is not None:
        problems += _check_facts(tree, version, facts)
    return problems


def _stale_references(root: Path, version: str) -> list[str]:
    """References to some other release anywhere under packaging/ or homeassistant/."""
    problems = []
    for top in SCAN_ROOTS:
        for path in sorted((root / top).rglob("*")):
            relative = path.relative_to(root).as_posix()
            if not path.is_file() or path.suffix not in _SCAN_SUFFIXES or relative in HISTORICAL:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for pattern in _REFERENCES:
                for found in sorted(set(pattern.findall(text))):
                    if found != version:
                        problems.append(f"{relative}: still points at {found}, not {version}")
    return problems


def _check_facts(tree: Tree, version: str, facts: Facts) -> list[str]:
    problems = []
    sha = facts.source["sha256"]
    for relative, pattern in ((FLATPAK, r"^\s+sha256: ([0-9a-f]{64})$"), (FORMULA, r'^\s+sha256 "([0-9a-f]{64})"$')):
        if (found := _first(tree.read(relative), pattern)) != sha:
            problems.append(f"{relative}: source sha256 is {found}, the tag's tarball is {sha}")
    expected = _digests(version, facts.source)
    if tree.read(DIGESTS) != expected:
        problems.append(f"{DIGESTS}: does not match the tag's tarball checksums")
    for relative in ("packaging/umbrel/romarr/docker-compose.yml",
                     "packaging/truenas/ix-dev/community/romarr/ix_values.yaml", COSMOS):
        if facts.digest not in tree.read(relative):
            problems.append(f"{relative}: image digest is not {facts.digest}")
    cosmos_image = _first(tree.read(COSMOS), r'"image": "(ghcr\.io/blizzhacker/romarr:[^"]+)"')
    if cosmos_image != f"ghcr.io/blizzhacker/romarr:{version}@{facts.digest}":
        problems.append(f"{COSMOS}: exact image tag and digest disagree with published release")
    expected_zip = f"https://github.com/BlizzHacker/romarr/releases/download/v{version}/ROMarr-{version}-win-x64.zip"
    for relative, pattern in ((SCOOP, r'^\s*"url": "([^"]+)",?$'),
                              (CHOCO_INSTALL, r"^\s*Url64bit = '([^']+)'$")):
        if _first(tree.read(relative), pattern) != expected_zip:
            problems.append(f"{relative}: exact Windows ZIP URL disagrees with published release")
    for relative, pattern, checksum in _channel_checksums(facts):
        if _first(tree.read(relative), pattern) != checksum:
            problems.append(f"{relative}: checksum disagrees with published release")
    installer = f"{WINGET_ROOT}/{version}/MoveWeight.ROMarr.installer.yaml"
    if (found := _first(tree.read(installer), r"^  InstallerSha256: (\S+)$")) != facts.zip_sha256.upper():
        problems.append(f"{installer}: InstallerSha256 is {found}, SHA256SUMS.txt says {facts.zip_sha256.upper()}")
    if (found := _first(tree.read(installer), r"^ReleaseDate: (\S+)$")) != facts.date:
        problems.append(f"{installer}: ReleaseDate is {found}, the release was published {facts.date}")
    return problems
