"""Which folder a finished Usenet job may take with it when it is removed.

SABnzbd keeps a completed job's files whatever its API is asked, so a client
with **Remove Completed** on has them deleted here. The path comes from another
program, and a category can be set to share one folder between jobs, so a folder
is only ever deleted when it is recognisably that one job's.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path

_MOUNTINFO_PATH = Path("/proc/self/mountinfo")
_OCTAL_ESCAPE_BYTES_RE = re.compile(rb"\\([0-7]{3})")


def _unescape_mount_path(raw: bytes) -> str:
    unescaped = _OCTAL_ESCAPE_BYTES_RE.sub(lambda m: bytes([int(m.group(1), 8)]), raw)
    return os.fsdecode(unescaped)


def _linux_mount_points() -> list[Path] | None:
    """Return all active mount targets from /proc/self/mountinfo, or None if unreadable."""
    try:
        raw = _MOUNTINFO_PATH.read_bytes()
    except OSError:
        return None
    mounts: list[Path] = []
    for line in raw.split(b"\n"):
        if not line:
            continue
        fields = line.split(b" ")
        if len(fields) >= 5:
            mounts.append(Path(_unescape_mount_path(fields[4])).resolve())
    return mounts


def _parts(path: str) -> list[str]:
    """The components of a path written by either OS."""
    return [part for part in re.split(r"[\\/]+", str(path or "")) if part]


def _named_after(folder: str, job: str) -> bool:
    """Whether SABnzbd made `folder` for `job`.

    It replaces characters a file system refuses, and adds ".1" and so on when
    the name is taken.
    """
    def plain(text: str) -> str:
        return re.sub(r"[\W_]+", "", text).casefold()

    wanted = plain(job)
    return bool(wanted) and wanted in (plain(folder), plain(re.sub(r"\.\d+$", "", folder)))


def _inside(path: Path, folder: Path) -> bool:
    """Whether `path` is `folder` or lies under it."""
    return path == folder or folder in path.parents


def job_folder(reported: str, local: Path, job: str, *, keep: Iterable = (),
               others: Iterable[str] = ()) -> tuple[Path | None, str]:
    """The folder that holds only this job, or None and why there is none.

    `reported` is the path as the client wrote it and `local` the same place as
    ROMarr sees it. `keep` are places that must survive, `others` the reported
    paths of the client's other jobs.
    """
    parts = _parts(reported)
    if ".." in parts:
        return None, "its path is not absolute"
    # A job with a single file is reported as that file, not as its folder.
    if parts and _named_after(parts[-1], job) and local.is_dir():
        folder, own = local, parts
    elif len(parts) > 1 and _named_after(parts[-2], job) and local.is_file():
        folder, own = local.parent, parts[:-1]
    else:
        return None, "it is not in a folder of its own"
    if folder.is_symlink() or os.path.ismount(folder):
        return None, "its folder is a link or a mount"
    for dirpath, dirnames, _ in os.walk(folder, followlinks=False):
        for dname in dirnames:
            sub = Path(dirpath) / dname
            if not sub.is_symlink() and os.path.ismount(sub):
                return None, "its folder contains a mounted directory"
    if any(_parts(other)[:len(own)] == own for other in others):
        return None, "another job uses the same folder"
    real = folder.resolve()
    if sys.platform.startswith("linux"):
        mounts = _linux_mount_points()
        if mounts is None:
            return None, "cannot verify active mount points before deletion"
        if any(_inside(mp, real) for mp in mounts):
            return None, "its folder is or contains a mount point"
    for place in keep:
        place = Path(place).resolve()
        if _inside(place, real) or _inside(real, place):
            return None, "its folder overlaps the library"
    return folder, ""


def delete_folder(folder: Path) -> None:
    """Delete a folder `job_folder` returned. Links inside it are not followed."""
    shutil.rmtree(folder)
