"""Per-device ROM and BIOS folders built from a RomM library.

A projection is a folder laid out for one handheld OS, built from what RomM
holds. ROMs are hardlinked from the library, so a 300 GB projection costs no
extra disk: the device folder and the library are the same bytes under two
names. BIOS files are downloaded from RomM's firmware API and checked against
the MD5 RomM recorded, so a BIOS folder is a verified copy and the library's
own firmware is never touched.

Both are plan-then-apply. ``plan_roms`` and ``plan_bios`` say exactly what
would be added, replaced and removed; ``apply_roms`` and ``apply_bios`` do it.
Only files a projection made itself are ever replaced or removed: each target
keeps a manifest of what it wrote, and anything else in the folder (a
gamelist, scraped art, saves, a protected launcher folder) is left as it is.

Selection follows RetroBridge's model (credited in ``builtin_plugins``):

* Step A -- platforms: all, only some, or all but some.
* Step B -- collections, as OR-ed blocks of "in all of these, in none of
  those". With no blocks every ROM from step A is kept. The blocks can also
  reach across the whole catalogue instead of only step A's platforms.
* Arcade -- RomM 5.5+ files arcade romsets by emulator family
  (``roms/fbneo/cps1/sf2.zip``). Each family/subfolder is a source that can be
  switched off or sent to its own device folder; when two sources give the
  same file to one folder, a priority list (or a per-file choice) decides.
* Multi-disc -- flat, one folder per game (optionally named ``Game.m3u`` for
  ES-DE), or an ``.m3u`` at the system root with the discs tucked into a
  hidden folder.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from .handheld_profiles import ALWAYS_PROTECTED, is_protected, safe_folder

ROM_MANIFEST = ".handheld-manifest.json"
BIOS_MANIFEST = ".handheld-bios-manifest.json"
TEMP_SUFFIX = ".hs-tmp"

ARCADE_PLATFORMS = frozenset({"arcade", "fbneo", "fba", "mame", "mame-advmame",
                              "neogeomvs", "neogeoaes", "cps1", "cps2", "cps3"})

#: Files that start a game from a multi-file folder, best first.
DISC_SUFFIXES = (".m3u", ".cue", ".gdi", ".ccd", ".chd", ".iso", ".cso", ".pbp", ".rvz", ".img")
LAYOUTS = ("flat", "folder", "folder-m3u", "m3u-root")
DEFAULT_DISC_DIR = ".discs"
_JUNK = frozenset({".ds_store", "thumbs.db", "desktop.ini"})


class Cancelled(Exception):
    """The operator stopped the job."""


@dataclass
class Plan:
    """What a projection would change in one target folder."""

    target: Path
    #: relative dest -> source path (hardlinks) or text (playlists).
    links: dict[str, str] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    adds: list[str] = field(default_factory=list)
    updates: list[str] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    unchanged: int = 0
    warnings: list[str] = field(default_factory=list)
    missing_on_disk: list[str] = field(default_factory=list)
    homonyms: list[dict] = field(default_factory=list)
    selected: int = 0

    def report(self, limit: int = 200) -> dict:
        return {"target": str(self.target), "selected": self.selected,
                "adds": len(self.adds), "updates": len(self.updates),
                "deletes": len(self.deletes), "unchanged": self.unchanged,
                "add_list": self.adds[:limit], "update_list": self.updates[:limit],
                "delete_list": self.deletes[:limit], "warnings": self.warnings[:limit],
                "missing_on_disk": self.missing_on_disk[:limit],
                "homonyms": self.homonyms[:limit]}


# -- selection ----------------------------------------------------------------


def platform_keys(rom: dict) -> list[str]:
    """The names a ROM's platform goes by, most specific first."""
    keys = []
    for value in (rom.get("platform_slug"), rom.get("platform_fs_slug")):
        value = str(value or "").strip().lower()
        if value and value not in keys:
            keys.append(value)
    return keys


def in_step_a(rom: dict, platforms: dict | None) -> bool:
    platforms = platforms or {}
    mode = platforms.get("mode") or "all"
    chosen = {str(s).lower() for s in platforms.get("slugs") or []}
    hit = bool(chosen.intersection(platform_keys(rom)))
    if mode == "include":
        return hit
    if mode == "exclude":
        return not hit
    return True


def dnf_match(member_of: set[str], blocks: list[dict]) -> bool:
    """OR of blocks; a block holds when the ROM is in all ``all`` and no ``none``."""
    for block in blocks or []:
        need = {str(k) for k in block.get("all") or []}
        avoid = {str(k) for k in block.get("none") or []}
        if not need and not avoid:
            continue
        if need <= member_of and not (avoid & member_of):
            return True
    return False


def membership(collections: list[dict]) -> dict[int, set[str]]:
    """rom id -> the collection keys (``manual:3``, and the bare name) it is in."""
    out: dict[int, set[str]] = {}
    for col in collections or []:
        keys = {str(col.get("key") or ""), str(col.get("id") or ""), str(col.get("name") or "")}
        keys.discard("")
        for rom_id in col.get("rom_ids") or []:
            out.setdefault(int(rom_id), set()).update(keys)
    return out


def select_roms(roms: list[dict], collections: list[dict], preset: dict) -> list[dict]:
    """Steps A and B."""
    blocks = [b for b in (preset.get("collections") or {}).get("blocks") or []
              if (b.get("all") or b.get("none"))]
    across_catalog = (preset.get("collections") or {}).get("scope") == "catalog"
    member = membership(collections)
    chosen = []
    for rom in roms:
        groups = member.get(int(rom.get("id") or 0), set())
        if across_catalog and blocks:
            keep = dnf_match(groups, blocks)
        else:
            keep = in_step_a(rom, preset.get("platforms")) and (
                not blocks or dnf_match(groups, blocks))
        if keep:
            chosen.append(rom)
    return chosen


# -- where a ROM lives and where it goes --------------------------------------


def rom_source_path(library_root: Path, rom: dict) -> Path | None:
    """The ROM's file or folder in the library, or None if neither layout has it."""
    fs_path = str(rom.get("fs_path") or "").strip("/")
    name = str(rom.get("fs_name") or "")
    if not name or ".." in PurePosixPath(fs_path).parts or "/" in name or name in (".", ".."):
        return None
    candidates = [library_root / fs_path / name]
    if fs_path.startswith("roms/"):
        candidates.append(library_root / fs_path[5:] / name)
    else:
        candidates.append(library_root / "roms" / fs_path / name)
    for path in candidates:
        if path.exists():
            return path
    return None


def arcade_source(rom: dict) -> str:
    """``fbneo`` or ``fbneo/cps1``: the family and any subfolders under it."""
    parts = [p for p in str(rom.get("fs_path") or "").strip("/").split("/") if p]
    if parts and parts[0] == "roms":
        parts = parts[1:]
    if len(parts) >= 2 and parts[1] == "roms":  # RomM structure B: <platform>/roms/...
        parts = [parts[0]] + parts[2:]
    keys = platform_keys(rom)
    # The folder RomM filed the set under names the emulator family; the
    # platform slug can be the generic ``arcade`` for every family.
    for index, part in enumerate(parts):
        if part.lower() in keys:
            return "/".join([part.lower()] + parts[index + 1:])
    return keys[-1] if keys else (parts[0].lower() if parts else "")


def target_folder(rom: dict, mapping: dict[str, str], preset: dict) -> str | None:
    """The system folder on the device, or None when nothing maps it."""
    arcade = preset.get("arcade") or {}
    keys = platform_keys(rom)
    if keys and (keys[0] in ARCADE_PLATFORMS or (len(keys) > 1 and keys[1] in ARCADE_PLATFORMS)):
        source = arcade_source(rom)
        setting = (arcade.get("sources") or {}).get(source) or {}
        if setting.get("enabled") is False:
            return None
        if setting.get("target"):
            return str(setting["target"])
        family, _, rest = source.lower().partition("/")
        for candidate in (source.lower(), f"{family}/{rest.split('/')[0]}" if rest else "", family):
            if candidate and candidate in mapping:
                return mapping[candidate]
    for key in keys:
        if key in mapping:
            return mapping[key]
    return None


def _disc_files(folder: Path) -> list[Path]:
    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.name.lower() not in _JUNK
                   and not any(part.startswith(".") for part in p.relative_to(folder).parts))
    playlists = [p for p in files if p.suffix.lower() == ".m3u"]
    if playlists:
        return playlists[:1]
    for suffix in DISC_SUFFIXES[1:]:
        hits = [p for p in files if p.suffix.lower() == suffix]
        if hits:
            return hits
    return []


def _m3u(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def _game_entries(src: Path, folder: str, layout: str, disc_dir: str) -> tuple[dict, dict]:
    """(links, texts) for one game: relative destination -> source / playlist."""
    links: dict[str, str] = {}
    texts: dict[str, str] = {}
    if src.is_file():
        links[f"{folder}/{src.name}"] = str(src)
        return links, texts
    files = sorted(p for p in src.rglob("*") if p.is_file() and p.name.lower() not in _JUNK)
    discs = _disc_files(src)
    has_playlist = bool(discs) and discs[0].suffix.lower() == ".m3u"
    name = src.name
    if layout == "flat":
        for path in files:
            links[f"{folder}/{path.name}"] = str(path)
        if len(discs) > 1 and not has_playlist:
            texts[f"{folder}/{name}.m3u"] = _m3u([d.name for d in discs])
    elif layout in ("folder", "folder-m3u"):
        game_dir = f"{name}.m3u" if layout == "folder-m3u" and not name.lower().endswith(".m3u") else name
        for path in files:
            links[f"{folder}/{game_dir}/{path.relative_to(src).as_posix()}"] = str(path)
        if layout == "folder-m3u" and not has_playlist and discs:
            texts[f"{folder}/{game_dir}/{name}.m3u"] = _m3u(
                [d.relative_to(src).as_posix() for d in discs])
    else:  # m3u-root
        for path in files:
            links[f"{folder}/{disc_dir}/{name}/{path.relative_to(src).as_posix()}"] = str(path)
        if discs:
            if has_playlist:
                entries = [line.strip() for line in discs[0].read_text(
                    encoding="utf-8", errors="replace").splitlines() if line.strip()]
                prefix = discs[0].parent.relative_to(src).as_posix()
                entries = [f"{disc_dir}/{name}/{prefix + '/' if prefix != '.' else ''}{e}"
                           for e in entries]
            else:
                entries = [f"{disc_dir}/{name}/{d.relative_to(src).as_posix()}" for d in discs]
            texts[f"{folder}/{name}.m3u"] = _m3u(entries)
    return links, texts


def read_manifest(path: Path) -> dict:
    """A projection's manifest, keeping only entries that stay inside it.

    The manifest says which files a projection may replace or remove, so an
    entry that climbs out of the folder (``../``) or is absolute is dropped:
    a hand-edited manifest must never point a delete outside the projection.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    files = data.get("files")
    if isinstance(files, dict):
        data["files"] = {k: v for k, v in files.items() if isinstance(k, str) and _inside(k)}
    return data


def _inside(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    return bool(rel) and not rel.startswith(("/", "\\")) and ":" not in parts[0] and all(
        p not in ("", ".", "..") for p in parts)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def plan_roms(roms: list[dict], collections: list[dict], *, library_root: Path,
              target: Path, mapping: dict[str, str], preset: dict,
              protected: list[str], cancel: threading.Event | None = None) -> Plan:
    """Everything a ROM projection would do, without touching the disk."""
    library_root, target = Path(library_root), Path(target)
    plan = Plan(target=target)
    layout = preset.get("multidisc") if preset.get("multidisc") in LAYOUTS else "folder"
    disc_dir = str(preset.get("disc_dir") or DEFAULT_DISC_DIR)
    if not safe_folder(disc_dir):
        disc_dir = DEFAULT_DISC_DIR
    arcade = preset.get("arcade") or {}
    priority = [str(s) for s in arcade.get("priority") or []]
    overrides = {str(k).lower(): str(v) for k, v in (arcade.get("overrides") or {}).items()}
    chosen = select_roms(roms, collections, preset)
    plan.selected = len(chosen)
    owner: dict[str, tuple[str, int]] = {}  # dest -> (source id, rom id)
    unmapped: set[str] = set()
    for rom in chosen:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        folder = target_folder(rom, mapping, preset)
        if folder is None:
            keys = platform_keys(rom)
            if keys and keys[0] not in ARCADE_PLATFORMS:
                unmapped.add(keys[0])
            continue
        if not safe_folder(folder):
            plan.warnings.append(f"{folder!r} is not a safe device folder; skipped")
            continue
        if is_protected(folder.split("/")[0], protected):
            plan.warnings.append(f"{folder} is a protected folder; nothing is written there")
            continue
        src = rom_source_path(library_root, rom)
        if src is None:
            plan.missing_on_disk.append(f"{rom.get('fs_path')}/{rom.get('fs_name')}")
            continue
        links, texts = _game_entries(src, folder, layout, disc_dir)
        source = arcade_source(rom)
        for dest, path in links.items():
            prior = owner.get(dest.lower())
            if prior is not None and prior[1] != rom.get("id"):
                filename = dest.rsplit("/", 1)[-1].lower()
                wanted = overrides.get(filename)
                rank = {s: i for i, s in enumerate(priority)}
                keep_new = (wanted == source) if wanted else (
                    rank.get(source, len(rank)) < rank.get(prior[0], len(rank)))
                plan.homonyms.append({"file": dest, "sources": sorted({prior[0], source}),
                                      "kept": source if keep_new else prior[0]})
                if not keep_new:
                    continue
                plan.links = {k: v for k, v in plan.links.items() if k.lower() != dest.lower()}
            owner[dest.lower()] = (source, rom.get("id"))
            plan.links[dest] = path
        plan.texts.update(texts)
    if unmapped:
        plan.warnings.append("No device folder for: " + ", ".join(sorted(unmapped)))

    previous = read_manifest(target / ROM_MANIFEST).get("files") or {}
    for dest, path in sorted(plan.links.items()):
        current = target / dest
        if not current.exists():
            plan.adds.append(dest)
        elif _same_file(current, Path(path)):
            plan.unchanged += 1
        elif ((previous.get(dest) or {}).get("kind") == "copy"
              and (previous.get(dest) or {}).get("src") == path
              and _copy_is_current(current, Path(path))):
            plan.unchanged += 1
        elif dest in previous:
            plan.updates.append(dest)
        else:
            plan.warnings.append(f"{dest} exists and was not made by Handheld Sync; left as it is")
    for dest, text in sorted(plan.texts.items()):
        current = target / dest
        if not current.exists():
            plan.adds.append(dest)
        else:
            try:
                same = current.read_text(encoding="utf-8") == text
            except OSError:
                same = False
            if same:
                plan.unchanged += 1
            elif dest in previous:
                plan.updates.append(dest)
            else:
                plan.warnings.append(f"{dest} exists and was not made by Handheld Sync; left as it is")
    wanted = {d.lower() for d in (*plan.links, *plan.texts)}
    for dest in sorted(previous):
        if dest.lower() not in wanted and not is_protected(dest.split("/")[0], protected):
            if (target / dest).exists() or (target / dest).is_symlink():
                plan.deletes.append(dest)
    return plan


def _confine(root: Path, path: Path) -> Path:
    """``path`` if no symlinked folder between ``root`` and it leads elsewhere.

    ``_inside`` only checks the text of a relative path; a folder inside the
    projection that is a symlink to somewhere else would still let a write or
    a delete land outside it. So the nearest folder of ``path`` that exists is
    resolved and must sit inside the resolved ``root`` before anything is
    created, written or removed there.
    """
    real_root = root.resolve()
    probe = path.parent
    while not probe.exists() and probe != probe.parent and probe != root:
        probe = probe.parent
    real = probe.resolve()
    if real != real_root and real_root not in real.parents:
        raise OSError(errno.EPERM, "goes through a linked folder outside the projection")
    return path


def _fresh_tmp(dest: Path) -> Path:
    """The temp file beside ``dest``, removed first so nothing old is followed."""
    tmp = dest.with_name(f".{dest.name}{TEMP_SUFFIX}")
    if os.path.lexists(tmp):
        tmp.unlink()
    return tmp


def _write_new(tmp: Path, data: bytes) -> None:
    """Create ``tmp`` and write it; refuses an existing file or symlink there."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o644)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def owned_temp_files(root: Path):
    """Temp files Handheld Sync left behind: ``.<name>.hs-tmp`` inside a folder
    that has one of its manifests, never anything else that happens to match."""
    for manifest in [*root.glob(f"*/{ROM_MANIFEST}"), *root.glob(f"*/{BIOS_MANIFEST}")]:
        folder = manifest.parent
        if folder.is_symlink():
            continue
        for tmp in folder.rglob(f".*{TEMP_SUFFIX}"):
            if tmp.is_file() or tmp.is_symlink():
                yield tmp


#: os.link failures that mean "this file system has no hardlinks" rather than a
#: real problem: exFAT and FAT32 (SD cards, most USB drives on Windows and
#: macOS), some SMB and NFS mounts, and Windows' "too many links" (1142).
_NO_HARDLINK_ERRNOS = {errno.EPERM, errno.EACCES, errno.EMLINK,
                       getattr(errno, "ENOTSUP", -1), getattr(errno, "EOPNOTSUPP", -1),
                       getattr(errno, "ENOSYS", -1)}
_NO_HARDLINK_WINERRORS = {1, 50, 1142}  # incorrect function, not supported, too many links


def _hardlinks_unsupported(exc: OSError) -> bool:
    if getattr(exc, "winerror", None) in _NO_HARDLINK_WINERRORS:
        return True
    return exc.errno in _NO_HARDLINK_ERRNOS


def _copy_new(src: Path, tmp: Path) -> None:
    """Copy ``src`` into a new ``tmp`` (never through a symlink), keeping its times."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o644)
    try:
        with open(src, "rb") as reader, os.fdopen(fd, "wb") as writer:
            shutil.copyfileobj(reader, writer, 1024 * 1024)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    shutil.copystat(src, tmp, follow_symlinks=False)


def _copy_is_current(copy: Path, src: Path) -> bool:
    """A copy made by ``_link``'s fallback still matches its source."""
    try:
        a, b = copy.stat(), src.stat()
    except OSError:
        return False
    return a.st_size == b.st_size and int(a.st_mtime) == int(b.st_mtime)


def _link(src: Path, dest: Path, root: Path | None = None) -> str:
    """Place ``src`` at ``dest`` as a hardlink, or as a copy where the file
    system has no hardlinks. Returns ``"link"`` or ``"copy"``.

    Hardlinks cost no space, which is the point of a projection. But the
    projections folder often lives on an exFAT or FAT32 drive (an SD card being
    prepared for a handheld, a USB disk on Windows or macOS), and those have no
    hardlinks at all; refusing there would make Handheld Sync unusable on the
    machines most players have. A copy is correct, only bigger, and the job
    reports how many files were copied so the space use is never a surprise.
    A different drive (EXDEV) is still refused: the fix there is to move the
    projections folder, not to silently duplicate a library.
    """
    if root is not None:
        _confine(root, dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _fresh_tmp(dest)
    how = "link"
    try:
        os.link(src, tmp)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise OSError(errno.EXDEV, "The projections folder must be on the same "
                          "filesystem as the library for hardlinks") from exc
        if not _hardlinks_unsupported(exc):
            raise
        if os.path.lexists(tmp):
            tmp.unlink()
        _copy_new(src, tmp)
        how = "copy"
    os.replace(tmp, dest)
    return how


def _write_text(dest: Path, text: str, root: Path | None = None) -> None:
    if root is not None:
        _confine(root, dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _fresh_tmp(dest)
    _write_new(tmp, text.encode("utf-8"))
    os.replace(tmp, dest)


def apply_roms(plan: Plan, *, cancel: threading.Event | None = None,
               progress: Callable[[int, int], None] | None = None) -> dict:
    """Write a ROM plan: hardlinks, playlists, the manifest and ``<target>.tsv``."""
    target = plan.target
    target.mkdir(parents=True, exist_ok=True)
    manifest_path = target / ROM_MANIFEST
    previous = read_manifest(manifest_path).get("files") or {}
    files = {k: v for k, v in previous.items()}
    todo = [*plan.adds, *plan.updates]
    done = 0
    copied = 0
    errors = []
    for dest in todo:
        if cancel is not None and cancel.is_set():
            break
        try:
            if dest in plan.links:
                how = _link(Path(plan.links[dest]), target / dest, target)
                copied += how == "copy"
                files[dest] = {"kind": how, "src": plan.links[dest]}
            else:
                _write_text(target / dest, plan.texts[dest], target)
                files[dest] = {"kind": "m3u"}
        except OSError as exc:
            errors.append(f"{dest}: {exc.strerror or exc}")
            if exc.errno == errno.EXDEV:
                break
        done += 1
        if progress:
            progress(done, len(todo))
    removed = 0
    if not (cancel is not None and cancel.is_set()):
        for dest in plan.deletes:
            path = target / dest
            try:
                _confine(target, path)
                if path.is_file() or path.is_symlink():
                    path.unlink()
                    removed += 1
                files.pop(dest, None)
                _prune_empty(path.parent, target)
            except OSError as exc:
                errors.append(f"{dest}: {exc.strerror or exc}")
    _write_text(manifest_path, json.dumps({"version": 1, "files": files}, indent=1, sort_keys=True))
    inventory = write_inventory(target)
    result = {"written": done - len(errors), "removed": removed, "errors": errors[:200],
              "inventory": inventory, "cancelled": bool(cancel is not None and cancel.is_set()),
              "copied": copied}
    if copied:
        result["warning"] = (f"{copied} file(s) were copied, not hardlinked, because the "
                             "projections folder's file system has no hardlinks (exFAT, FAT32 "
                             "or a network share). They use extra space.")
    return result


def _prune_empty(folder: Path, stop: Path) -> None:
    while folder != stop and stop in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def inventory_rows(target: Path) -> list[tuple[str, str]]:
    """(folder, file) for everything in a projection, device-made folders included."""
    rows = []
    skip = {name.lower() for name in ALWAYS_PROTECTED}
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in skip)
        rel = Path(dirpath).relative_to(target).as_posix()
        for name in sorted(filenames):
            if rel == "." and name.startswith(".handheld-"):
                continue
            if name.endswith(TEMP_SUFFIX):
                continue
            rows.append(("" if rel == "." else rel, name))
    return rows


def write_inventory(target: Path) -> str:
    """``<target>.tsv`` beside the projection: one ``folder<TAB>file`` row each."""
    path = target.with_name(target.name + ".tsv")
    lines = ["folder\tfile"] + [f"{a}\t{b}" for a, b in inventory_rows(target)]
    _write_text(path, "\n".join(lines) + "\n")
    return str(path)


# -- BIOS -----------------------------------------------------------------------


def bios_destination(fw: dict, table: dict[str, str]) -> str | None:
    """Where one firmware file goes under the BIOS target, or None to skip it."""
    name = str(fw.get("file_name") or "")
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    for slug in (fw.get("platform_slug"), fw.get("platform_fs_slug")):
        slug = str(slug or "").lower()
        if not slug:
            continue
        rule = table.get(f"{slug}/{name.lower()}")
        if rule is not None:
            if rule == "-":
                return None
            return rule if safe_folder(rule) else None
    for slug in (fw.get("platform_slug"), fw.get("platform_fs_slug")):
        sub = table.get(str(slug or "").lower())
        if sub is None:
            continue
        if sub == "-":
            return None
        if sub == ".":
            return name
        return f"{sub}/{name}" if safe_folder(sub) else None
    return None


def _md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)  # matches RomM's recorded checksum
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def plan_bios(firmware: list[dict], *, target: Path, table: dict[str, str],
              platforms: dict | None = None) -> Plan:
    """What a BIOS projection would download, replace and remove."""
    target = Path(target)
    plan = Plan(target=target)
    previous = read_manifest(target / BIOS_MANIFEST).get("files") or {}
    chosen: dict[str, dict] = {}
    unmapped = set()
    for fw in firmware:
        if not in_step_a(fw, platforms):
            continue
        plan.selected += 1
        dest = bios_destination(fw, table)
        if dest is None:
            slug = str(fw.get("platform_slug") or "")
            if slug and slug.lower() not in table:
                unmapped.add(slug)
            continue
        if dest.lower() in {d.lower() for d in chosen}:
            plan.warnings.append(f"{dest}: two firmware files map here; kept the first")
            continue
        chosen[dest] = fw
    if unmapped:
        plan.warnings.append("Not in the BIOS table, skipped: " + ", ".join(sorted(unmapped)))
    for dest, fw in sorted(chosen.items()):
        plan.links[dest] = json.dumps({"id": fw.get("id"), "file_name": fw.get("file_name"),
                                       "md5": str(fw.get("md5_hash") or "").lower(),
                                       "size": fw.get("file_size_bytes")})
        path = target / dest
        known = previous.get(dest) or {}
        if not path.exists():
            plan.adds.append(dest)
            continue
        stat = path.stat()
        expected = str(fw.get("md5_hash") or "").lower()
        cached = (known.get("size") == stat.st_size and known.get("mtime") == stat.st_mtime_ns)
        actual = known.get("md5") if cached else _md5(path)
        if expected and actual == expected or (not expected and cached):
            plan.unchanged += 1
        elif dest in previous:
            plan.updates.append(dest)
        else:
            plan.warnings.append(f"{dest} exists and was not made by Handheld Sync; left as it is")
    for dest in sorted(previous):
        if dest not in chosen and (target / dest).exists():
            plan.deletes.append(dest)
    return plan


def apply_bios(plan: Plan, fetch: Callable[[dict], bytes], *,
               cancel: threading.Event | None = None,
               progress: Callable[[int, int], None] | None = None) -> dict:
    """Download, verify and write a BIOS plan; refreshes the checksum manifest."""
    target = plan.target
    target.mkdir(parents=True, exist_ok=True)
    manifest_path = target / BIOS_MANIFEST
    files = dict(read_manifest(manifest_path).get("files") or {})
    todo = [*plan.adds, *plan.updates]
    errors = []
    done = 0
    for dest in todo:
        if cancel is not None and cancel.is_set():
            break
        fw = json.loads(plan.links[dest])
        try:
            data = fetch(fw)
        except Exception as exc:  # noqa: BLE001 - one file must not stop the rest
            errors.append(f"{dest}: {exc}")
            continue
        digest = hashlib.md5(data, usedforsecurity=False).hexdigest()  # RomM's checksum
        if fw.get("md5") and digest != fw["md5"]:
            errors.append(f"{dest}: MD5 {digest} does not match RomM's {fw['md5']}; not written")
            continue
        path = target / dest
        try:
            _confine(target, path)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = _fresh_tmp(path)
            _write_new(tmp, data)
            os.replace(tmp, path)
        except OSError as exc:
            errors.append(f"{dest}: {exc.strerror or exc}")
            continue
        stat = path.stat()
        files[dest] = {"size": stat.st_size, "mtime": stat.st_mtime_ns, "md5": digest,
                       "firmware_id": fw.get("id")}
        done += 1
        if progress:
            progress(done, len(todo))
    removed = 0
    if not (cancel is not None and cancel.is_set()):
        for dest in plan.deletes:
            try:
                path = _confine(target, target / dest)
                if os.path.lexists(path):
                    path.unlink()
                    removed += 1
                files.pop(dest, None)
                _prune_empty(path.parent, target)
            except OSError as exc:
                # Keep the entry so a later run can still remove it.
                errors.append(f"{dest}: {exc.strerror or exc}")
    _write_text(manifest_path, json.dumps({"version": 1, "files": files}, indent=1, sort_keys=True))
    return {"written": done, "removed": removed, "errors": errors[:200],
            "inventory": write_inventory(target),
            "cancelled": bool(cancel is not None and cancel.is_set())}


def arcade_sources(roms: list[dict]) -> list[dict]:
    """Every arcade family/subfolder RomM reports, with its ROM count."""
    counts: dict[str, int] = {}
    for rom in roms:
        keys = platform_keys(rom)
        if keys and (keys[0] in ARCADE_PLATFORMS or keys[-1] in ARCADE_PLATFORMS):
            source = arcade_source(rom)
            counts[source] = counts.get(source, 0) + 1
    return [{"id": k, "roms": v} for k, v in sorted(counts.items())]


def homonyms(roms: list[dict], sources: list[str] | None = None) -> list[dict]:
    """Arcade file names present in more than one source."""
    wanted = set(sources or [])
    seen: dict[str, set[str]] = {}
    for rom in roms:
        keys = platform_keys(rom)
        if not keys or not (keys[0] in ARCADE_PLATFORMS or keys[-1] in ARCADE_PLATFORMS):
            continue
        source = arcade_source(rom)
        if wanted and source not in wanted:
            continue
        seen.setdefault(str(rom.get("fs_name") or "").lower(), set()).add(source)
    return [{"file": name, "sources": sorted(found)}
            for name, found in sorted(seen.items()) if len(found) > 1]
