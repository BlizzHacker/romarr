'''Retire the file a verified replacement supersedes.'''

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class Retired:
    '''What happened to the replaced file.'''

    ok: bool
    path: str
    detail: str


def _inside_a_root(path: Path, roots: list[Path]) -> bool:
    '''Whether the path lies strictly inside one of the roots.'''
    return any(path.is_relative_to(root) and path != root for root in roots)


def _same_file(one: Path, other: Path) -> bool:
    '''Whether two paths name the same file, by resolved path or by identity.'''
    try:
        if one.resolve() == other.resolve():
            return True
    except (OSError, RuntimeError):
        pass
    try:
        return os.path.samefile(one, other)
    except OSError:
        return False


def replacement_target(current_file: str, roots: Iterable[Path]) -> Path:
    '''Resolve a library file that may be retired, or raise ValueError.

    The path must be absolute, name a regular file (never a symlink) inside a
    library root, and never be a root itself.
    '''
    text = str(current_file)
    if not text or not os.path.isabs(text):
        raise ValueError('the file must be given by an absolute path')
    raw = Path(text)
    if raw.name in ('', '.', '..'):
        raise ValueError('not a file')
    try:
        target = raw.parent.resolve(strict=True) / raw.name
        mode = os.lstat(target).st_mode
    except OSError as exc:
        raise ValueError('the file does not exist') from exc
    resolved_roots = [Path(root).resolve() for root in roots]
    if not _inside_a_root(target, resolved_roots):
        raise ValueError('the file is not inside a library root')
    if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
        raise ValueError('only a regular file can be replaced')
    return target


def retire(old: Path, imported: Iterable[Path], roots: Iterable[Path]) -> Retired:
    '''Delete the superseded file, never a file just imported. Never raises.'''
    shown = str(old)
    roots = list(roots)
    try:
        target = replacement_target(shown, roots)
    except ValueError as exc:
        return Retired(False, shown, f'not retired: {exc}')
    for kept in imported:
        if _same_file(target, Path(kept)):
            return Retired(False, shown, 'not retired: it is the file that was just imported')
    try:
        mode = os.lstat(target).st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISREG(mode):
            return Retired(False, shown, 'not retired: it is no longer a regular file')
        os.unlink(target)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return Retired(False, shown, f'could not delete it: {reason}')
    return Retired(True, shown, 'replaced file deleted')
