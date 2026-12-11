"""Moving a game between two linked ROMarrs: whole, resumable and checked.

`federation.py` decides who may take what. This module is the mechanics of
taking it, on both ends:

* **The owner's side** turns one shared library row into the exact set of
  files that make up the game (`game_set`). A cartridge ROM is one file; a
  disc can be a `.cue` with its tracks; a PC game or a Switch title with its
  update and DLC is a folder. The set is resolved by the owner from its own
  library and the caller only ever names a member that is already in it, so
  a peer never hands this server a path.
* **The receiving side** downloads each member with `download_to`, which
  resumes an interrupted file with an HTTP `Range` request guarded by the
  file's `ETag` (so a file that changed on the owner's disk starts over
  rather than being spliced), and every member's SHA-256 is checked against
  the owner's before anything is imported (`HashCache` on the owner's side).
* Paths in a manifest come from another computer, so `safe_relative` holds
  them to a strict shape before they touch a disk: no absolute paths, no
  `..`, no drive letters, no names Windows reserves.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath

#: Most files one shared game may hold. Far past any real game folder, and a
#: ceiling on how much work one manifest request can make the owner do.
MAX_SET_FILES = 20_000

#: Sheets whose tracks travel with them.
SHEETS = (".cue", ".gdi", ".m3u")

#: Names Windows will not create, whatever the extension.
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul",
                     *(f"com{i}" for i in range(1, 10)),
                     *(f"lpt{i}" for i in range(1, 10))}

#: How long a partly downloaded game is kept for a resume before it is
#: treated as abandoned and cleared away.
STAGING_MAX_AGE = 14 * 24 * 3600


class TransferCancelled(Exception):
    """The person cancelled the transfer while a file was arriving."""


def _regular_file(path: Path, root: Path) -> bool:
    """A real file (not a link) that resolves inside `root`."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def _sheet_references(sheet: Path) -> list[str]:
    """The file names a `.cue`, `.gdi` or `.m3u` points at."""
    from .selection import _cue_and_gdi_names, _playlist_names

    text = sheet.read_text(encoding="utf-8", errors="replace")
    if sheet.suffix.lower() == ".m3u":
        return list(_playlist_names(text))
    return list(_cue_and_gdi_names(text))


def game_set(path: Path, root: Path) -> tuple[str, list[tuple[str, Path]]]:
    """The files that make up the game at `path`, as `(folder, members)`.

    `members` pairs each file's path relative to the game (POSIX slashes) with
    where it is on this disk. `folder` is the name the receiver files the game
    under when it is more than one file, and "" for a single file.

    Raises `ValueError` when the set is incomplete (a sheet whose track is
    missing), would escape `root`, or is larger than `MAX_SET_FILES`; sending
    part of a disc produces a game that will not boot, which is worse than an
    honest refusal.
    """
    root = Path(root).resolve()
    path = Path(path)
    if path.is_symlink():
        raise ValueError("that game is a link, which ROMarr does not share")
    if path.is_dir():
        base = path.resolve()
        if not base.is_relative_to(root):
            raise ValueError("that game is outside the shared library")
        members: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames
                                 if not (Path(dirpath) / d).is_symlink())
            for name in sorted(filenames):
                candidate = Path(dirpath) / name
                if not _regular_file(candidate, base):
                    continue
                members.append((candidate.relative_to(base).as_posix(), candidate))
                if len(members) > MAX_SET_FILES:
                    raise ValueError("that game folder holds too many files to share")
        if not members:
            raise ValueError("that game folder is empty")
        return base.name, members
    if not _regular_file(path, root):
        raise ValueError("that game is not a readable file in the shared library")
    resolved = path.resolve()
    if resolved.suffix.lower() not in SHEETS:
        return "", [(resolved.name, resolved)]

    # A sheet and the tracks it names, which live beside it. An .m3u can name
    # .cue sheets, whose tracks come along too (one level, which is all a
    # playlist of discs ever needs).
    folder = resolved.parent
    ordered: list[tuple[str, Path]] = [(resolved.name, resolved)]
    seen = {resolved.name.casefold()}
    pending = [resolved]
    while pending:
        sheet = pending.pop(0)
        for ref in _sheet_references(sheet):
            name = PurePosixPath(ref.replace("\\", "/")).name
            if not name or name.casefold() in seen:
                continue
            track = folder / name
            if not _regular_file(track, root):
                raise ValueError(f"the disc is incomplete on this server: {name} is missing")
            seen.add(name.casefold())
            ordered.append((name, track.resolve()))
            if track.suffix.lower() in (".cue", ".gdi") and sheet.suffix.lower() == ".m3u":
                pending.append(track.resolve())
    if len(ordered) == 1:
        raise ValueError("that disc sheet names no track files")
    return resolved.stem, ordered


def etag(path: Path) -> str:
    """A validator that changes whenever the file's bytes may have."""
    info = Path(path).stat()
    return f'"{info.st_size:x}-{info.st_mtime_ns:x}"'


class HashCache:
    """SHA-256 of files on this disk, remembered while they stay unchanged.

    A big game is hashed once, not on every request a resume or a second
    friend makes. The key is the path with its size and modification time, so
    an edited file is hashed again rather than served with a stale digest.
    """

    def __init__(self, limit: int = 4096):
        self._limit = limit
        self._items: OrderedDict[tuple[str, int, int], str] = OrderedDict()
        self._lock = threading.Lock()

    def sha256(self, path: Path) -> str:
        """The file's SHA-256 as lowercase hex."""
        path = Path(path)
        info = path.stat()
        key = (str(path), info.st_size, info.st_mtime_ns)
        with self._lock:
            found = self._items.get(key)
            if found is not None:
                self._items.move_to_end(key)
                return found
        digest = sha256_file(path)
        with self._lock:
            self._items[key] = digest
            while len(self._items) > self._limit:
                self._items.popitem(last=False)
        return digest


def sha256_file(path: Path) -> str:
    """Hash a file without holding it in memory."""
    sha = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def safe_relative(raw: str) -> PurePosixPath:
    """A member path from another computer, or `ValueError`.

    Every part must be a plain file or folder name that Windows, macOS and
    Linux can all create, because the receiving ROMarr may be any of them and
    the sending one may be compromised.
    """
    text = str(raw or "")
    if not text or len(text) > 1024 or "\\" in text or ":" in text:
        raise ValueError("unsafe file name in the transfer")
    if any(ord(ch) < 32 for ch in text):
        raise ValueError("unsafe file name in the transfer")
    rel = PurePosixPath(text)
    if rel.is_absolute() or not rel.parts or len(rel.parts) > 32:
        raise ValueError("unsafe file name in the transfer")
    for part in rel.parts:
        if part in (".", "..") or part != part.strip() or part.endswith("."):
            raise ValueError("unsafe file name in the transfer")
        if len(part) > 240 or re.search(r'[<>"|?*]', part):
            raise ValueError("unsafe file name in the transfer")
        if part.split(".", 1)[0].casefold() in _WINDOWS_RESERVED:
            raise ValueError("unsafe file name in the transfer")
    return rel


def safe_folder(raw: str) -> str:
    """A game folder name from a manifest: one safe part, or ""."""
    text = str(raw or "").strip()
    if not text:
        return ""
    rel = safe_relative(text)
    if len(rel.parts) != 1:
        raise ValueError("unsafe folder name in the transfer")
    return rel.parts[0]


def staging_key(*parts: str) -> str:
    """A stable folder name for one game from one friend.

    The same game from the same friend lands in the same staging folder every
    time, so asking for it again after a failure or a restart resumes the
    files already there instead of starting over.
    """
    material = "\x00".join(str(p or "") for p in parts).encode()
    return hashlib.sha256(material).hexdigest()[:24]


def clear_stale_staging(base: Path, max_age: float = STAGING_MAX_AGE) -> int:
    """Remove partial transfers nobody came back for."""
    import shutil

    removed = 0
    if not Path(base).is_dir():
        return 0
    cutoff = time.time() - max_age
    for child in Path(base).iterdir():
        try:
            if child.is_dir() and not child.is_symlink() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def download_to(get: Callable, bases: Iterable[str], path_qs: str, headers: dict,
                dest: Path, size: int, *, cancelled: Callable[[], bool] = lambda: False,
                progress: Callable[[int], None] = lambda done: None,
                attempts: int = 5, backoff: float = 1.0,
                connect_timeout: Callable[[str], float] = lambda base: 15) -> dict:
    """Download one file into `dest`, resuming whatever is already there.

    The file arrives as `dest` + ".part" and is renamed only once it is
    exactly `size` bytes (when `size` is known), so a half file never looks
    like a whole one. Between attempts the partial file is kept and the next
    request asks only for the rest, with `If-Range` carrying the validator the
    owner sent, so a file that changed on the owner's disk is sent again from
    the start instead of being spliced onto old bytes.

    `get` is `requests.get` or a stand-in with the same signature. `bases` are
    tried in order on every attempt (home network first). A `size` of 0 means
    unknown: it is then taken from the first response that states it. Returns
    the headers of the last response, which an older friend uses to say the
    file's name.
    """
    import requests

    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    tag_file = dest.with_name(dest.name + ".etag")
    if dest.is_file() and (size <= 0 or dest.stat().st_size == size):
        progress(dest.stat().st_size)
        return {}
    seen_headers: dict = {}
    dest.parent.mkdir(parents=True, exist_ok=True)
    bases = list(bases)
    last_err = ""
    for attempt in range(max(1, attempts)):
        if cancelled():
            raise TransferCancelled()
        have = part.stat().st_size if part.is_file() else 0
        if size > 0 and have > size:
            part.unlink()
            have = 0
        if size > 0 and have == size:
            break
        validator = tag_file.read_text(encoding="utf-8").strip() if tag_file.is_file() else ""
        request_headers = dict(headers)
        if have:
            request_headers["Range"] = f"bytes={have}-"
            if validator:
                request_headers["If-Range"] = validator
        response = None
        for base in bases:
            try:
                response = get(base.rstrip("/") + path_qs, headers=request_headers,
                               stream=True, timeout=(connect_timeout(base), 120),
                               allow_redirects=False)
            except requests.RequestException as err:
                last_err = str(err)
                continue
            break
        if response is None:
            time.sleep(backoff * (attempt + 1))
            continue
        try:
            if response.status_code == 416 and have and size > 0 and have >= size:
                break
            if response.status_code not in (200, 206):
                try:
                    msg = (response.json() or {}).get("error") or f"HTTP {response.status_code}"
                except ValueError:
                    msg = f"HTTP {response.status_code}"
                if response.status_code in (401, 403, 404, 409):
                    raise ValueError(msg)
                last_err = msg
                time.sleep(backoff * (attempt + 1))
                continue
            mode = "wb"
            done = 0
            if response.status_code == 206:
                match = re.match(r"bytes (\d+)-", response.headers.get("Content-Range", ""))
                if not match or int(match.group(1)) != have:
                    # Not the piece that was asked for; start the file over.
                    response.close()
                    part.unlink(missing_ok=True)
                    continue
                mode, done = "ab", have
            seen_headers = dict(response.headers)
            if size <= 0:
                total = re.search(r"/(\d+)$", response.headers.get("Content-Range", ""))
                if total:
                    size = int(total.group(1))
                elif response.status_code == 200 and response.headers.get("Content-Length", "").isdigit():
                    size = int(response.headers["Content-Length"])
            new_tag = response.headers.get("ETag", "")
            if new_tag:
                tag_file.write_text(new_tag, encoding="utf-8")
            progress(done)
            try:
                with part.open(mode) as handle:
                    for chunk in response.iter_content(chunk_size=262144):
                        if cancelled():
                            raise TransferCancelled()
                        if not chunk:
                            continue
                        handle.write(chunk)
                        done += len(chunk)
                        if size > 0 and done > size:
                            raise ValueError("the friend sent more bytes than the file holds")
                        progress(done)
            except requests.RequestException as err:
                last_err = f"the connection dropped: {err}"
                time.sleep(backoff * (attempt + 1))
                continue
            if size <= 0 or done == size:
                break
            last_err = "the connection closed before the file was complete"
        finally:
            response.close()
    else:
        raise ValueError(last_err or "could not download from your friend")
    have = part.stat().st_size if part.is_file() else 0
    if size > 0 and have != size:
        raise ValueError(last_err or "the file did not arrive complete")
    os.replace(part, dest)
    tag_file.unlink(missing_ok=True)
    return seen_headers
