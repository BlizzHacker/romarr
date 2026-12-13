"""Bounded, resumable staging for browser Manual Import.

A transfer only creates private staging files in ROMarr's data directory.
Finishing publishes a staging directory for the ordinary preview and adopt
workflow. It neither imports files nor interprets their contents.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
import logging
import os
from pathlib import Path
import re
import shutil
import stat
from threading import Lock
import time
from unicodedata import category, normalize
import uuid

CHUNK_BYTES = 8 * 1024 * 1024
LIMIT_BYTES = 8 * 1024 * 1024 * 1024
RESERVE_BYTES = 64 * 1024 * 1024
MAX_FILES = 32
MAX_BATCHES = 8
TTL_SECONDS = 24 * 60 * 60
MAX_CONTROL_BYTES = 32768
READ_TIMEOUT = 15
DEADLINE_SECONDS = 90
LOG = logging.getLogger(__name__)
METHODS = {"start": "POST", "status": "GET", "chunk": "PUT",
           "finish": "POST", "discard": "POST"}
BATCH_ID = re.compile(r"[0-9a-f]{32}")
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|CLOCK\$|COM[0-9¹²³]|LPT[0-9¹²³])(?:\.|$)", re.I)


class UploadError(Exception):
    """An expected upload refusal with a user-facing HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass
class UploadFile:
    name: str
    size: int
    offset: int = 0


@dataclass
class Batch:
    identifier: str
    folder: Path
    files: list[UploadFile]
    touched: float
    ready: bool = False
    broken: bool = False
    lock: Lock = field(default_factory=Lock)


def upload_basename(name: object) -> str:
    """Accept a single portable basename, not a path or Windows device alias."""
    if (not isinstance(name, str) or not name or name.startswith((".", " "))
            or name.endswith((".", " ")) or len(name) > 200
            or any(category(c).startswith("C") or c in '/\\:*?"<>|' for c in name)
            or RESERVED.match(name)):
        raise UploadError(400, "Use ordinary filenames without folders or reserved names.")
    if len(name.encode("utf-8")) > 200:
        raise UploadError(400, "An upload filename is too long.")
    return name


def _regular(info: os.stat_result) -> bool:
    """Reject special files, links, and Windows reparse points."""
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not (getattr(info, "st_file_attributes", 0)
                     & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))


class ManualUploads:
    """Own sessions for one HTTP server; no client chooses a staging path."""

    def __init__(self, data_directory: Path):
        self.data_directory = Path(data_directory)
        self.batches: dict[str, Batch] = {}
        self.lock = Lock()

    def _root(self) -> Path:
        """Resolve ROMarr's configured data directory before creating a child."""
        parent = self.data_directory.resolve(strict=True)
        root = parent / ".manual-uploads"
        root.mkdir(mode=0o700, exist_ok=True)
        self._check_directory(root)
        return root

    @staticmethod
    def _check_directory(path: Path) -> None:
        """Fail closed if a staging directory becomes redirected."""
        if not path.is_dir() or path.is_symlink() or path.resolve(strict=True) != path:
            raise UploadError(409, "The upload staging directory is no longer safe to use.")

    def prune(self) -> str:
        """Remove expired batches, including leftovers from a previous process."""
        if (self.data_directory / ".manual-uploads").exists():
            with self.lock:
                self._prune_locked(self._root(), time.time())
        return "Expired browser upload staging checked."

    @contextmanager
    def review_scope(self, value: str):
        """Keep ordinary scans outside staging unchanged; lock ready uploads."""
        root = self.data_directory.resolve() / ".manual-uploads"
        candidate = Path(os.path.abspath(value))
        resolved = candidate.resolve()
        if not candidate.is_relative_to(root) and not resolved.is_relative_to(root):
            yield
            return
        parts = candidate.relative_to(root).parts if candidate.is_relative_to(root) else ()
        if not 2 <= len(parts) <= 3 or parts[1] != "ready" or resolved != candidate:
            raise UploadError(409, "Finish the browser upload before previewing or importing it.")
        with self._batch(parts[0]) as batch:
            ready = batch.folder / "ready"
            if not batch.ready or batch.broken:
                raise UploadError(409, "Finish the browser upload before previewing or importing it.")
            self._check_directory(ready)
            if len(parts) == 3:
                try:
                    safe = _regular(candidate.stat(follow_symlinks=False))
                except OSError:
                    safe = False
                if not safe:
                    raise UploadError(409, "The staged source is no longer safe to import.")
            self._touch(batch)
            yield

    def _prune_locked(self, root: Path, now: float) -> None:
        """Only remove owned batch directories when no operation uses them."""
        for path in root.iterdir():
            if not BATCH_ID.fullmatch(path.name):
                continue
            batch = self.batches.get(path.name)
            if batch and not batch.lock.acquire(blocking=False):
                continue
            try:
                if path.is_symlink() or not path.is_dir() or path.resolve() != path:
                    continue
                touched = batch.touched if batch else path.stat().st_mtime
                if now - touched >= TTL_SECONDS:
                    shutil.rmtree(path)
                    self.batches.pop(path.name, None)
            except OSError:
                LOG.warning("Could not clean an expired browser upload")
            finally:
                if batch:
                    batch.lock.release()

    def start(self, body: object) -> dict:
        """Reserve a bounded batch and make empty exclusive staging files."""
        specs = body.get("files") if isinstance(body, dict) else None
        if not isinstance(specs, list) or not 1 <= len(specs) <= MAX_FILES:
            raise UploadError(400, f"Choose from 1 to {MAX_FILES} files.")
        files: list[UploadFile] = []
        names: set[str] = set()
        for spec in specs:
            if not isinstance(spec, dict):
                raise UploadError(400, "Each upload needs a filename and size.")
            name = upload_basename(spec.get("name"))
            size = spec.get("size")
            if type(size) is not int or size <= 0:
                raise UploadError(400, "Upload sizes must be positive byte counts.")
            key = normalize("NFC", name).casefold()
            if key in names:
                raise UploadError(400, "Filenames must be unique, including letter case.")
            names.add(key)
            files.append(UploadFile(name, size))
        total = sum(f.size for f in files)
        if total > LIMIT_BYTES:
            raise UploadError(413, f"One upload batch can contain at most {LIMIT_BYTES} bytes.")
        root = self._root()
        now = time.time()
        with self.lock:
            self._prune_locked(root, now)
            if len(self.batches) >= MAX_BATCHES:
                raise UploadError(429, "Too many upload batches. Discard an old staged batch first.")
            reserved = sum(f.size - f.offset for b in self.batches.values() for f in b.files)
            if shutil.disk_usage(root).free < total + reserved + RESERVE_BYTES:
                raise UploadError(507, "There is not enough free space for this upload.")
            identifier = uuid.uuid4().hex
            folder = root / identifier
            folder.mkdir(mode=0o700)
            try:
                incoming = folder / "incoming"
                incoming.mkdir(mode=0o700)
                for f in files:
                    # Never open an existing name for writing.
                    with (incoming / f.name).open("xb"):
                        pass
            except OSError:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            batch = Batch(identifier, folder, files, now)
            self.batches[identifier] = batch
        return self._receipt(batch)

    @contextmanager
    def _batch(self, identifier: str):
        """Take a short exclusive lease without waiting on another HTTP upload."""
        if not BATCH_ID.fullmatch(identifier):
            raise UploadError(404, "Upload not found.")
        with self.lock:
            batch = self.batches.get(identifier)
            if batch is None:
                raise UploadError(404, "Upload not found. Select the files again to start a new batch.")
            if not batch.lock.acquire(blocking=False):
                raise UploadError(409, "An upload request is already in progress for this batch.")
        try:
            self._check_directory(batch.folder)
            if time.time() - batch.touched >= TTL_SECONDS:
                raise UploadError(410, "This upload expired. Select the files again to start a new batch.")
            yield batch
        finally:
            batch.lock.release()

    @staticmethod
    def _touch(batch: Batch) -> None:
        """Keep recently used staging alive, including across a clean restart."""
        batch.touched = time.time()
        os.utime(batch.folder, None)

    @staticmethod
    def _receipt(batch: Batch) -> dict:
        """Report committed byte offsets, and a scan folder only after finish."""
        return {"id": batch.identifier, "chunk_bytes": CHUNK_BYTES, "done": batch.ready,
                "files": [{"name": f.name, "size": f.size, "offset": f.offset} for f in batch.files],
                **({"directory": str(batch.folder / "ready")} if batch.ready else {})}

    def status(self, identifier: str) -> dict:
        """Read acknowledged offsets so a lost chunk response is recoverable."""
        with self._batch(identifier) as batch:
            if batch.broken:
                raise UploadError(409, "This upload cannot resume. Discard it and start again.")
            self._touch(batch)
            return self._receipt(batch)

    def chunk(self, identifier: str, index: int, offset: int, length: int, stream) -> dict:
        """Stream one bounded chunk; roll back partial or disconnected writes."""
        if not 0 < length <= CHUNK_BYTES:
            raise UploadError(413, "The upload chunk exceeds its allowed size.")
        with self._batch(identifier) as batch:
            if batch.ready or batch.broken:
                raise UploadError(409, "This batch does not accept additional bytes.")
            if not 0 <= index < len(batch.files):
                raise UploadError(400, "Invalid file index.")
            item = batch.files[index]
            if offset != item.offset or offset + length > item.size:
                raise UploadError(409, "The chunk does not match the saved offset or declared file size.")
            folder = batch.folder / "incoming"
            self._check_directory(folder)
            if shutil.disk_usage(folder).free < length + RESERVE_BYTES:
                raise UploadError(507, "Free up staging disk space before resuming this upload.")
            path = folder / item.name
            info = path.stat(follow_symlinks=False)
            if not _regular(info) or info.st_size != offset:
                raise UploadError(409, "The staging file changed outside this upload.")
            fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "r+b", buffering=0) as target:
                opened = os.fstat(target.fileno())
                if not _regular(opened) or not os.path.samestat(info, opened) or opened.st_size != offset:
                    raise UploadError(409, "The staging file changed outside this upload.")
                target.seek(offset)
                remaining = length
                deadline = time.monotonic() + DEADLINE_SECONDS
                try:
                    while remaining:
                        if time.monotonic() >= deadline:
                            raise TimeoutError
                        data = stream.read1(min(64 * 1024, remaining))
                        if not data:
                            raise EOFError
                        if target.write(data) != len(data):
                            raise OSError("short staging write")
                        remaining -= len(data)
                except (EOFError, OSError) as exc:
                    try:
                        target.truncate(offset)
                    except OSError:
                        batch.broken = True
                    if batch.broken:
                        raise UploadError(507, "Staging is unavailable. Discard this batch.") from None
                    if getattr(exc, "errno", None) in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                        raise UploadError(507, "Free up staging disk space before resuming this upload.") from None
                    raise UploadError(408, "The chunk did not complete. Resume from the last saved offset.") from None
                item.offset += length
            self._touch(batch)
            return {"offset": item.offset}

    def finish(self, identifier: str) -> dict:
        """Publish completed staging once; clients can retry a lost response."""
        with self._batch(identifier) as batch:
            if batch.ready:
                return self._receipt(batch)
            if batch.broken or any(f.offset != f.size for f in batch.files):
                raise UploadError(409, "Upload every file before previewing the batch.")
            folder = batch.folder / "incoming"
            self._check_directory(folder)
            for item in batch.files:
                info = (folder / item.name).stat(follow_symlinks=False)
                if not _regular(info) or info.st_size != item.size:
                    raise UploadError(409, "A staging file changed outside this upload.")
            ready = batch.folder / "ready"
            if ready.exists() or ready.is_symlink():
                raise UploadError(409, "A staging destination already exists.")
            folder.rename(ready)
            batch.ready = True
            self._touch(batch)
            return self._receipt(batch)

    def discard(self, identifier: str) -> dict:
        """Remove only the staging folder made for this known upload."""
        with self._batch(identifier) as batch:
            shutil.rmtree(batch.folder)
            with self.lock:
                self.batches.pop(identifier, None)
            return {"discarded": True}
