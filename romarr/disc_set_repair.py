"""Repair a multi-disc game as a whole: its discs, its playlist, its folder.

A multi-disc game sits in the library as one folder: `Shenmue (USA)/` with
`Shenmue (USA) (Disc 1).chd` ... `(Disc 3).chd` and the `.m3u` playlist that
ties them together. RetroAchievements lists each disc of a supported release
as its own release with its own hash: `Shenmue (Europe) (En,Fr,De,Es) (Disc 1)`
and so on. Replacing one disc with one disc of another set leaves a game that
is two releases at once, so a set is repaired only with a complete set:

* `set_discs` reads the discs of a library folder, in playlist order.
* `release_sets` groups RetroAchievements' releases into complete Disc 1..N
  sets; a bonus disc without a number is not part of one.
* `file_set` publishes verified discs as one new folder with a playlist,
  all at once, after checking every disc's hash again where it was copied.
* `retire_folder` deletes the folder the new set replaces, and everything in
  it, never following a symlink and never touching a file just filed.

Nothing here searches, downloads or decides which release to take.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from .replacement import Retired, _inside_a_root, _same_file, without_suffix

PLAYLIST = ".m3u"
_DISC = re.compile(r"\s*\(Disc ([0-9]{1,2})\)", re.IGNORECASE)
#: Characters a folder name may not carry; replaced, so a release name always makes one.
_UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f]')


def disc_of(name: str) -> tuple[str, int] | None:
    """`Game (Europe) (Disc 2).chd` -> ("Game (Europe)", 2); None without exactly one disc number."""
    stem = without_suffix(str(name or ""))
    found = list(_DISC.finditer(stem))
    if len(found) != 1 or int(found[0].group(1)) < 1:
        return None
    title = " ".join((stem[:found[0].start()] + stem[found[0].end():]).split())
    return (title, int(found[0].group(1))) if title else None


def release_sets(releases: Iterable[Mapping]) -> list[dict]:
    """RetroAchievements' releases of one game grouped into complete multi-disc sets.

    A set is every release named `<title> (Disc n)` for one title, numbered
    1 to N without a gap, N at least 2, with one hash per disc. Each set is
    a release row of its own: disc 1's row named after the set, with `discs`
    listing every disc in order. Its `hash` is disc 1's, which identifies
    the set among the game's releases. A disc listed under two hashes, a
    patched disc, or a set with a gap is left out: ROMarr could not say
    which set it is filing.
    """
    groups: dict[str, dict[int, list[Mapping]]] = {}
    for row in releases:
        if not isinstance(row, Mapping):
            continue
        found = disc_of(str(row.get("name") or ""))
        if found is not None:
            groups.setdefault(found[0], {}).setdefault(found[1], []).append(row)
    sets = []
    for title, discs in groups.items():
        numbers = sorted(discs)
        if len(numbers) < 2 or numbers != list(range(1, len(numbers) + 1)):
            continue
        if any(len({str(r.get("hash") or "") for r in discs[n]}) != 1 for n in numbers):
            continue
        rows = [discs[n][0] for n in numbers]
        if any(r.get("patch_url") for r in rows) or not all(r.get("hash") for r in rows):
            continue
        sets.append({**rows[0], "name": title, "hash": str(rows[0]["hash"]),
                     "patch_url": "", "patch_base_hash": "",
                     "discs": [{"disc": n, "name": str(r["name"]), "hash": str(r["hash"])}
                               for n, r in zip(numbers, rows)]})
    return sets


def _playlist_entries(text: str) -> list[str]:
    entries = []
    for line in text.splitlines():
        line = line.strip().lstrip("﻿")
        if line and not line.startswith("#"):
            entries.append(line[2:] if line.startswith("./") else line)
    return entries


_CUE_FILE = re.compile(r'\s*FILE\s+(?:"([^"]+)"|(\S+))\s+\w+\s*', re.I)


def cue_tracks(cue: Path) -> list[str]:
    """The files beside a cue sheet that its FILE lines name, in order; [] when it cannot be read."""
    try:
        if Path(cue).stat().st_size > 256 << 10:
            return []
        text = Path(cue).read_bytes().decode("utf-8-sig", "replace")
    except (OSError, ValueError):
        return []
    names = []
    for line in text.splitlines():
        match = _CUE_FILE.fullmatch(line)
        if match:
            name = (match[1] or match[2]).replace("\\", "/")
            while name.startswith("./"):
                name = name[2:]  # `./track.bin` is beside the cue too
            if name and "/" not in name and name not in (".", ".."):
                names.append(name)
    return names


def chosen_files(discs: Iterable[Path]) -> dict[str, list[int] | None]:
    """What a chosen folder's discs are, to know it again: each disc and each track
    its cue names, by name, size and modification time.

    Raises OSError when a disc cannot be looked at, so a folder is never
    chosen on a partial record. A track its cue names that is not there is
    noted as None, absent, and must stay so.
    """
    out: dict[str, list[int] | None] = {}
    for disc in discs:
        disc = Path(disc)
        found = os.lstat(disc)
        out[disc.name] = [found.st_size, found.st_mtime_ns]
        for name in (cue_tracks(disc) if disc.suffix.lower() == ".cue" else ()):
            try:
                track = os.lstat(disc.parent / name)
            except FileNotFoundError:
                out.setdefault(name, None)
                continue
            out[name] = [track.st_size, track.st_mtime_ns]
    return out


def _same(found: os.stat_result, noted) -> bool:
    """Whether a file still is as noted: [size, mtime_ns], or a bare size from an older request."""
    size, mtime = (noted, None) if isinstance(noted, int) else (noted[0], noted[1])
    return stat.S_ISREG(found.st_mode) and found.st_size == size and (mtime is None or found.st_mtime_ns == mtime)


def set_discs(folder: Path, suffixes: Iterable[str]) -> list[Path]:
    """The discs of the multi-disc game in `folder`, in order, or ValueError saying why not.

    With one `.m3u` in the folder, its entries in its order: each a file
    beside it, never a path out of the folder. Without one, the files named
    `(Disc 1)` to `(Disc N)` with one of `suffixes`. Anything less certain
    is not read as a set.
    """
    folder = Path(folder)
    allowed = {s.lower() for s in suffixes}
    files = [p for p in folder.iterdir() if p.is_file() and not p.is_symlink()]
    playlists = [p for p in files if p.suffix.lower() == PLAYLIST]
    if len(playlists) > 1:
        raise ValueError("the folder holds more than one .m3u playlist")
    if playlists:
        discs = []
        for entry in _playlist_entries(playlists[0].read_text(encoding="utf-8", errors="replace")):
            if "/" in entry or "\\" in entry or entry in (".", ".."):
                raise ValueError(f"the playlist names {entry!r}, which is not beside it")
            disc = folder / entry
            if not disc.is_file() or disc.is_symlink():
                raise ValueError(f"the playlist names {entry}, which is not in the folder")
            if disc.suffix.lower() not in allowed:
                raise ValueError(f"the playlist names {entry}, which is not a disc image ROMarr can hash")
            if disc in discs:
                raise ValueError(f"the playlist names {entry} twice")
            discs.append(disc)
        if len(discs) < 2:
            raise ValueError("the playlist names fewer than two discs")
        return discs
    numbered: dict[int, list[Path]] = {}
    for path in files:
        found = disc_of(path.name) if path.suffix.lower() in allowed else None
        if found is not None:
            numbered.setdefault(found[1], []).append(path)
    for n, paths in numbered.items():
        # A cue sheet and the tracks it names are one disc, read through the
        # cue; a .bin it does not name is another image, so the number is unclear.
        cues = [p for p in paths if p.suffix.lower() == ".cue"]
        if len(cues) == 1:
            named = set(cue_tracks(cues[0]))
            if all(p.suffix.lower() == ".bin" and p.name in named for p in paths if p not in cues):
                numbered[n] = cues
    numbers = sorted(numbered)
    if (len(numbers) < 2 or numbers != list(range(1, len(numbers) + 1))
            or any(len(numbered[n]) != 1 for n in numbers)):
        raise ValueError("the folder has no playlist and no complete run of numbered discs")
    return [numbered[n][0] for n in numbers]


#: A set's folder name, in characters and in UTF-8 bytes: a file system's
#: name limit is 255 bytes, which leaves room for the playlist's `.m3u` and `WAITING`.
NAME_CHARS, NAME_BYTES = 180, 200


def _fit(name: str, limit: int) -> str:
    """`name` cut to at most `limit` UTF-8 bytes, never inside a character."""
    return name.encode("utf-8")[:limit].decode("utf-8", "ignore").rstrip(" .")


def folder_name(title: str) -> str:
    """A folder name for a set: its release title, without characters a path cannot hold."""
    name = _fit(_UNSAFE.sub("_", str(title or "")).strip().strip(".")[:NAME_CHARS].strip(), NAME_BYTES)
    if not name:
        raise ValueError("the set has no usable name")
    return name


#: What a set that must wait beside an old folder of its own name is called meanwhile.
WAITING = " (replacement)"


def waiting_name(title: str) -> str:
    """`folder_name(title)` with `WAITING` after it, shortened first so the two always differ."""
    return _fit(folder_name(title)[:NAME_CHARS - len(WAITING)], NAME_BYTES - len(WAITING)) + WAITING


class DiscChanged(ValueError):
    """A held disc that no longer has its hash where it was copied; `source` is the held file."""

    def __init__(self, message: str, source: Path):
        super().__init__(message)
        self.source = source


def folder_target(current: str, roots: Iterable[Path]) -> Path:
    """Resolve the folder of a multi-disc game that may be retired, or raise ValueError.

    An absolute path to a real folder (never a symlink) at least two levels
    inside a library root, as `<root>/<platform>/<game>/` is: never a root
    or a platform folder.
    """
    text = str(current or "")
    if not text or not os.path.isabs(text):
        raise ValueError("the folder must be given by an absolute path")
    raw = Path(text)
    if raw.name in ("", ".", ".."):
        raise ValueError("not a folder")
    try:
        target = raw.parent.resolve(strict=True) / raw.name
        mode = os.lstat(target).st_mode
    except OSError as exc:
        raise ValueError("the folder does not exist") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise ValueError("only a real folder can be replaced as a set")
    resolved = [Path(r).resolve() for r in roots]
    inside = [r for r in resolved if _inside_a_root(target, [r])]
    if not inside:
        raise ValueError("the folder is not inside a library root")
    if len(target.relative_to(max(inside, key=lambda r: len(r.parts))).parts) < 2:
        raise ValueError("a platform folder is never replaced")
    return target


#: Disc platforms whose sets cannot be repaired yet: every held disc is a CHD,
#: and GameCube has no CHD hash while PSP's CHD is not recorded as playable.
NOT_HELD_AS_CHD = frozenset({"ngc", "psp"})


#: Whether folders can be opened one component at a time without following links
#: (POSIX). Elsewhere, such as Windows, paths are used as they are; see SECURITY.md.
PINNED = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
          and os.supports_dir_fd >= {os.open, os.stat, os.unlink, os.rmdir, os.rename}
          and os.listdir in os.supports_fd)
_DIRECTORY = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _pin(folder: Path, root: Path) -> list[int]:
    """Open `root`, then each folder down to `folder`, never following a link: their descriptors.

    A folder swapped for a symlink anywhere below `root` fails to open
    (ELOOP or ENOTDIR), so nothing is read or deleted through it. The caller
    closes them.
    """
    fds = [os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))]
    try:
        for part in folder.relative_to(root).parts:
            fds.append(os.open(part, _DIRECTORY, dir_fd=fds[-1]))
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise
    return fds


def playlist_text(names: Sequence[str]) -> str:
    """An `.m3u` listing the discs beside it, one per line, as the library's playlists are.

    A name a playlist would read otherwise (one starting with `#`, a comment,
    or with a space) is written as `./name`.
    """
    return "".join(f"./{name}\n" if name[:1] in ("#", " ", "\t") else f"{name}\n" for name in names)


def file_set(held: Sequence[tuple[Path, str]], parent: Path, title: str,
             check: Callable[[Path], str | None], *, name: str = "", root: Path | None = None) -> Path:
    """Publish verified discs as `parent/<title>/`, with a playlist; return the folder.

    `name`, when given, is the folder's name instead (the playlist keeps the
    title's), for a set that must wait beside an old folder of its own name.

    `held` is each disc in order, with the hash it must have. Each is copied
    into a private staging folder inside `parent`, and its hash is checked
    there again, since those are the bytes that will be filed. Only then is
    the playlist written and the staging folder renamed into place, so the
    library sees the whole set at once or nothing. Raises FileExistsError
    when the folder already exists, ValueError when a disc fails its check
    (`DiscChanged`, naming it);
    the staging folder is removed either way, and `held` is left as it was.

    Where folders can be pinned (`PINNED`), the discs and the playlist are
    written through the staging folder's own descriptor, and the folder is
    renamed only while it is still the one ROMarr made, so a staging folder
    swapped for a link writes nothing elsewhere. With `root`, the library
    root `parent` lies in, `parent` is opened from it one folder at a time
    without following links, and the staging folder is made through that, so
    a folder above `parent` swapped for a link files nothing outside.
    """
    playlist = folder_name(title)
    name = folder_name(name) if name else playlist
    target = Path(parent) / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"{target} already exists")
    pins = _pin(Path(parent), Path(root)) if PINNED and root is not None else []
    fds: list[int] = []
    try:
        if pins:
            fds = [os.dup(pins[-1])]
            staging = Path(parent) / f".romarr-import-{os.urandom(6).hex()}"
            os.mkdir(staging.name, 0o700, dir_fd=fds[0])
        else:
            staging = Path(tempfile.mkdtemp(prefix=".romarr-import-", dir=parent))
            if PINNED:
                fds = [os.open(parent, _DIRECTORY)]
    except BaseException:
        for fd in (*pins, *fds):
            os.close(fd)
        raise
    try:
        if PINNED:
            opened = os.open(staging.name, _DIRECTORY, dir_fd=fds[0])
            if os.listdir(opened):
                # Not the folder ROMarr made: refused, and left as it is.
                os.close(opened)
                raise _Foreign(f"{staging.name} changed before the set was filed; nothing was filed")
            fds.append(opened)
        names = []
        for source, expected in held:
            source = Path(source)
            if source.name in names:
                raise ValueError(f"two discs are both named {source.name}")
            _write(staging, source.name, fds, source=source)
            found = check(staging / source.name)
            if found != expected:
                raise DiscChanged(f"{source.name} has RetroAchievements hash {found}, "
                                  f"not {expected}, where it was copied; nothing was filed", source)
            names.append(source.name)
        _write(staging, f"{playlist}{PLAYLIST}", fds, text=playlist_text(names))
        # A private staging folder is made 0700; the filed one is like its neighbours.
        mode = stat.S_IMODE(os.stat(parent).st_mode)
        if fds:
            os.fchmod(fds[1], mode)
        else:
            os.chmod(staging, mode)
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"{target} already exists")
        if fds:
            ours = os.fstat(fds[1])
            found = os.stat(staging.name, dir_fd=fds[0], follow_symlinks=False)
            if (found.st_dev, found.st_ino) != (ours.st_dev, ours.st_ino):
                raise ValueError(f"{staging.name} changed while the set was filed; nothing was filed")
            os.rename(staging.name, name, src_dir_fd=fds[0], dst_dir_fd=fds[0])
        else:
            os.rename(staging, target)
    except _Foreign:
        raise
    except BaseException:
        _discard(staging, fds)
        raise
    finally:
        for fd in (*pins, *fds):
            os.close(fd)
    return target


class _Foreign(ValueError):
    """The staging name holds a folder ROMarr did not make; it is never cleaned up."""


def _discard(staging: Path, fds: list[int]) -> None:
    """Remove a failed filing's staging folder: only ROMarr's own, through its descriptor when pinned.

    A folder moved onto the staging folder's name is left as it is.
    """
    if len(fds) < 2:
        # Nothing was written yet. Pinned, only an empty folder is removed, so
        # a folder moved onto the staging name before it was opened stays.
        try:
            if PINNED and fds:
                os.rmdir(staging.name, dir_fd=fds[0])
            elif PINNED:
                os.rmdir(staging)
            else:
                shutil.rmtree(staging, ignore_errors=True)
        except OSError:
            pass
        return
    try:
        for name in os.listdir(fds[1]):
            try:
                os.unlink(name, dir_fd=fds[1])
            except OSError:
                continue
        ours = os.fstat(fds[1])
        found = os.stat(staging.name, dir_fd=fds[0], follow_symlinks=False)
        if (found.st_dev, found.st_ino) == (ours.st_dev, ours.st_ino):
            os.rmdir(staging.name, dir_fd=fds[0])
    except OSError:
        pass


def holds_set(folder: Path, title: str, hashes: Sequence[str], check: Callable[[Path], str | None]) -> bool:
    """Whether `folder` is this set as `file_set` files it: its discs in order with these hashes, its playlist.

    So a set filed before ROMarr stopped is recognised on the next attempt,
    and any other folder of that name is still never filed over.
    """
    folder = Path(folder)
    try:
        if folder.is_symlink() or not folder.is_dir():
            return False
        playlist = folder / f"{folder_name(title)}{PLAYLIST}"
        discs = set_discs(folder, {".chd"})
        names = {p.name for p in folder.iterdir()}
    except (OSError, ValueError):
        return False
    others = names - {p.name for p in discs} - {playlist.name}
    # A frontend's own file beside the set (OnionOS's `.m3u.onion.bak`) is
    # allowed; another image, playlist, folder or link is not.
    if (not playlist.is_file() or len(discs) != len(hashes)
            or any(Path(n).suffix.lower() in _FOREIGN or (folder / n).is_symlink()
                   or not (folder / n).is_file() for n in others)):
        return False
    return [check(p) for p in discs] == list(hashes)


#: Files beside a filed set that make it some other folder.
_FOREIGN = {".chd", ".cue", ".bin", ".iso", ".gdi", ".cdi", ".img", ".rvz", ".m3u", ".pbp", ".cso"}


def _write(folder: Path, name: str, fds: list[int], *, source: Path | None = None, text: str = "") -> None:
    """Create `folder/name` afresh with a copy of `source`, or with `text`: through `fds[1]` when pinned."""
    if fds:
        # 0o666 less the umask, as `open` creates it: RomM or a player running
        # as another user reads the filed set like the library's other files.
        out = os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666,
                                dir_fd=fds[1]), "wb")
    else:
        out = open(folder / name, "xb")
    with out:
        if source is None:
            out.write(text.encode("utf-8"))
        else:
            with open(source, "rb") as data:
                shutil.copyfileobj(data, out, 1 << 20)


def unlike(folder: Path, expect: Mapping[str, object]) -> str:
    """Why `folder` is not the one whose files were `expect` (see `chosen_files`), or "" when it is."""
    for name, noted in expect.items():
        try:
            found = os.lstat(Path(folder) / name)
        except FileNotFoundError:
            if noted is None:
                continue  # absent then, absent now
            return f"{name} is gone"
        except OSError:
            return f"{name} cannot be looked at"
        if noted is None:
            return f"{name} appeared"
        if not _same(found, noted):
            return f"{name} changed"
    return ""


def retire_folder(folder: Path, roots: Iterable[Path], keep: Iterable[Path] = (),
                  expect: Mapping[str, object] | None = None) -> Retired:
    """Delete a replaced set's folder: every file in it, then the folder. Never raises.

    The folder must still be one `folder_target` accepts, hold only regular
    files (a subfolder or a symlink keeps it all), and hold none of `keep`,
    the files just filed. Every other file goes with it: its discs, its
    playlist, and anything another frontend left there, such as OnionOS's
    `.m3u.onion.bak`. Where folders can be pinned (`PINNED`), the folder is
    opened from its library root one folder at a time without following
    links, and every file is listed, checked and removed through that, so a
    folder or any folder above it swapped for a link deletes nothing.
    Elsewhere the same checks run on paths (see SECURITY.md).
    """
    shown = str(folder)
    roots = list(roots)
    try:
        target = folder_target(shown, roots)
    except ValueError as exc:
        return Retired(False, shown, f"not retired: {exc}")
    if target != Path(shown):
        # The request stored the folder resolved; a folder above it swapped
        # for a link since then points somewhere else, which is never deleted.
        return Retired(False, shown, f"not retired: it now leads to {target}, not the folder that was chosen")
    kept = [Path(k) for k in keep]
    root = max((r for r in (Path(r).resolve() for r in roots) if _inside_a_root(target, [r])),
               key=lambda r: len(r.parts))
    fds: list[int] = []
    try:
        if PINNED:
            fds = _pin(target, root)
            folder_fd = fds[-1]
            names = sorted(os.listdir(folder_fd))
            found = {name: os.stat(name, dir_fd=folder_fd, follow_symlinks=False) for name in names}
        else:
            names = sorted(os.listdir(target))
            found = {name: os.lstat(target / name) for name in names}
        kept_ids = set()
        for path in kept:
            try:
                seen = os.stat(path)
                kept_ids.add((seen.st_dev, seen.st_ino))
            except OSError:
                continue
        for name, noted in (expect or {}).items():
            # Through the opened folder: still the one chosen (see `chosen_files`).
            if (name in found) != (noted is not None) or (noted is not None and not _same(found[name], noted)):
                return Retired(False, shown, "not retired: it is not the folder that was chosen")
        for name in names:
            if not stat.S_ISREG(found[name].st_mode):
                return Retired(False, shown, f"not retired: it holds {name}, which is not a plain file")
            if ((found[name].st_dev, found[name].st_ino) in kept_ids
                    or any(_same_file(target / name, k) for k in kept)):
                return Retired(False, shown, f"not retired: it holds {name}, which was just filed")
        for done, name in enumerate(names):
            if fds:
                now = os.stat(name, dir_fd=fds[-1], follow_symlinks=False)
                if ((now.st_dev, now.st_ino) != (found[name].st_dev, found[name].st_ino)
                        or (now.st_dev, now.st_ino) in kept_ids):
                    # Another file was moved onto the name since it was checked.
                    why = f"{name} changed while the folder was retired"
                    return Retired(False, shown, f"could not delete it: {why}" if done else f"not retired: {why}")
                os.unlink(name, dir_fd=fds[-1])
            else:
                os.unlink(target / name)
        if fds:
            os.rmdir(target.name, dir_fd=fds[-2])
        else:
            os.rmdir(target)
    except OSError as exc:
        return Retired(False, shown, f"could not delete it: {exc.strerror or type(exc).__name__}")
    finally:
        for fd in fds:
            os.close(fd)
    return Retired(True, shown, f"replaced folder deleted with its {len(names)} file(s)")
