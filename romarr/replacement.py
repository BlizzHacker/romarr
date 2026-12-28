'''Retire the file a verified replacement supersedes.'''

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence, TypeVar

T = TypeVar('T')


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


#: Suffixes a release or file name may end in, dropped before names are compared.
_NAME_SUFFIXES = frozenset((
    '7z', 'rar', 'zip', 'sfc', 'smc', 'swc', 'fig', 'bs', 'st', 'nes', 'fds', 'gb', 'gbc', 'gba',
    'md', 'gen', 'smd', 'bin', 'sms', 'gg', 'n64', 'z64', 'v64', 'nds', 'pce', 'a26', 'a78', 'lnx',
    'ws', 'wsc', 'ngp', 'ngc', 'iso', 'cue', 'chd', 'rvz',
))


def release_key(name: str) -> str:
    '''A release or file name reduced for comparison: no suffix, case or punctuation.

    `Alien 3 (USA) (Rev 1).zip`, `Alien 3 (USA) (Rev 1).sfc` and
    `Alien.3.USA.Rev.1` all read `alien 3 usa rev 1`.
    '''
    text = str(name or '').strip()
    for _ in range(2):  # `Game.sfc.zip`
        stem, dot, suffix = text.rpartition('.')
        if not (dot and stem and suffix.casefold() in _NAME_SUFFIXES):
            break
        text = stem
    return ' '.join(re.findall(r'[0-9a-z]+', text.casefold()))


def prefer_releases(releases: Sequence[T], *, replaced: str, names: Iterable[str],
                    title: Callable[[T], str] = lambda r: getattr(r, 'title', '')) -> tuple[list[T], list[T]]:
    '''Split a replacement's search results into (named, kept).

    `kept` is every release except those named like the file being replaced:
    a download of that same file can never be its replacement. `named` is the
    part of `kept` named like one of the releases the request wants, to be
    tried first. Order is preserved.
    '''
    old = release_key(Path(str(replaced or '')).name)
    wanted = {release_key(n) for n in names} - {''}
    kept = [r for r in releases if not old or release_key(title(r)) != old]
    named = [r for r in kept if release_key(title(r)) in wanted]
    return named, kept
