"""Emulators kept on your own server, installed on your other ROMarrs.

Many people keep a folder of emulators beside their games -- a RomM library
often has an ``emulators`` folder of portable Windows builds next to
``roms`` and ``bios``. When a linked ROMarr (your Windows desktop, say) needs
DuckStation, it should be able to take the copy already on your server rather
than fetch it from the internet again, and land it where ROMarr's own
emulator installs go so the system setup and launcher find it.

Owner's side: `shared_entries` lists what is in that folder, one entry per
package (a folder, an archive, a portable executable). Sharing it is a
separate per-friend switch (`Peer.share_emulators`), off by default.

Receiving side: `install_package` unpacks one downloaded package into
``tools/emulators/<slug>/peer-<id>/app`` with a ``romarr-install.json``
receipt, the same shape `EmulatorHub.install` writes, so everything that looks
for an installed emulator already knows where to look. Installer programs
(``setup.exe``, ``.msi``) are never run: ROMarr installs portable builds only,
and says so.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path

#: Archive and program suffixes an emulator package can arrive as.
ARCHIVES = (".zip", ".7z", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2")
PROGRAMS = (".exe", ".appimage")
INSTALLERS = (".msi", ".msix", ".dmg", ".pkg", ".deb", ".rpm")

#: Folders that group packages by host rather than being one.
_HOST_FOLDERS = {"windows", "win", "win64", "win32", "linux", "mac", "macos", "osx",
                 "x64", "x86_64", "arm64"}

#: Largest emulator package a friend may hand over (RPCS3 and Xenia with
#: their extras run to a few hundred MB; this leaves room for a bundled set).
MAX_PACKAGE = 4 * 1024 ** 3


def _suffix(name: str) -> str:
    low = name.casefold()
    for ext in sorted(ARCHIVES + PROGRAMS + INSTALLERS, key=len, reverse=True):
        if low.endswith(ext):
            return ext
    return ""


def known_slugs() -> list[str]:
    """Emulators ROMarr can set up, longest name first so `dosbox-x` beats `dosbox`."""
    from .runtime_setup import BINARY_HINTS

    return sorted(BINARY_HINTS, key=len, reverse=True)


_ALIASES = {"ryujinx": "ryubing", "citra": "azahar", "lime3ds": "azahar",
            "dosbox": "dosbox-staging", "mupen64plus": "rmg", "mesen2": "mesen"}


def guess_slug(name: str) -> str:
    """Which emulator a package is, from its name, or ""."""
    low = re.sub(r"[\s_]+", "-", str(name or "").casefold())
    for slug in known_slugs():
        if re.search(rf"(^|[^a-z0-9]){re.escape(slug)}([^a-z]|$)", low):
            return slug
    for alias, slug in _ALIASES.items():
        if re.search(rf"(^|[^a-z0-9]){re.escape(alias)}([^a-z]|$)", low):
            return slug
    return ""


def guess_host(name: str) -> str:
    """The system a package is built for, from its name, or ""."""
    low = str(name or "").casefold()
    if low.endswith((".exe", ".msi", ".msix")) or re.search(r"(^|[^a-z])(win(dows)?|win64|win32|msvc)([^a-z]|$)", low):
        return "windows"
    if low.endswith((".appimage", ".deb", ".rpm")) or "linux" in low:
        return "linux"
    if low.endswith((".dmg", ".pkg")) or re.search(r"(^|[^a-z])(mac(os)?|osx|darwin)([^a-z]|$)", low):
        return "macos"
    return ""


def this_host() -> str:
    """The host this ROMarr runs on, in `guess_host`'s words."""
    import platform

    system = platform.system().casefold()
    return {"windows": "windows", "darwin": "macos"}.get(system, "linux")


def find_folder(roots, override: str = "", name: str = "emulators") -> Path | None:
    """The folder to share: the configured one, or `<name>/` (``emulators``
    or ``bios``) at the top of a library or beside it, any capitalisation."""
    if override:
        path = Path(override)
        return path.resolve() if path.is_dir() and not path.is_symlink() else None
    for root in roots or ():
        root = Path(root)
        candidates = [root, root.parent]
        for base in candidates:
            try:
                for child in base.iterdir():
                    if child.name.casefold() == name and child.is_dir() and not child.is_symlink():
                        return child.resolve()
            except OSError:
                continue
    return None


def _package_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for dirpath, _, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


def shared_entries(folder: Path | None) -> list[dict]:
    """Every emulator package in `folder`, as rows a friend can pick from.

    A package is a top-level folder, archive or program. A folder that only
    groups packages by host (``windows/``) or holds several unrelated
    packages is looked into one level. Links are never followed.
    """
    if folder is None or not folder.is_dir():
        return []
    rows: list[dict] = []

    def add(path: Path, rel: str) -> None:
        kind = "folder" if path.is_dir() else (
            "installer" if _suffix(path.name) in INSTALLERS else
            "archive" if _suffix(path.name) in ARCHIVES else
            "program" if _suffix(path.name) in PROGRAMS else "")
        if not kind:
            return
        rows.append({"entry": rel, "name": path.name, "kind": kind,
                     "slug": guess_slug(rel), "host": guess_host(rel),
                     "bytes": _package_size(path)})

    try:
        top = sorted(folder.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return []
    for child in top:
        if child.is_symlink() or child.name.startswith("."):
            continue
        if child.is_dir() and (child.name.casefold() in _HOST_FOLDERS or not guess_slug(child.name)):
            try:
                inner = sorted(child.iterdir(), key=lambda p: p.name.casefold())
            except OSError:
                continue
            for item in inner:
                if not item.is_symlink() and not item.name.startswith("."):
                    add(item, f"{child.name}/{item.name}")
            continue
        add(child, child.name)
    return rows[:2000]


def entry_path(folder: Path | None, entry: str) -> Path | None:
    """The package a friend asked for, if it is one `shared_entries` lists.

    The request names an entry; this never treats it as a path. It is looked
    up among the listed entries, so nothing outside the folder can be named.
    """
    if folder is None:
        return None
    for row in shared_entries(folder):
        if row["entry"] == entry and row["kind"] != "installer":
            path = folder.joinpath(*entry.split("/"))
            if path.resolve().is_relative_to(folder) and not path.is_symlink():
                return path
    return None


def _find_binary(app: Path, slug: str) -> Path | None:
    from .runtime_setup import BINARY_HINTS, RuntimeSetupManager

    hints = BINARY_HINTS.get(slug, (f"{slug}.exe", slug))
    return RuntimeSetupManager._match_binary_in_dir(app, hints)


def install_package(data_dir: Path, staged: Path, *, entry: str, slug: str,
                    friend: str, digest: str, scanner=None) -> dict:
    """Install one downloaded emulator package as a ROMarr-managed emulator.

    `staged` is the package as it arrived (a folder, an archive or a program).
    The result lands in ``tools/emulators/<slug>/peer-<digest>/`` atomically:
    it is built in a temporary folder and renamed into place, so a failure
    leaves nothing half-installed for the launcher to find.
    """
    from . import emulators
    from .runtime_setup import BINARY_HINTS, RuntimeSetupManager

    if slug not in BINARY_HINTS:
        raise ValueError(f"ROMarr cannot tell which emulator {entry!r} is; "
                         "name the file or folder after the emulator, such as duckstation.zip")
    staged = Path(staged)
    suffix = _suffix(staged.name)
    if suffix in INSTALLERS or re.search(r"(setup|installer|install)[^/]*\.exe$", staged.name, re.IGNORECASE):
        raise ValueError(f"{entry} is an installer program. ROMarr installs portable "
                         "emulators only and does not run installers; run it yourself")
    safe_slug = emulators._component(slug)
    parent = Path(data_dir) / "tools" / "emulators" / safe_slug
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / f"peer-{re.sub(r'[^0-9a-f]', '', digest.lower())[:12] or 'local'}"
    if destination.is_dir() and (destination / "romarr-install.json").is_file():
        found = _find_binary(destination / "app", safe_slug)
        return {"ok": True, "already_installed": True, "slug": safe_slug,
                "path": str(destination / "app"), "binary": str(found or "")}
    stage = Path(tempfile.mkdtemp(prefix=".install-", dir=parent))
    try:
        app = stage / "app"
        app.mkdir()
        if scanner:
            scanner(staged)
        if staged.is_dir():
            shutil.copytree(staged, app, dirs_exist_ok=True, symlinks=False)
        elif suffix == ".7z":
            RuntimeSetupManager(Path(data_dir))._extract_7z(staged, app)
        elif suffix in ARCHIVES:
            emulators._extract(staged, app)
        elif suffix in PROGRAMS:
            shutil.copy2(staged, app / staged.name)
            if suffix == ".appimage":
                (app / staged.name).chmod(0o755)
        else:
            raise ValueError(f"{entry} is not an emulator package ROMarr can install")
        # One folder wrapping everything is unwrapped, as people zip them.
        inner = [p for p in app.iterdir()]
        if len(inner) == 1 and inner[0].is_dir() and not inner[0].is_symlink():
            holder = inner[0]
            for item in list(holder.iterdir()):
                shutil.move(str(item), app / item.name)
            holder.rmdir()
        if scanner:
            scanner(app)
        binary = _find_binary(app, safe_slug)
        if binary is None:
            raise ValueError(f"no {safe_slug} program was found inside {entry}")
        record = {"project": safe_slug, "tag": "from " + friend, "asset": entry,
                  "sha256": digest, "source": f"linked ROMarr: {friend}"}
        (stage / "romarr-install.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        if destination.exists():
            shutil.rmtree(destination)
        os.replace(stage, destination)
        return {"ok": True, "slug": safe_slug, "path": str(destination / "app"),
                "binary": str(destination / "app" / binary.relative_to(app)),
                "method": "linked_romarr", "friend": friend}
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


# -- BIOS ---------------------------------------------------------------------


def bios_names() -> set[str]:
    """Every BIOS file name a ROMarr system setup knows to ask for, casefolded."""
    from .presets import SYSTEM_PROFILES

    return {str(b).casefold() for prof in SYSTEM_PROFILES.values()
            for b in (*prof.get("required_bios", ()), *prof.get("optional_bios", ()))}


def _folder_platform(name: str) -> str:
    """The platform a BIOS sub-folder is named for (RomM slugs, any spelling)."""
    from .platforms import resolve

    raw = str(name or "").strip()
    for candidate in (raw, raw.replace("-", ""), raw.replace("_", "-"), raw.replace("-", " ")):
        platform = resolve(candidate) if candidate else None
        if platform is not None:
            return platform.slug
    return ""


def bios_file(folder: Path | None, name: str, platform: str = "") -> Path | None:
    """One named BIOS file in a BIOS folder, or None.

    Only names a system setup asks for can be fetched, so this cannot be used
    to read arbitrary files: the request is a name, looked up in a bounded
    walk, never a path. BIOS folders are usually one sub-folder per platform
    (RomM's ``bios/<platform>/<file>``, often on a network share); when the
    same file name is in several, the one in the folder for `platform` wins.
    """
    from .platforms import resolve

    wanted = str(name or "").casefold()
    if folder is None or not wanted or wanted not in bios_names() or "/" in wanted or "\\" in wanted:
        return None
    try:
        root = folder.resolve()
    except OSError:
        return None
    target = resolve(platform) if platform else None
    target_slug = target.slug if target is not None else ""
    base_depth = len(folder.parts)
    found: list[tuple[int, Path]] = []
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        here = Path(dirpath)
        if len(here.parts) - base_depth >= 3:
            dirnames[:] = []
        dirnames.sort(key=str.casefold)
        for fname in sorted(filenames, key=str.casefold):
            if fname.casefold() != wanted:
                continue
            path = here / fname
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
                    continue
                if not path.resolve().is_relative_to(root):
                    continue
            except OSError:
                continue
            rel = here.relative_to(folder).parts
            owners = {_folder_platform(part) for part in rel} - {""}
            rank = 0 if target_slug and target_slug in owners else (1 if not owners else 2)
            found.append((rank, path))
    if not found:
        return None
    return min(found, key=lambda item: item[0])[1]


def configure_for(data_dir: Path, slug: str) -> list[str]:
    """Write ROMarr's ready-to-play settings for every system this emulator runs.

    A system that already has settings (set up by hand or earlier) is left
    alone; only systems with none get the recommended preset, so installing
    an emulator never overwrites somebody's own configuration.
    """
    from . import presets

    configured = []
    for platform_slug, profile in presets.SYSTEM_PROFILES.items():
        uses = (profile.get("standalone_emulator") == slug
                or (slug == "retroarch" and profile.get("libretro_core")
                    and profile.get("preferred_mode") == "retroarch"))
        if not uses:
            continue
        receipt = Path(data_dir) / "tools" / "presets" / f"system-{profile.get('platform', platform_slug)}.json"
        if receipt.is_file():
            continue
        try:
            presets.apply_preset(Path(data_dir), platform_slug,
                                 emulator_override=None if slug == "retroarch" else slug)
        except (OSError, ValueError, KeyError):
            continue
        configured.append(str(profile.get("platform", platform_slug)))
    return configured
