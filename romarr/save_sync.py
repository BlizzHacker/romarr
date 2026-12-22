"""Keep game saves the same on every device that opts in.

A save file (a battery save such as ``.srm``) or a save state written on one
device should be there on the next device that plays the game. This module
syncs the save folders of this ROMarr with one other place at a time:

* a linked ROMarr (your own server, through the link from Friends),
* a RomM server, through its own saves and states API, which is where
  Argosy, Grout and RomM's web player keep theirs,
* a plain folder, such as a network share another tool also writes to.

**Nothing is ever overwritten silently.** Every file this module is about to
replace, here or on the other side, is first copied into a backups folder
under ROMarr's data folder, so any earlier version can be put back. When
both sides changed the same file since the last sync, that is a conflict:
the newer copy is kept as the current one on both sides, the other copy is
kept as a backup, and the conflict is listed so you can swap them.

**Deleting is never synced.** A save missing on one side is copied back
from the other. Losing a file by accident is worse than keeping one you
meant to delete.

**It is opt-in at every step.** Nothing syncs until save sync is switched on
for this device and at least one place to sync with is chosen. A linked
ROMarr also has to allow it from its own side.

The three-way comparison is the whole idea: for each file this device
remembers the version it last agreed with the other side (the *base*). If
only one side moved away from the base, that side's copy wins. If both did,
it is a conflict. A remote that cannot say a file's hash (RomM) reports a
version string instead, and the file is downloaded and hashed only when that
version changed since the last sync.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Protocol
from urllib.parse import urlsplit

from .file_tables import ledger_of, ledger_rows
from .moved_files import Shelf, reach
from .peer_transfer import safe_relative

log = logging.getLogger(__name__)

#: The two kinds of file synced. A save file is the game's own save and works
#: across emulators of one system; a save state is a snapshot of one emulator.
KINDS = ("saves", "states")

#: The largest single file synced. Generous for save states of the biggest
#: systems, and a ceiling on what a misbehaving peer can make this one store.
#: The most downloaded save data one pass keeps in memory for reuse.
FETCH_KEEP_BYTES = 256 * 1024 * 1024
MAX_SAVE_BYTES = 128 * 1024 * 1024

#: A file changed this recently may still be being written by an emulator,
#: so it waits for the next pass rather than being copied half-written.
SETTLE_SECONDS = 5.0

#: Backups kept per file. Older ones are removed once this many exist.
BACKUPS_PER_FILE = 20

#: Names never synced: partial downloads, editor and OS litter.
_JUNK = re.compile(r"(^\.|~$|\.(tmp|part|partial|bak|lock)$|^thumbs\.db$|^desktop\.ini$)",
                   re.IGNORECASE)

#: Extensions RomM accepts as saves or states. Everything else in a save
#: folder (thumbnails, configs) still syncs between ROMarrs and folders.
SAVE_EXTENSIONS = frozenset({
    ".srm", ".sav", ".sa1", ".sa2", ".eep", ".fla", ".sra", ".mpk", ".mcr",
    ".mcd", ".mc", ".ps2", ".dsv", ".nv", ".rtc", ".bkr", ".bcr", ".brm",
    ".dat", ".bin", ".gci", ".raw", ".vmu", ".vms", ".ram", ".hi", ".nvram",
})
_STATE_NAME = re.compile(r"\.(state\d*|ss\d+|st\d+|sstate|savestate|gqs|gqs\d+|mst|fcs|fc\d)"
                         r"(\.auto)?$", re.IGNORECASE)


#: ``SaveFolders.write`` with no expectation about what is there now.
_ANY = object()


def utc_stamp(when: float | None = None) -> str:
    """A UTC timestamp that sorts and is safe in a file name."""
    moment = datetime.fromtimestamp(when if when is not None else time.time(), timezone.utc)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def game_stem(name: str) -> str:
    """The game a save belongs to, from its file name.

    Emulators name a save after the game file: ``Chrono Trigger (USA).srm``,
    ``Chrono Trigger (USA).state1``, ``Chrono Trigger (USA).state.auto``.
    """
    base = PurePosixPath(str(name)).name
    stripped = _STATE_NAME.sub("", base)
    if stripped != base:
        return stripped
    return PurePosixPath(base).stem if "." in base else base


def is_rommable(kind: str, name: str) -> bool:
    """Whether RomM would take this file as a save (or a state)."""
    lowered = str(name).lower()
    if kind == "states":
        return bool(_STATE_NAME.search(lowered))
    return PurePosixPath(lowered).suffix in SAVE_EXTENSIONS


def safe_save_path(raw: str) -> PurePosixPath:
    """A synced file's name, checked: ``<kind>/<path inside that folder>``.

    The path comes from the other side, so it must name a known kind and must
    not be able to leave the save folder or be unstorable on Windows.
    """
    rel = safe_relative(raw)
    if len(rel.parts) < 2 or rel.parts[0] not in KINDS:
        raise ValueError("a save path starts with saves/ or states/")
    return rel


# -- what one side has ------------------------------------------------------------

@dataclass
class Entry:
    """One file as one side sees it.

    ``key`` is how the two sides match files up. ``sha256`` may be empty when
    the side cannot say (RomM); ``version`` then tells whether it changed.
    """

    key: str
    size: int
    mtime: float
    sha256: str = ""
    version: str = ""
    ref: object = None


@dataclass
class Action:
    """What one pass decided for one file."""

    key: str
    op: str                      # same | upload | download | conflict
    winner: str = ""             # for a conflict: "local" or "remote"


def plan(local: dict[str, Entry], remote: dict[str, Entry],
         base: dict[str, str]) -> list[Action]:
    """Decide, per file, which way it goes. Pure, so it is proven offline.

    ``base`` maps a key to the hash both sides last agreed on. Every remote
    entry must carry a hash by the time this runs.
    """
    out: list[Action] = []
    for key in sorted(set(local) | set(remote)):
        mine, theirs = local.get(key), remote.get(key)
        if theirs is None:
            out.append(Action(key, "upload"))
            continue
        if mine is None:
            out.append(Action(key, "download"))
            continue
        if mine.sha256 == theirs.sha256:
            out.append(Action(key, "same"))
            continue
        agreed = base.get(key, "")
        if agreed and agreed == mine.sha256:
            out.append(Action(key, "download"))
        elif agreed and agreed == theirs.sha256:
            out.append(Action(key, "upload"))
        else:
            winner = "local" if mine.mtime >= theirs.mtime else "remote"
            out.append(Action(key, "conflict", winner))
    return out


# -- the other side -----------------------------------------------------------------

class SaveConflict(RuntimeError):
    """The other side's copy changed while this pass was running."""


class Remote(Protocol):
    """One place saves are synced with."""

    #: Stable id for the ledger, such as ``peer:9f2c...`` or ``romm``.
    id: str
    #: Shown to the person.
    label: str

    def key_for(self, path: str) -> str: ...

    def list(self) -> dict[str, Entry]: ...

    def fetch(self, entry: Entry) -> bytes: ...

    def put(self, path: str, data: bytes, mtime: float, current: Entry | None,
            base_sha: str) -> Entry: ...

    def local_path_for(self, entry: Entry, local: "SaveFolders") -> str: ...


# -- this device's save folders -------------------------------------------------------

@dataclass
class SaveFolders:
    """This device's save folders: one per kind, plus where backups go."""

    roots: dict[str, Path]
    data_dir: Path
    _hashes: dict = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def backup_root(self) -> Path:
        return self.data_dir / "save-sync" / "backups"

    def path_of(self, rel: str) -> Path:
        """The file a checked ``kind/...`` path names here."""
        parts = safe_save_path(rel).parts
        root = self.roots.get(parts[0])
        if root is None:
            raise ValueError(f"no {parts[0]} folder is set on this device")
        target = root.joinpath(*parts[1:])
        if not target.resolve().is_relative_to(root.resolve()):
            raise ValueError("that path leaves the save folder")
        return target

    def _sha(self, path: Path, info: os.stat_result) -> str:
        token = (str(path), info.st_size, info.st_mtime_ns)
        cached = self._hashes.get(token[0])
        if cached and cached[0] == token:
            return cached[1]
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            # The name may have been given to a new copy since it was looked at.
            if not _same_file(os.fstat(handle.fileno()), info):
                raise _Changed(path)
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        value = digest.hexdigest()
        self._hashes[token[0]] = (token, value)
        return value

    def scan(self, *, settle: float = SETTLE_SECONDS) -> tuple[dict[str, Entry], list[str]]:
        """Every syncable file, keyed ``kind/relative/path``; plus files skipped and why."""
        found, skipped, _held = self.scan_full(settle=settle)
        return found, skipped

    def scan_full(self, *, settle: float = SETTLE_SECONDS
                  ) -> tuple[dict[str, Entry], list[str], set[str]]:
        """Like :meth:`scan`, plus the files that are here but left out this time.

        A file still being written, too large or unreadable is *held*: it
        exists, so nothing may be copied over it, but it is not compared yet.
        """
        found: dict[str, Entry] = {}
        skipped: list[str] = []
        held: set[str] = set()
        now = time.time()
        for kind, root in self.roots.items():
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for name in filenames:
                    path = Path(dirpath) / name
                    rel = f"{kind}/{path.relative_to(root).as_posix()}"
                    if _JUNK.search(name) or path.is_symlink():
                        continue
                    try:
                        safe_save_path(rel)
                        info = path.stat()
                    except (ValueError, OSError):
                        skipped.append(f"{rel}: a name other devices cannot store")
                        continue
                    if info.st_size > MAX_SAVE_BYTES:
                        skipped.append(f"{rel}: larger than {MAX_SAVE_BYTES // (1024 * 1024)} MB")
                        held.add(rel)
                        continue
                    if settle and now - info.st_mtime < settle:
                        skipped.append(f"{rel}: still being written")
                        held.add(rel)
                        continue
                    # Checked after the name was seen and before it is read:
                    # a copy being filled always has its marker until it is whole.
                    marker = _marker_holding(path, info, filenames, now)
                    if marker is not None:
                        skipped.append(f"{rel}: still being written by a sync "
                                       f"(if none is running, the copy is unfinished; "
                                       f"remove {marker.name} after checking it)")
                        held.add(rel)
                        continue
                    try:
                        sha = self._sha(path, info)
                        # Looked at again once read: a writer that replaced the
                        # file meanwhile has a new copy there, or a marker for it.
                        changed = not _same_file(path.stat(), info)
                        late = None if changed else _marker_holding(
                            path, info, os.listdir(path.parent), time.time())
                    except _Changed:
                        changed, late = True, None
                    except OSError:
                        skipped.append(f"{rel}: could not be read")
                        held.add(rel)
                        continue
                    if changed or late is not None:
                        skipped.append(f"{rel}: changed while it was read")
                        held.add(rel)
                        continue
                    found[rel] = Entry(rel, info.st_size, info.st_mtime, sha,
                                       version=sha, ref=rel)
        return found, skipped, held

    def read(self, rel: str) -> bytes:
        return self.path_of(rel).read_bytes()

    def backup(self, label: str, rel: str, data: bytes, *, reason: str = "replaced") -> Path:
        """Keep a copy of ``data`` (the version about to be replaced) and return where it went."""
        safe = safe_save_path(rel)
        folder = self.backup_root / _slug(label) / Path(*safe.parts)
        folder.mkdir(parents=True, exist_ok=True)
        digest = sha256_bytes(data)
        for existing in folder.iterdir():
            named = _BACKUP_NAME.match(existing.name)
            # The same bytes kept for the same reason share one copy; a
            # conflict copy keeps its own name, so the card can say which
            # side it came from.
            if (existing.is_file() and named and named.group(2) == digest[:12]
                    and named.group(3) == reason):
                return existing
        target = folder / f"{utc_stamp()}-{digest[:12]}-{reason}{''.join(PurePosixPath(safe.name).suffixes[-1:])}"
        _atomic_write(target, data, None)
        # The copy just made is always kept, even when its name sorts first
        # (the clock went back, say): the caller deletes its own copy of
        # these bytes on the strength of it.
        others = sorted((p for p in folder.iterdir() if p.is_file() and p != target),
                        key=lambda p: p.name)
        for old in others[:max(0, len(others) - (BACKUPS_PER_FILE - 1))]:
            old.unlink(missing_ok=True)
        return target

    def write(self, rel: str, data: bytes, mtime: float | None, *, label: str,
              expect: object = _ANY) -> Path:
        """Replace one save here, keeping the old copy as a backup first.

        ``expect`` is the hash the caller last saw here (``""`` for no file).
        When the file is now something else, it changed after the caller
        looked, so it is left alone and :class:`SaveConflict` is raised.
        """
        target = self.path_of(rel)
        with self._lock:
            old = target.read_bytes() if target.is_file() else None
            if expect is not _ANY:
                now = sha256_bytes(old) if old is not None else ""
                if now != expect and old != data:
                    raise SaveConflict("it changed here while syncing")
            if old is None:
                _atomic_create(target, data, mtime)
                return target
            if old == data:
                return target
            self._replace(label, rel, target, old, data, mtime)
        return target

    def _replace(self, label: str, rel: str, target: Path, old: bytes, data: bytes,
                 mtime: float | None) -> None:
        """Swap ``old`` for ``data`` without losing a save an emulator writes meanwhile.

        The lock above keeps ROMarr's own writers apart, not the emulator. So
        the live file is first moved aside, which is atomic: whatever it held
        at that moment is now in hand. When that is not ``old``, the emulator
        wrote after ROMarr looked, so it is put back and nothing is replaced.
        The new copy then goes in only where no file has the name yet, so a
        save the emulator writes after the move is never overwritten either.
        """
        fd, aside_name = tempfile.mkstemp(dir=target.parent, prefix=".save-aside-")
        os.close(fd)
        aside = Path(aside_name)
        try:
            os.replace(target, aside)
        except BaseException:
            aside.unlink(missing_ok=True)
            raise
        # The moved-aside copy is deleted only once it is live again or kept
        # as a backup. If neither can be done, it stays beside the save.
        safe = False
        kept: set[str] = {sha256_bytes(old)}
        try:
            displaced = aside.read_bytes()
            kept.add(sha256_bytes(displaced))
            if displaced != old:
                try:
                    self.backup(label, rel, displaced)
                    safe = True
                except OSError:
                    log.warning("could not back up %s before putting it back", rel)
                safe = _put_back(aside, target) or safe
                raise SaveConflict("it changed here while syncing")
            self.backup(label, rel, old)
            safe = True
            try:
                _atomic_create(target, data, mtime)
            except SaveConflict:
                # A newer save was written after the move; it stays, and the
                # one moved aside is already backed up.
                raise SaveConflict("it changed here while syncing") from None
            except BaseException:
                _put_back(aside, target)
                raise
        except SaveConflict:
            raise
        except BaseException:
            # Backup storage failed, say: the live save goes back where it was.
            if not safe:
                safe = _put_back(aside, target)
            raise
        finally:
            if safe:
                safe = self._keep_late_write(label, rel, aside, kept)
            if safe:
                aside.unlink(missing_ok=True)
            elif aside.exists():
                log.warning("kept %s beside %s; it could not be put back or backed up",
                            aside.name, target)

    def _keep_late_write(self, label: str, rel: str, aside: Path, kept: set[str]) -> bool:
        """Back up what an emulator wrote into the moved-aside file through a handle it held open.

        Moving a file renames it; a program that already had it open keeps
        writing to it under its new name. Whatever it holds now that was not
        already kept becomes a backup of its own. False when it could not be
        read or kept, so the moved-aside file is left where it is.
        """
        try:
            late = aside.read_bytes()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if sha256_bytes(late) in kept:
            return True
        try:
            self.backup(label, rel, late, reason="late")
            return True
        except OSError:
            log.warning("could not back up a late write to %s", rel)
            return False

    def backups(self) -> list[dict]:
        """Every kept copy, newest first."""
        out = []
        root = self.backup_root
        if not root.is_dir():
            return out
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            parts = rel.parts
            if len(parts) < 4:
                continue
            info = path.stat()
            named = _BACKUP_NAME.match(parts[-1])
            reason = named.group(3) if named else "replaced"
            out.append({"id": rel.as_posix(), "source": parts[0],
                        "path": "/".join(parts[1:-1]), "kept": parts[-1][:16],
                        "version": named.group(2) if named else "",
                        "reason": "conflict" if reason.startswith("conflict") else "replaced",
                        "side": ("this device" if reason == "conflict-here" else
                                 "other side" if reason == "conflict-there" else ""),
                        "size": info.st_size})
        out.sort(key=lambda row: row["kept"], reverse=True)
        return out

    def restore(self, backup_id: str) -> dict:
        """Put a kept copy back as the current save (keeping the current one too)."""
        rel = safe_relative(backup_id)
        source = self.backup_root.joinpath(*rel.parts)
        if not source.resolve().is_relative_to(self.backup_root.resolve()) or not source.is_file():
            raise ValueError("no such backup")
        save_rel = "/".join(rel.parts[1:-1])
        self.write(save_rel, source.read_bytes(), time.time(), label="restored")
        return {"ok": True, "path": save_rel}


_BACKUP_NAME = re.compile(r"^(\d{8}T\d{6}Z)-([0-9a-f]{12})-([a-z-]+?)(?:\.|$)")


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(text or "")).strip("-.")
    return cleaned[:60] or "other"


def _atomic_write(target: Path, data: bytes, mtime: float | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".save-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if mtime:
            os.utime(temp, (mtime, mtime))
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)


def _put_back(aside: Path, target: Path) -> bool:
    """Return a moved-aside save to its name, unless a newer one has taken it.

    True when it is back; False when the name was taken or it could not be
    written, in which case the caller keeps ``aside``.
    """
    try:
        _create_new(target, aside.read_bytes(), aside.stat().st_mtime, link_from=aside)
        return True
    except SaveConflict:
        return False
    except OSError:
        log.warning("could not put %s back", target)
        return False


def _create_new(target: Path, data: bytes, mtime: float | None, *, link_from: Path) -> None:
    """Give ``target`` these bytes only if nothing has that name; else :class:`SaveConflict`.

    A hard link from the finished temporary file is used where the storage
    has them, so the name appears whole. Where it has none (some network
    shares and phone storage, such as Android's shared storage), the name is
    created with O_EXCL, which also fails when anything has taken it, and
    then filled. Each writer first makes a hidden marker of its own beside it
    (:func:`writing_marker`), names its copy in that marker before any byte
    goes in, and removes only that marker once every byte is in. No writer
    removes or reuses another's marker, so one that stalls (Android can pause
    an app for any length of time) stays held however long it takes. Neither
    path ever replaces an existing file.
    """
    try:
        os.link(link_from, target)
        return
    except FileExistsError:
        raise SaveConflict("a save with this name appeared while syncing") from None
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    marker = writing_marker(target, secrets.token_hex(8))
    os.close(os.open(marker, flags, 0o666))
    keep_marker = False
    try:
        try:
            fd = os.open(target, flags, 0o666)
        except FileExistsError:
            raise SaveConflict("a save with this name appeared while syncing") from None
        try:
            try:
                # Which copy the marker is about, written while it is still empty.
                marker.write_text(str(os.fstat(fd).st_ino), encoding="ascii")
            except BaseException:
                os.close(fd)
                raise
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if mtime:
                os.utime(target, (mtime, mtime))
        except BaseException:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                # The unfinished copy is still there, so its marker stays
                # and no scan ever reads it.
                keep_marker = True
                log.warning("could not remove the unfinished %s; %s keeps it held",
                            target, marker.name)
            raise
    finally:
        if not keep_marker:
            marker.unlink(missing_ok=True)


WRITING_SUFFIX = ".romarr-writing"
#: How long a marker whose writer had not yet made its copy keeps holding the name.
ABANDONED_MARKER_SECONDS = 600


def writing_marker(target: Path, token: str) -> Path:
    """The hidden file one writer keeps while it fills ``target``."""
    return target.parent / f".{target.name}{WRITING_SUFFIX}.{token}"


class _Changed(OSError):
    """The file at a name is no longer the one that was looked at."""


def _same_file(now: os.stat_result, seen: os.stat_result) -> bool:
    return (now.st_ino == seen.st_ino and now.st_dev == seen.st_dev
            and now.st_size == seen.st_size and now.st_mtime_ns == seen.st_mtime_ns)


def writing_markers(target: Path) -> list[Path]:
    """Every writer's marker for ``target`` that is there now."""
    try:
        names = os.listdir(target.parent)
    except OSError:
        return []
    return [target.parent / n for n in names if _is_marker_for(n, target.name)]


def _is_marker_for(entry: str, name: str) -> bool:
    prefix = f".{name}{WRITING_SUFFIX}"
    return entry == prefix or entry.startswith(prefix + ".")


def _marker_holding(path: Path, info: os.stat_result, names: Iterable[str],
                    now: float) -> Path | None:
    """The marker that says ``path`` may not be whole yet, or None.

    A marker naming this file holds it for as long as it is there. An empty
    one belongs to a writer that had not made its copy when it last wrote;
    it holds the name for :data:`ABANDONED_MARKER_SECONDS`, and an empty file
    for as long as it is there, since that writer may yet be about to fill
    it. A marker naming another file is about an earlier copy and holds
    nothing. A marker that cannot be read holds the file.
    """
    for entry in names:
        if not _is_marker_for(entry, path.name):
            continue
        marker = path.parent / entry
        try:
            names_copy = marker.read_text(encoding="ascii").strip()
            age = now - marker.stat().st_mtime
        except FileNotFoundError:
            continue  # its writer finished
        except (OSError, ValueError):
            return marker
        if not names_copy:
            if info.st_size == 0 or age < ABANDONED_MARKER_SECONDS:
                return marker
            continue
        if names_copy in (str(info.st_ino), "0"):
            return marker
    return None


def _atomic_create(target: Path, data: bytes, mtime: float | None) -> None:
    """Write a file that must not exist yet; :class:`SaveConflict` if it appeared."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".save-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if mtime:
            os.utime(temp, (mtime, mtime))
        _create_new(target, data, mtime, link_from=Path(temp))
    finally:
        Path(temp).unlink(missing_ok=True)


def read_limited(chunks: Iterable[bytes], limit: int = MAX_SAVE_BYTES) -> bytes:
    """Join streamed chunks, refusing more than ``limit`` bytes as they arrive."""
    out = bytearray()
    for chunk in chunks:
        out += chunk
        if len(out) > limit:
            raise ValueError(f"larger than {limit // (1024 * 1024)} MB")
    return bytes(out)


# -- the ledger: what each side last agreed on --------------------------------------

class Ledger:
    """Per remote, per file: the hash and remote version both sides last agreed on.

    `shelf` is where it is kept instead of `path` when there is a database.
    """

    def __init__(self, path: Path, shelf: Shelf | None = None):
        self.path = path
        self._shelf = shelf
        self._lock = threading.Lock()
        if shelf is not None:
            self.data = self._from_shelf()
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.data: dict[str, dict[str, dict]] = data if isinstance(data, dict) else {}

    def _from_shelf(self) -> dict[str, dict[str, dict]]:
        """Read the table. A pass without the ledger would take every save for a conflict."""
        try:
            reach(self._shelf.move_in)
        except ValueError:
            raise OSError(f"{self.path} is damaged. It was left as it is; restore it, or move it "
                          "away to start again.") from None
        return ledger_of(reach(self._shelf.load))

    def for_remote(self, remote_id: str) -> dict[str, dict]:
        return self.data.setdefault(remote_id, {})

    def save(self) -> None:
        with self._lock:
            if self._shelf is not None:
                reach(lambda: self._shelf.save(ledger_rows(self.data)))
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.path, json.dumps(self.data, indent=1, sort_keys=True).encode(), None)


# -- one pass -------------------------------------------------------------------------

@dataclass
class Report:
    """What one pass with one remote did."""

    remote: str
    uploaded: list[str] = field(default_factory=list)
    downloaded: list[str] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    #: Files whose copy failed (a full disk, a refused upload), unlike
    #: ``skipped``, which are left for a later pass on purpose.
    failed: list[str] = field(default_factory=list)
    unchanged: int = 0
    error: str = ""

    def as_dict(self) -> dict:
        return {"remote": self.remote, "uploaded": self.uploaded,
                "downloaded": self.downloaded, "conflicts": self.conflicts,
                "skipped": self.skipped[:50], "failed": self.failed[:50],
                "unchanged": self.unchanged, "error": self.error, "finished": utc_stamp()}


def sync_once(folders: SaveFolders, remote: Remote, ledger: Ledger, *,
              settle: float = SETTLE_SECONDS) -> Report:
    """Sync this device's save folders with one remote, both ways."""
    report = Report(remote.label)
    try:
        scanned, report.skipped, held_here = folders.scan_full(settle=settle)
        remote_entries = remote.list()
    except Exception as err:            # noqa: BLE001 - one remote failing is reported, not raised
        report.error = str(err) or err.__class__.__name__
        return report
    agreed = ledger.for_remote(remote.id)

    # Match local files to the remote's keys. Two local files that map to one
    # key (two folders holding the same file name, for RomM) are ambiguous.
    local: dict[str, Entry] = {}
    local_path: dict[str, str] = {}
    clashes: set[str] = set()
    for rel, entry in scanned.items():
        key = remote.key_for(rel)
        if not key:
            continue
        if key in local:
            clashes.add(key)
            continue
        local[key] = Entry(key, entry.size, entry.mtime, entry.sha256, entry.version)
        local_path[key] = rel
    # A file left out of this scan (still being written, say) still exists:
    # nothing is copied either way for it until a pass can compare it.
    held: dict[str, str] = {}
    for rel in held_here:
        key = remote.key_for(rel)
        if key:
            held.setdefault(key, "")
            if key in local:
                clashes.add(key)
    for key in clashes:
        held[key] = "the same file name is in two of your save folders"
    for key, why in dict(getattr(remote, "held", None) or {}).items():
        held.setdefault(key, why)
    for key, entry in remote_entries.items():
        if entry.size > MAX_SAVE_BYTES:
            held.setdefault(key, f"larger than {MAX_SAVE_BYTES // (1024 * 1024)} MB on {remote.label}")
    for key, why in held.items():
        local.pop(key, None)
        local_path.pop(key, None)
        remote_entries.pop(key, None)
        if why:
            report.skipped.append(f"{key}: {why}")

    # Give every remote entry a hash, downloading only what changed since the
    # last agreed version. Downloads are kept for reuse only up to
    # FETCH_KEEP_BYTES in all; past that each is hashed and dropped, and
    # fetched again (and checked against that hash) when it is needed.
    fetched: dict[str, bytes] = {}
    kept_bytes = 0

    def keep(key: str, data: bytes) -> None:
        nonlocal kept_bytes
        if kept_bytes + len(data) <= FETCH_KEEP_BYTES:
            fetched[key] = data
            kept_bytes += len(data)

    for key, entry in list(remote_entries.items()):
        if entry.sha256:
            continue
        seen = agreed.get(key) or {}
        if seen.get("version") and seen.get("version") == entry.version:
            entry.sha256 = seen.get("sha256", "")
            continue
        try:
            data = remote.fetch(entry)
        except Exception as err:        # noqa: BLE001
            report.skipped.append(f"{key}: could not be read from {remote.label} ({err})")
            remote_entries.pop(key)
            local.pop(key, None)
            continue
        keep(key, data)
        entry.sha256 = sha256_bytes(data)
        del data

    base = {key: str(row.get("sha256") or "") for key, row in agreed.items()}

    def remote_bytes(entry: Entry) -> bytes:
        if entry.key in fetched:
            return fetched[entry.key]
        return remote.fetch(entry)

    def push(key: str) -> None:
        rel = local_path[key]
        data = folders.read(rel)
        if sha256_bytes(data) != local[key].sha256:
            raise SaveConflict("it changed here while syncing")
        current = remote_entries.get(key)
        if current is not None:
            # The copy about to be replaced on the other side is kept here.
            folders.backup(remote.label, rel, remote_bytes(current))
        stored = remote.put(rel, data, local[key].mtime, current, base.get(key, ""))
        agreed[key] = {"sha256": local[key].sha256, "version": stored.version}
        report.uploaded.append(rel)

    def pull(key: str, *, reason: str = "") -> str:
        entry = remote_entries[key]
        data = remote_bytes(entry)
        if sha256_bytes(data) != entry.sha256:
            raise SaveConflict("it changed on the other side while syncing")
        rel = local_path.get(key) or remote.local_path_for(entry, folders)
        # Only replace the copy this pass compared; one written since wins.
        seen_here = local[key].sha256 if key in local else ""
        folders.write(rel, data, entry.mtime, label=remote.label, expect=seen_here)
        agreed[key] = {"sha256": entry.sha256, "version": entry.version}
        if not reason:
            report.downloaded.append(rel)
        return rel

    for action in plan(local, remote_entries, base):
        key = action.key
        try:
            if action.op == "same":
                agreed[key] = {"sha256": local[key].sha256,
                               "version": remote_entries[key].version}
                report.unchanged += 1
            elif action.op == "upload":
                push(key)
            elif action.op == "download":
                pull(key)
            elif action.op == "conflict":
                rel = local_path[key]
                mine = folders.read(rel)
                theirs = remote_bytes(remote_entries[key])
                # Both copies are kept whichever wins.
                folders.backup(remote.label, rel, mine, reason="conflict-here")
                folders.backup(remote.label, rel, theirs, reason="conflict-there")
                if action.winner == "local":
                    push(key)
                    report.uploaded.remove(rel)
                else:
                    pull(key, reason="conflict")
                report.conflicts.append({
                    "path": rel, "kept": "this device" if action.winner == "local" else remote.label,
                    "detail": "Both changed since the last sync. The newer copy is now "
                              "current on both sides; the other is under Backups."})
        except SaveConflict as err:
            report.skipped.append(f"{key}: {err}; it is tried again next time")
        except Exception as err:        # noqa: BLE001 - one file failing does not stop the rest
            report.failed.append(f"{key}: {err or err.__class__.__name__}")
    ledger.save()
    return report


# -- remotes ----------------------------------------------------------------------------

class FolderRemote:
    """A folder another tool or device also writes saves to (a network share, say).

    Laid out like this device's folders: ``saves/...`` and ``states/...``.
    """

    def __init__(self, root: Path, label: str = "Shared folder", *,
                 settle: float = SETTLE_SECONDS):
        self.root = Path(root)
        self.settle = settle
        self.id = "folder:" + hashlib.sha256(str(self.root).encode()).hexdigest()[:12]
        self.label = label
        self._folders = SaveFolders({kind: self.root / kind for kind in KINDS},
                                    self.root)
        self.held: dict[str, str] = {}

    def key_for(self, path: str) -> str:
        return path

    def list(self) -> dict[str, Entry]:
        if not self.root.is_dir():
            raise OSError(f"{self.root} cannot be reached")
        # A file written in the last few seconds is held, not read: on storage
        # without hard links another device's copy appears by name before its
        # bytes are all in (see :func:`_create_new`), and a held file is
        # neither fetched nor written over.
        found, skipped, held = self._folders.scan_full(settle=self.settle)
        reasons = dict(item.split(": ", 1) for item in skipped if ": " in item)
        self.held = {rel: f"{reasons.get(rel, 'too large or unreadable')} on {self.label}"
                     for rel in held}
        return found

    def fetch(self, entry: Entry) -> bytes:
        path = self._folders.path_of(entry.key)
        if path.stat().st_size > MAX_SAVE_BYTES:
            raise ValueError(f"larger than {MAX_SAVE_BYTES // (1024 * 1024)} MB")
        return path.read_bytes()

    def put(self, path, data, mtime, current, base_sha):
        target = self._folders.path_of(path)
        if current is None:
            # Nothing was there when this pass looked; one that appeared
            # since (another device) is never replaced unseen.
            _atomic_create(target, data, mtime)
        else:
            # Only the copy this pass compared is replaced: it is moved aside
            # first and checked, so one another device wrote since stays.
            try:
                self._folders.write(path, data, mtime, label="replaced-here",
                                    expect=current.sha256)
            except SaveConflict:
                raise SaveConflict("it changed on the shared folder while syncing") from None
        digest = sha256_bytes(data)
        return Entry(path, len(data), mtime, digest, version=digest)

    def local_path_for(self, entry, local):
        return entry.key


class PeerRemote:
    """A linked ROMarr that allows saves to be synced with it (`share_saves`)."""

    def __init__(self, peer, call: Callable[..., object]):
        self.peer = peer
        self.id = f"peer:{peer.peer_id}"
        self.label = peer.name or "Linked ROMarr"
        #: ``call(method, path_qs, data=None, headers=None, read=None)``
        #: returns a requests.Response, or ``read(response)`` for a streamed
        #: one, trying the home address first.
        self._call = call

    def key_for(self, path: str) -> str:
        return path

    def list(self) -> dict[str, Entry]:
        response = self._call("GET", "/api/v1/peer/saves")
        if response.status_code == 403:
            raise PermissionError(f"{self.label} has not allowed save sync for this device")
        if response.status_code == 404:
            raise PermissionError(f"{self.label} runs a ROMarr without save sync; update it")
        if not response.ok:
            raise OSError(f"{self.label} answered HTTP {response.status_code}")
        out = {}
        for row in (response.json() or {}).get("items") or []:
            try:
                key = safe_save_path(str(row.get("path") or "")).as_posix()
            except ValueError:
                continue
            out[key] = Entry(key, int(row.get("size") or 0), float(row.get("mtime") or 0),
                             str(row.get("sha256") or ""), str(row.get("sha256") or ""))
        return out

    def fetch(self, entry: Entry) -> bytes:
        from urllib.parse import quote

        def read(response) -> bytes:
            if not response.ok:
                raise OSError(f"{self.label} answered HTTP {response.status_code}")
            return read_limited(response.iter_content(1 << 16))

        return self._call("GET", f"/api/v1/peer/saves?download=1&path={quote(entry.key)}",
                          read=read)

    def put(self, path, data, mtime, current, base_sha):
        from urllib.parse import quote
        expected = current.sha256 if current is not None else ""
        response = self._call(
            "PUT", f"/api/v1/peer/saves?path={quote(path)}&mtime={mtime:.3f}",
            data=data, headers={"Content-Type": "application/octet-stream",
                                "X-Save-Sha256": sha256_bytes(data),
                                "X-Save-Expected": expected})
        if response.status_code == 409:
            raise SaveConflict(f"it changed on {self.label} while syncing")
        if response.status_code != 200:
            raise OSError(f"{self.label} answered HTTP {response.status_code}")
        digest = sha256_bytes(data)
        try:
            confirmed = str((response.json() or {}).get("sha256") or "")
        except (ValueError, AttributeError):
            confirmed = ""
        if confirmed != digest:
            # A proxy's answer, say, rather than the other ROMarr's.
            raise OSError(f"{self.label} did not confirm it stored the save")
        return Entry(path, len(data), mtime, digest, version=digest)

    def local_path_for(self, entry, local):
        return entry.key


def serve_list(folders: SaveFolders) -> list[dict]:
    """What a linked ROMarr sees of this one's saves."""
    found, _ = folders.scan(settle=SETTLE_SECONDS)
    return [{"path": e.key, "size": e.size, "mtime": e.mtime, "sha256": e.sha256}
            for e in found.values()]


def serve_put(folders: SaveFolders, path: str, data: bytes, *, mtime: float,
              claimed_sha: str, expected_sha: str, label: str) -> dict:
    """Store a save a linked ROMarr sent, refusing it if this side moved on.

    ``expected_sha`` is the copy the sender saw here (empty when it saw none).
    If the file here is now something else, the sender's view is stale and
    the upload is refused with a conflict rather than replacing a save the
    sender never saw.
    """
    if len(data) > MAX_SAVE_BYTES:
        raise ValueError("that save is too large")
    if claimed_sha and sha256_bytes(data) != claimed_sha:
        raise ValueError("the save arrived damaged")
    target = folders.path_of(path)
    with folders._lock:
        if target.is_file():
            current = target.read_bytes()
            if sha256_bytes(current) not in (expected_sha, sha256_bytes(data)):
                raise SaveConflict("the save here changed since you last looked")
        elif expected_sha:
            raise SaveConflict("the save here was removed since you last looked")
        # The write checks again as it swaps, so a save the emulator writes
        # after the check above is not replaced either.
        folders.write(path, data, mtime or time.time(), label=label, expect=expected_sha)
    return {"ok": True, "path": path, "sha256": sha256_bytes(data)}


def _server_identity(base_url: str) -> str:
    """A RomM address with the parts that never tell servers apart made alike:
    the scheme and host are case-blind, the path is not."""
    parts = urlsplit(str(base_url or "").strip())
    path = parts.path.rstrip("/")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}"


_romm_salt_lock = threading.Lock()


def romm_ledger_salt(directory: Path) -> bytes:
    """Keep one random salt with this installation's save-sync state.

    Exclusively create the file without replacing other writers' salts.
    Damaged state never silently becomes a new identity.
    """
    path = directory / "romm-ledger-salt-v1"
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with _romm_salt_lock:
        directory.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags, 0o600)
        except FileExistsError:
            if path.is_symlink() or not path.is_file():
                raise ValueError("invalid RomM save-sync ledger salt file")
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(secrets.token_bytes(32))
                stream.flush()
                os.fsync(stream.fileno())
        with os.fdopen(os.open(path, os.O_RDONLY | flags), "rb") as stream:
            salt = stream.read(33)
        if len(salt) != 32:
            raise ValueError("invalid RomM save-sync ledger salt length")
        return salt


@functools.lru_cache(maxsize=16)
def romm_account(username: str = "", api_token: str = "", *, salt: bytes = b"") -> str:
    """Scope the ledger to the token (when configured) or username.

    The scrypt salt is random per installation and persistent. Pre-release
    fixed-salt ledgers are left intact rather than trusted as a new baseline.
    Username-scoped ledger identities do not change.
    """
    if api_token:
        if len(salt) != 32:
            raise ValueError("RomM token ledger requires its installation salt")
        return "token-v1:" + hashlib.scrypt(
            str(api_token).encode(), salt=salt,
            n=2 ** 14, r=8, p=1, dklen=32).hex()
    return "user:" + str(username or "")


class RommRemote:
    """A RomM server's saves and states, for the account ROMarr signs in with.

    RomM keeps saves per user and per game. Argosy and Grout sync with the
    same API, so a save ROMarr puts here reaches a phone running Argosy.

    Files are matched by kind and file name, as RomM files them by game. A
    save that RomM does not have yet is uploaded to the RomM game whose file
    name it was named after; a save with no such game is left alone.
    """

    def __init__(self, base_url: str, token: Callable[[], str | None], *,
                 session=None, timeout: int = 30, account: str = ""):
        import requests
        self.base_url = str(base_url or "").rstrip("/")
        # One ledger per server and account, so switching RomM never reuses
        # hashes remembered for another one. See :func:`romm_account`.
        self.id = "romm:" + hashlib.sha256(
            f"{_server_identity(self.base_url)}\n{account}".encode()).hexdigest()[:16]
        self.label = "RomM"
        self._token = token
        self._session = session or requests.Session()
        self.timeout = timeout
        self._rom_ids: dict[str, int | None] = {}
        #: Keys not synced this pass, and why (see :func:`sync_once`).
        self.held: dict[str, str] = {}

    def _headers(self) -> dict:
        token = self._token()
        if not token:
            raise PermissionError("RomM did not issue a token with the saves "
                                  "(assets) permission for this account")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def _get(self, path: str, **params):
        response = self._session.get(self.base_url + path, headers=self._headers(),
                                     params=params or None, timeout=self.timeout)
        if response.status_code in (401, 403):
            raise PermissionError("RomM refused to show saves: the account needs "
                                  "the assets.read and assets.write permissions")
        response.raise_for_status()
        return response

    @staticmethod
    def _rows(payload) -> list[dict]:
        if isinstance(payload, dict):
            payload = payload.get("items") or payload.get("saves") or payload.get("states") or []
        return [row for row in payload or [] if isinstance(row, dict)]

    def key_for(self, path: str) -> str:
        kind, _, rest = str(path).partition("/")
        name = PurePosixPath(rest).name
        if kind not in KINDS or not is_rommable(kind, name):
            return ""
        return f"{kind}/{name}"

    @staticmethod
    def _version(row: dict) -> str:
        stamp = str(row.get("updated_at") or row.get("created_at") or "")
        return f"{row.get('id')}:{stamp}:{row.get('file_size_bytes')}"

    def list(self) -> dict[str, Entry]:
        out: dict[str, Entry] = {}
        owners: dict[str, set] = {}
        self.held = {}
        for kind in KINDS:
            rows = self._rows(self._get(f"/api/{kind}").json())
            for row in rows:
                name = str(row.get("file_name") or "")
                if not name or row.get("missing_from_fs"):
                    continue
                key = f"{kind}/{name}"
                owners.setdefault(key, set()).add((row.get("rom_id"), row.get("emulator") or ""))
                stamp = str(row.get("updated_at") or row.get("created_at") or "")
                entry = Entry(key, int(row.get("file_size_bytes") or 0), _parse_time(stamp),
                              version=self._version(row), ref=row)
                older = out.get(key)
                if older is None or entry.mtime >= older.mtime:
                    out[key] = entry
        for key, owner in owners.items():
            if len(owner) > 1:
                # One file name filed under two games or emulators on RomM:
                # which one this device's file is cannot be told, so neither
                # is touched.
                out.pop(key, None)
                self.held[key] = "RomM has this file name for more than one game or emulator"
        return out

    def _now(self, kind: str, rom_id, name: str, row_id=None) -> dict | None:
        """RomM's row for this save as it is right now, or None if it has none.

        With ``row_id`` that row; otherwise any row of this game with this
        file name, since RomM would replace it.
        """
        rows = self._rows(self._get(f"/api/{kind}", rom_id=rom_id).json())
        for row in rows:
            if row.get("missing_from_fs"):
                continue
            if row_id is not None:
                if str(row.get("id")) == str(row_id):
                    return row
            elif (str(row.get("file_name") or "") == name
                    and str(row.get("rom_id")) == str(rom_id)):
                return row
        return None

    def fetch(self, entry: Entry) -> bytes:
        row = entry.ref if isinstance(entry.ref, dict) else {}
        kind = entry.key.split("/", 1)[0]
        tries = [f"/api/{kind}/{row.get('id')}/content"]
        if row.get("download_path"):
            path = str(row["download_path"])
            tries.append(path if path.startswith("/") else "/" + path)
        last = ""
        for path in tries:
            response = self._session.get(self.base_url + path, headers=self._headers(),
                                         timeout=self.timeout, stream=True)
            try:
                if response.ok:
                    return read_limited(response.iter_content(1 << 16))
                last = f"HTTP {response.status_code}"
            finally:
                response.close()
        raise OSError(f"RomM did not send the file ({last})")

    def _rom_id(self, name: str) -> int | None:
        stem = game_stem(name)
        if stem in self._rom_ids:
            return self._rom_ids[stem]
        response = self._get("/api/roms", search_term=stem, limit=50, order_by="id",
                             with_char_index="false", with_filter_values="false")
        wanted = stem.casefold()
        ids = set()
        for row in self._rows(response.json()):
            names = {str(row.get("fs_name_no_ext") or ""), game_stem(str(row.get("fs_name") or ""))}
            if wanted in {n.casefold() for n in names if n}:
                ids.add(int(row.get("id")))
        found = ids.pop() if len(ids) == 1 else None
        self._rom_ids[stem] = found
        return found

    def put(self, path, data, mtime, current, base_sha):
        kind, _, rest = path.partition("/")
        name = PurePosixPath(rest).name
        parent = PurePosixPath(rest).parent.name
        row = current.ref if current is not None and isinstance(current.ref, dict) else {}
        rom_id = row.get("rom_id") or self._rom_id(name)
        if not rom_id:
            raise LookupError("RomM has no game with this file name")
        params = {"rom_id": rom_id}
        emulator = row.get("emulator") or parent
        if emulator and emulator != ".":
            params["emulator"] = emulator
        # RomM replaces a save of the same name without asking, so look at
        # it once more: if it is no longer the copy this pass saw (and backed
        # up), another device wrote it meanwhile and it is left alone.
        now = self._now(kind, rom_id, name, row.get("id") if current is not None else None)
        if current is None and now is not None:
            raise SaveConflict("a save with this name appeared on RomM while syncing")
        if current is not None and (now is None or self._version(now) != current.version):
            raise SaveConflict("it changed on RomM while syncing")
        field_name = "saveFile" if kind == "saves" else "stateFile"
        response = self._session.post(self.base_url + f"/api/{kind}", params=params,
                                      headers=self._headers(),
                                      files={field_name: (name, data, "application/octet-stream")},
                                      timeout=self.timeout)
        if response.status_code == 409:
            raise SaveConflict("it changed on RomM while syncing")
        response.raise_for_status()
        try:
            stored = response.json()
        except ValueError:
            stored = {}
        if isinstance(stored, dict) and isinstance(stored.get("saves") or stored.get("states"), list):
            items = stored.get("saves") or stored.get("states")
            stored = next((r for r in items if r.get("file_name") == name), items[-1] if items else {})
        return Entry(f"{kind}/{name}", len(data), mtime, sha256_bytes(data),
                     version=self._version(stored or {}), ref=stored)

    def local_path_for(self, entry: Entry, local: SaveFolders) -> str:
        kind, _, name = entry.key.partition("/")
        row = entry.ref if isinstance(entry.ref, dict) else {}
        emulator = str(row.get("emulator") or "")
        root = local.roots.get(kind)
        if emulator and root is not None and root.is_dir():
            # RetroArch can keep saves in one folder per core. Use the
            # matching folder when this device already has one.
            for child in root.iterdir():
                if child.is_dir() and child.name.casefold() == emulator.casefold():
                    return f"{kind}/{child.name}/{name}"
        return f"{kind}/{name}"


def _parse_time(stamp: str) -> float:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


#: Library servers ROMarr can drive whose save APIs it does not speak yet,
#: and why, so the page can say so instead of offering a switch that does
#: nothing.
UNSUPPORTED_LIBRARIES = {
    "gaseous": "Gaseous keeps the save states of its in-browser player in its own "
               "database. ROMarr does not sync with it yet; sync through a shared "
               "folder or a linked ROMarr instead.",
    "retrom": "Retrom's own client syncs its cloud saves with the Retrom server. "
              "ROMarr does not speak that part of Retrom's API yet; sync through "
              "a shared folder or a linked ROMarr instead.",
}


def retroarch_folders(*, home: Path | None = None, env: dict | None = None,
                      android: bool = False) -> list[dict[str, Path]]:
    """Where a RetroArch installed outside ROMarr keeps saves and states.

    In the order looked at: Android's shared storage, Linux (package,
    Flatpak and Snap), Windows and macOS. Only folders that exist are
    used, so the first one that does is the RetroArch this device plays on.
    """
    env = os.environ if env is None else env
    home = Path(home) if home is not None else Path.home()
    roots: list[Path] = []
    if android:
        roots += [Path("/storage/emulated/0/RetroArch"), Path("/sdcard/RetroArch")]
    xdg = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    roots += [xdg / "retroarch",
              home / ".var" / "app" / "org.libretro.RetroArch" / "config" / "retroarch",
              home / "snap" / "retroarch" / "current" / ".config" / "retroarch"]
    if env.get("APPDATA"):
        roots.append(Path(env["APPDATA"]) / "RetroArch")
    roots.append(home / "Library" / "Application Support" / "RetroArch")
    return [{"saves": root / "saves", "states": root / "states"}
            for root in roots if (root / "saves").is_dir()]


def retroarch_config_folders(config: Path) -> dict[str, Path]:
    """The save and state folders a RetroArch configuration file names.

    Only folders it names as full paths are given; a missing file, or a
    setting left to RetroArch's default, gives nothing for that kind.
    """
    out: dict[str, Path] = {}
    try:
        text = Path(config).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    wanted = {"savefile_directory": "saves", "savestate_directory": "states"}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        kind = wanted.get(key.strip())
        if not sep or not kind:
            continue
        value = value.strip().strip('"').strip()
        if value and value.lower() != "default" and Path(value).is_absolute():
            out[kind] = Path(value)
    return out


def folder_status(roots: dict[str, Path]) -> list[dict]:
    """The save folders as the page shows them."""
    return [{"kind": kind, "path": str(path), "exists": path.is_dir()}
            for kind, path in roots.items()]


def merge_reports(reports: Iterable[Report]) -> dict:
    """One summary of a pass over every remote."""
    rows = [r.as_dict() for r in reports]
    return {"finished": utc_stamp(), "remotes": rows,
            "uploaded": sum(len(r["uploaded"]) for r in rows),
            "downloaded": sum(len(r["downloaded"]) for r in rows),
            "conflicts": sum(len(r["conflicts"]) for r in rows),
            "conflict_list": [dict(c, remote=r["remote"]) for r in rows
                              for c in r["conflicts"]][:100],
            "errors": [f"{r['remote']}: {r['error']}" for r in rows if r["error"]]
                      + [f"{r['remote']}: {item}" for r in rows for item in r["failed"]]}


__all__ = [
    "Action", "Entry", "FolderRemote", "KINDS", "Ledger", "PeerRemote", "Report",
    "RommRemote", "SaveConflict", "SaveFolders", "UNSUPPORTED_LIBRARIES", "game_stem",
    "is_rommable", "merge_reports", "plan", "read_limited", "safe_save_path", "serve_list",
    "serve_put",
    "retroarch_config_folders", "retroarch_folders", "romm_account", "sync_once",
]
