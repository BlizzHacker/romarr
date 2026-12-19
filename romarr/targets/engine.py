"""The one writer every "send to" target shares: plan, preview, apply, bundle.

A target only *describes* where things go (see :mod:`romarr.targets.base`).
This module turns that description into a plan, shows the plan, and carries
it out, with the same rules for every device:

* **Inside the destination.** Every path a target returns is checked to be
  relative, and every file is written only after its real parent folder is
  confirmed to sit inside the real destination, so a symlink on an SD card
  cannot carry a write anywhere else.
* **Never delete.** Nothing is removed, ever. A send adds and updates.
* **The operator's files win.** A game, BIOS or save already on the device
  with different contents is left alone unless the operator asks to
  overwrite. A settings file is merged when the target knows how, and its
  original is kept once as ``<name>.romarr-backup`` before the first change.
* **Atomic.** Each file is written to a temporary name beside it and renamed
  into place, so a pulled SD card holds the old file or the new one.
* **Hardlinks when asked, copies when not possible.** Linking is free on the
  same filesystem and refused across filesystems or on FAT/exFAT; the engine
  copies instead and says so.

Plans hold the files' sizes, not their contents, so a plan for a library of
fifty thousand games stays small enough to preview.
"""

from __future__ import annotations

import errno
import hashlib
import io
import logging
import os
import posixpath
import secrets
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .base import BiosFile, Context, Generated, Placed, Target, canon, check_rel

log = logging.getLogger(__name__)

#: Save files ROMarr looks for beside a game, the same list the library uses.
SAVE_EXTENSIONS = (".srm", ".sav", ".state", ".sta", ".mcr", ".mcd", ".dsv", ".eep", ".fla")
#: Sheets whose named files travel with the game.
SHEETS = (".cue", ".gdi", ".m3u")
#: A sheet bigger than this is not one.
_SHEET_LIMIT = 1024 * 1024
#: Most files one game's sheets may bring along, so a looping or huge
#: playlist cannot run a plan forever.
_COMPANION_LIMIT = 512
#: Generated files bigger than this are refused (a target bug, not a config).
_GENERATED_LIMIT = 64 * 1024 * 1024
BACKUP_SUFFIX = ".romarr-backup"


@dataclass
class Op:
    """One file a send writes."""

    kind: str  # game, companion, bios, save, settings
    rel: str
    src: str = ""
    size: int = 0
    content: bytes | None = None
    merge: Callable[[str], str] | None = None
    title: str = ""
    note: str = ""

    def preview(self) -> dict:
        return {"kind": self.kind, "path": self.rel, "size": self.size,
                "title": self.title, "note": self.note,
                **({"from": os.path.basename(self.src)} if self.src else {})}


@dataclass
class Plan:
    target: str
    ops: list[Op] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    missing_bios: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    placed: list[Placed] = field(default_factory=list)

    def counts(self) -> dict:
        out: dict[str, int] = {}
        for op in self.ops:
            out[op.kind] = out.get(op.kind, 0) + 1
        return out

    def summary(self, limit: int = 200) -> dict:
        return {
            "target": self.target,
            "counts": self.counts(),
            "bytes": sum(op.size for op in self.ops),
            "games": len(self.placed),
            "ops": [op.preview() for op in self.ops[:max(0, limit)]],
            "more": max(0, len(self.ops) - max(0, limit)),
            "skipped": self.skipped[:max(0, limit)],
            "skipped_total": len(self.skipped),
            "missing_bios": self.missing_bios,
            "warnings": self.warnings,
        }


# ------------------------------------------------------------------ helpers

def _read_sheet(path: Path) -> list[str]:
    """Names a cue, gdi or m3u refers to, relative to itself."""
    from ..selection import _cue_and_gdi_names, _playlist_names

    try:
        if path.stat().st_size > _SHEET_LIMIT:
            return []
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return []
    names = _playlist_names(text) if path.suffix.lower() == ".m3u" else _cue_and_gdi_names(text)
    out = []
    for name in names:
        name = name.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/") or ":" in name:
            continue
        out.append(name)
    return out


def _md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _bios_index(folders: Iterable[Path]) -> dict[str, list[Path]]:
    """Every file in the BIOS folders and their direct subfolders, by name."""
    index: dict[str, list[Path]] = {}
    for folder in folders:
        if folder is None:
            continue
        folder = Path(folder)
        if not folder.is_dir():
            continue
        stack = [(folder, 0)]
        while stack:
            current, depth = stack.pop()
            try:
                children = sorted(current.iterdir())
            except OSError:
                continue
            for child in children:
                if child.is_symlink():
                    continue
                if child.is_file():
                    index.setdefault(child.name.casefold(), []).append(child)
                elif child.is_dir() and depth < 2:
                    stack.append((child, depth + 1))
    return index


def _find_bios(need: BiosFile, index: dict[str, list[Path]]) -> tuple[Path | None, str]:
    """The best file for `need`, and why when there is none."""
    candidates: list[Path] = []
    for name in (need.name, *need.aliases):
        candidates.extend(index.get(name.casefold(), ()))
    if not candidates:
        return None, "not in ROMarr's BIOS folder"
    # A copy filed under the platform's own folder is preferred.
    candidates.sort(key=lambda p: (p.parent.name.casefold() != need.platform, str(p)))
    if not need.md5:
        return candidates[0], ""
    for path in candidates:
        try:
            if _md5(path) == need.md5.lower():
                return path, ""
        except OSError:
            continue
    return None, "found, but not the dump this target needs (MD5 differs)"


def _saves_beside(game: Path) -> list[Path]:
    stem = game.stem.casefold()
    out = []
    try:
        for child in game.parent.iterdir():
            if (child.is_file() and not child.is_symlink()
                    and child.suffix.lower() in SAVE_EXTENSIONS
                    and child.stem.casefold() == stem):
                out.append(child)
    except OSError:
        pass
    return sorted(out)


# --------------------------------------------------------------------- plan

#: The most a target may ask to read from the start of each game file.
HEADER_LIMIT = 1 << 20


def _read_header(src: Path, size: int) -> bytes:
    """The first `size` bytes of a game (at most HEADER_LIMIT); b"" if unreadable.

    Some devices name a game by an ID inside the file (a Wii or GameCube
    disc's game ID, for example). Targets ask for it with ``header_bytes``
    and find it in ``row["_header"]``; they must still place a game whose
    header is empty or unexpected.
    """
    try:
        if not src.is_file() or src.is_symlink():
            return b""
        with open(src, "rb") as handle:
            return handle.read(min(int(size), HEADER_LIMIT))
    except OSError:
        return b""


def plan(target: Target, rows: list[dict], ctx: Context, *,
         include: Iterable[str] = ("games", "bios", "settings"),
         bios_folders: Iterable[Path] = (), all_bios: bool = False) -> Plan:
    """Everything a send would write, without writing anything."""
    include = set(include) & set(target.sends)
    result = Plan(target.slug)
    taken: dict[str, str] = {}

    def add(op: Op) -> bool:
        try:
            op.rel = check_rel(op.rel)
        except ValueError as err:
            result.warnings.append(f"{target.slug} returned a bad path: {err}")
            return False
        key = op.rel.casefold()  # FAT and NTFS are case-insensitive
        if key in taken:
            if taken[key] != (op.src or op.rel):
                result.skipped.append({"title": op.title, "reason":
                                       f"another file already goes to {op.rel}"})
            return False
        taken[key] = op.src or op.rel
        result.ops.append(op)
        return True

    platforms_sent: set[str] = set()
    for row in rows:
        title = str(row.get("title") or row.get("filename") or "")
        src = Path(str(row.get("path") or ""))
        if target.header_bytes > 0:
            row = {**row, "_header": _read_header(src, target.header_bytes)}
        try:
            rel = target.game_path(row, ctx)
        except Exception as err:  # one odd row must not end the plan
            log.warning("%s could not place %r: %s", target.slug, title, err)
            rel = None
        if not rel:
            result.skipped.append({"title": title, "reason":
                                   f"{target.name} has no folder for {row.get('platform') or 'this platform'}"})
            continue
        if not src.is_file():
            result.skipped.append({"title": title, "reason": "the file is not on this server"})
            continue
        if "games" in include:
            if not add(Op("game", rel, str(src), src.stat().st_size, title=title)):
                continue
            if src.suffix.lower() in SHEETS:
                # A playlist names cue sheets, and each cue names its tracks:
                # follow sheets inside sheets, relative to the game's folder.
                queue = [(src, "")]
                seen = {src.name.casefold()}
                while queue and len(seen) <= _COMPANION_LIMIT:
                    sheet, base = queue.pop(0)
                    for found in _read_sheet(sheet):
                        name = posixpath.normpath(posixpath.join(base, found))
                        if name.startswith("../") or name == ".." or name.casefold() in seen:
                            continue
                        seen.add(name.casefold())
                        other = src.parent / name
                        if not other.is_file() or other.is_symlink():
                            result.warnings.append(f"{title}: {name} is named but missing")
                            continue
                        crel = target.companion_path(row, rel, name, ctx)
                        if crel:
                            add(Op("companion", crel, str(other), other.stat().st_size, title=title))
                        if other.suffix.lower() in SHEETS:
                            queue.append((other, posixpath.dirname(name)))
        else:
            try:
                rel = check_rel(rel)
            except ValueError as err:
                result.warnings.append(f"{target.slug} returned a bad path: {err}")
                continue
        platforms_sent.add(canon(row.get("platform")))
        result.placed.append(Placed(row=row, rel=rel, device_path=ctx.device_path(rel),
                                    folder=posixpath.dirname(rel)))
        if "saves" in include:
            for save in _saves_beside(src):
                srel = target.save_path(row, rel, save.name, ctx)
                if srel:
                    add(Op("save", srel, str(save), save.stat().st_size, title=title))

    if "bios" in include:
        index = _bios_index(bios_folders)
        seen_needs = set()
        for need in target.bios(ctx):
            if not all_bios and canon(need.platform) not in platforms_sent:
                continue
            if need.dest.casefold() in seen_needs:
                continue
            seen_needs.add(need.dest.casefold())
            found, why = _find_bios(need, index)
            if found is None:
                result.missing_bios.append({"platform": need.platform, "name": need.name,
                                            "dest": need.dest, "required": need.required,
                                            "reason": why, "note": need.note})
                continue
            add(Op("bios", need.dest, str(found), found.stat().st_size, title=need.name,
                   note=need.note))

    if "settings" in include:
        try:
            generated = target.files(result.placed, ctx)
        except Exception as err:
            log.exception("%s could not build its settings files", target.slug)
            result.warnings.append(f"{target.name} could not build its settings files: {err}")
            generated = []
        for item in generated:
            if not isinstance(item, Generated):
                continue
            data = item.content.encode("utf-8") if isinstance(item.content, str) else item.content
            if len(data) > _GENERATED_LIMIT:
                result.warnings.append(f"{item.rel} is too large to write")
                continue
            add(Op("settings", item.rel, size=len(data), content=data, merge=item.merge,
                   title=posixpath.basename(item.rel), note=item.note))
    return result


# -------------------------------------------------------------------- apply

class Refused(ValueError):
    """A destination the engine will not write to."""


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _ensure_parent(root: Path, rel: str) -> Path:
    """The final path for `rel`, its folders made, proven to be inside `root`."""
    final = root.joinpath(*rel.split("/"))
    parent = final.parent
    parent.mkdir(parents=True, exist_ok=True)
    real_parent = Path(os.path.realpath(parent))
    if not _inside(root, real_parent):
        raise Refused(f"{rel} would leave the destination through a link")
    final = real_parent / final.name
    if final.is_symlink():
        raise Refused(f"{rel} is a link on the device; not following it")
    return final


def _temp_beside(final: Path) -> Path:
    return final.with_name(f".{final.name[:40]}.romarr-{secrets.token_hex(4)}.tmp")


def _write_bytes(final: Path, data: bytes) -> None:
    temp = _temp_beside(final)
    try:
        with temp.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)
    finally:
        if temp.exists():
            temp.unlink()


def _copy(src: Path, final: Path, link: bool) -> str:
    """Put `src` at `final`; returns how: linked or copied."""
    temp = _temp_beside(final)
    try:
        if link:
            try:
                os.link(src, temp)
                os.replace(temp, final)
                return "linked"
            except OSError as err:
                if err.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES,
                                     errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK):
                    raise
                if temp.exists():
                    temp.unlink()
        shutil.copyfile(src, temp)
        try:
            shutil.copystat(src, temp)
        except OSError:
            pass  # FAT has no permission bits to copy; the data is what matters
        os.replace(temp, final)
        return "copied"
    finally:
        if temp.exists():
            temp.unlink()


def _same_file(src: Path, final: Path) -> bool:
    try:
        a, b = src.stat(), final.stat()
    except OSError:
        return False
    if a.st_size != b.st_size:
        return False
    if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
        return True
    # FAT keeps mtimes to two seconds; equal size and close mtime is the
    # rsync rule, and hashing every game on every send would be too slow.
    if abs(a.st_mtime - b.st_mtime) <= 2:
        return True
    if a.st_size <= 8 * 1024 * 1024:
        return src.read_bytes() == final.read_bytes()
    return False


def check_destination(dest: str, forbidden: Iterable[Path] = ()) -> Path:
    """The real destination folder, or Refused with the reason."""
    from ..path_guard import usable_posix_root

    raw = str(dest or "").strip()
    if not raw or "\x00" in raw:
        raise Refused("Choose a destination folder")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise Refused("The destination must be an absolute folder path")
    if not path.is_dir():
        raise Refused("The destination folder does not exist; mount the card or share first")
    real = Path(os.path.realpath(path))
    if real.parent == real or (os.name != "nt" and not usable_posix_root(str(real))):
        raise Refused("That folder is a system folder; choose the device's own folder")
    windows_system = ("windows", "program files", "program files (x86)", "programdata")
    if len(real.parts) >= 2 and real.parts[1].casefold() in windows_system:
        raise Refused("That folder is a system folder; choose the device's own folder")
    for other in forbidden:
        try:
            other_real = Path(os.path.realpath(other))
        except (OSError, TypeError):
            continue
        if real == other_real or _inside(other_real, real):
            raise Refused(f"The destination is inside {other_real}; "
                          "a device layout must not be written into the library or ROMarr's data")
    return real


@dataclass
class Result:
    written: int = 0
    linked: int = 0
    merged: int = 0
    unchanged: int = 0
    kept: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    backups: list[str] = field(default_factory=list)
    cancelled: bool = False
    bytes: int = 0

    def as_dict(self) -> dict:
        return {"written": self.written, "linked": self.linked, "merged": self.merged,
                "unchanged": self.unchanged, "kept": self.kept[:500],
                "kept_total": len(self.kept), "errors": self.errors[:500],
                "errors_total": len(self.errors), "backups": self.backups,
                "cancelled": self.cancelled, "bytes": self.bytes}


def _backup_once(final: Path, result: Result) -> None:
    backup = final.with_name(final.name + BACKUP_SUFFIX)
    if not backup.exists():
        shutil.copy2(final, backup)
        result.backups.append(backup.name)


def apply(the_plan: Plan, dest: Path, *, link: bool = False, overwrite: bool = False,
          progress: Callable[[int, int, str], None] | None = None,
          cancelled: Callable[[], bool] | None = None) -> Result:
    """Carry out `the_plan` inside `dest` (already passed check_destination)."""
    root = Path(os.path.realpath(dest))
    result = Result()
    total = len(the_plan.ops)
    for number, op in enumerate(the_plan.ops, 1):
        if cancelled and cancelled():
            result.cancelled = True
            break
        if progress:
            progress(number, total, op.rel)
        try:
            final = _ensure_parent(root, op.rel)
            if op.content is not None:
                if final.exists():
                    if not final.is_file():
                        raise Refused(f"{op.rel} is a folder on the device")
                    existing = final.read_bytes()
                    if existing == op.content:
                        result.unchanged += 1
                        continue
                    if op.merge is not None:
                        merged = op.merge(existing.decode("utf-8", errors="replace")).encode("utf-8")
                        if merged == existing:
                            result.unchanged += 1
                            continue
                        _backup_once(final, result)
                        _write_bytes(final, merged)
                        result.merged += 1
                        result.bytes += len(merged)
                        continue
                    if not overwrite:
                        result.kept.append({"path": op.rel, "reason":
                                            "a different file is already there"})
                        continue
                    _backup_once(final, result)
                _write_bytes(final, op.content)
                result.written += 1
                result.bytes += len(op.content)
                continue
            src = Path(op.src)
            if final.exists():
                if not final.is_file():
                    raise Refused(f"{op.rel} is a folder on the device")
                if _same_file(src, final):
                    result.unchanged += 1
                    continue
                if not overwrite or op.kind == "save":
                    # A device save is the player's progress; never replaced.
                    result.kept.append({"path": op.rel, "reason":
                                        "a different file is already there"})
                    continue
            how = _copy(src, final, link and op.kind != "save")
            if how == "linked":
                result.linked += 1
            else:
                result.written += 1
                result.bytes += op.size
        except (OSError, Refused, ValueError) as err:
            result.errors.append({"path": op.rel, "error": str(err)})
    return result


# ------------------------------------------------------------------- bundle

def bundle(the_plan: Plan, *, with_bios: bool = True, limit: int = 256 * 1024 * 1024) -> bytes:
    """A zip of the settings files (and BIOS) plus a list of where each game goes.

    For a device ROMarr cannot reach as a folder: an Android phone, a console
    on another network. Games are listed, not packed; they are the large part
    and the operator already has them.
    """
    buffer = io.BytesIO()
    size = 0
    lines = ["kind\tpath on the device\tfrom\ttitle"]
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for op in the_plan.ops:
            if op.content is not None:
                size += len(op.content)
                if size > limit:
                    raise Refused("The bundle is too large")
                archive.writestr(op.rel, op.content)
            elif op.kind == "bios" and with_bios:
                size += op.size
                if size > limit:
                    raise Refused("The bundle is too large")
                archive.write(op.src, op.rel)
            else:
                lines.append("\t".join((op.kind, op.rel, op.src, op.title.replace("\t", " "))))
        archive.writestr("ROMARR-FILES.tsv", "\n".join(lines) + "\n")
    return buffer.getvalue()
