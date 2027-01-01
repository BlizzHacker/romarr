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
    imported = [Path(kept) for kept in imported]
    for kept in imported:
        if _same_file(target, kept):
            return Retired(False, shown, 'not retired: it is the file that was just imported')
    try:
        containing = [r for r in (Path(r).resolve() for r in roots) if target.is_relative_to(r)]
        if not containing:
            return Retired(False, shown, 'not retired: its library root changed')
        root = max(containing, key=lambda r: len(r.parts))
        kept_stats = []
        for kept in imported:
            try:
                kept_stats.append(os.stat(kept))
            except OSError:
                pass
        if not _unlink_beneath(root, target, kept_stats):
            return Retired(False, shown, 'not retired: it is no longer a regular file, '
                                         'or it is the file that was just imported')
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return Retired(False, shown, f'could not delete it: {reason}')
    return Retired(True, shown, 'replaced file deleted')


def _unlink_beneath(root: Path, target: Path, keep: Sequence[os.stat_result] = ()) -> bool:
    '''Delete a regular file under the root without following a symlink on the way.

    False, deleting nothing, when it is not a regular file, or when it is one
    of the `keep` files (checked again right before the delete).

    Where the OS allows, each directory below the root is opened relative to
    the one above it, refusing symlinks, and the file is checked and deleted
    through that last directory. A directory swapped for a symlink after the
    target was validated then fails the walk instead of leading outside the root.
    '''
    parts = target.relative_to(root).parts
    def deletable(found: os.stat_result) -> bool:
        return (stat.S_ISREG(found.st_mode) and not stat.S_ISLNK(found.st_mode)
                and not any(os.path.samestat(found, kept) for kept in keep))

    if not ({os.open, os.stat, os.unlink} <= os.supports_dir_fd):
        if not deletable(os.lstat(target)):
            return False
        os.unlink(target)
        return True
    # O_PATH (Linux) needs only search permission, as walking a path does;
    # elsewhere a directory must also be readable to be opened.
    flags = getattr(os, 'O_PATH', os.O_RDONLY) | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(root, flags)
    try:
        for part in parts[:-1]:
            below = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = below
        if not deletable(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)):
            return False
        os.unlink(parts[-1], dir_fd=fd)
        return True
    finally:
        os.close(fd)


#: Suffixes a release or file name may end in, dropped before names are compared.
_NAME_SUFFIXES = frozenset((
    '7z', 'rar', 'zip', 'sfc', 'smc', 'swc', 'fig', 'bs', 'st', 'nes', 'fds', 'gb', 'gbc', 'gba',
    'md', 'gen', 'smd', 'bin', 'sms', 'gg', 'n64', 'z64', 'v64', 'nds', 'pce', 'a26', 'a78', 'lnx',
    'ws', 'wsc', 'ngp', 'ngc', 'iso', 'cue', 'chd', 'rvz',
))


#: Bracketed tags that only say which platform a release is for, as some
#: archives name them: `Banjo Kazooie - Grunty's Revenge (USA, Europe) (GBA)`.
_PLATFORM_TAGS = _NAME_SUFFIXES | frozenset((
    'snes', 'super nintendo', 'super famicom', 'sfam', 'famicom', 'genesis', 'mega drive', 'megadrive',
    'game boy', 'game boy color', 'game boy advance', 'master system', 'game gear', 'pc engine',
    'turbografx 16', 'turbografx-16', 'tg16', 'atari 2600', '2600',
))
_TAG = re.compile(r'[(\[]([^()\[\]]*)[)\]]')


def _without_platform_tags(text: str) -> str:
    return _TAG.sub(lambda m: '' if m.group(1).strip().casefold() in _PLATFORM_TAGS else m.group(0), text)


def without_suffix(name: str) -> str:
    '''The name without a ROM or archive suffix (two, as in `Game.sfc.zip`); `v1.0` keeps its `.0`.'''
    text = str(name or '').strip()
    for _ in range(2):  # `Game.sfc.zip`
        stem, dot, suffix = text.rpartition('.')
        if not (dot and stem and suffix.casefold() in _NAME_SUFFIXES):
            break
        text = stem
    return text


_without_suffix = without_suffix


def release_titles(names: Iterable[str]) -> list[str]:
    '''The game titles of the releases a replacement names, without tags or suffix.

    `Dragon Quest VI - Maboroshi no Daichi (Japan) (En) (NoPrgress) (0.90.2).sfc`
    reads `Dragon Quest VI - Maboroshi no Daichi`. A release's own title can
    differ from the title the game is wanted under, so a search accepts these
    too. Distinct titles, in order.
    '''
    titles = []
    for name in names:
        title = re.split(r'[(\[]', _without_suffix(name), maxsplit=1)[0].strip()
        if title and title not in titles:
            titles.append(title)
    return titles


def release_key(name: str) -> str:
    '''A release or file name reduced for comparison: no suffix, case or punctuation.

    `Alien 3 (USA) (Rev 1).zip`, `Alien 3 (USA) (Rev 1).sfc` and
    `Alien.3.USA.Rev.1` all read `alien 3 usa rev 1`. A bracketed platform tag,
    such as `(GBA)`, is left out.
    '''
    return ' '.join(re.findall(r'[0-9a-z]+', _without_platform_tags(_without_suffix(name)).casefold()))


#: No-Intro region words, as they appear in its tags.
_REGIONS = frozenset((
    'usa', 'europe', 'japan', 'world', 'australia', 'korea', 'china', 'brazil', 'france', 'germany',
    'spain', 'italy', 'netherlands', 'sweden', 'united kingdom', 'canada', 'asia', 'taiwan',
    'hong kong', 'russia', 'scandinavia', 'denmark', 'finland', 'norway', 'portugal', 'greece',
    'mexico', 'latin america', 'india', 'poland', 'belgium', 'austria', 'switzerland', 'unknown',
))
#: GoodTools region codes, which older archives still use: `(U)`, `(E)`, `(JUE)`.
_GOODTOOLS_REGIONS = {
    'u': 'usa', 'e': 'europe', 'j': 'japan', 'w': 'world', 'a': 'australia', 'k': 'korea',
    'c': 'china', 'ch': 'china', 'b': 'brazil', 'f': 'france', 'g': 'germany', 's': 'spain',
    'i': 'italy', 'nl': 'netherlands', 'sw': 'sweden', 'uk': 'united kingdom', 'hk': 'hong kong',
    'as': 'asia', 'r': 'russia', 'fn': 'finland', 'no': 'norway', 'gr': 'greece',
}
_ALL_TAGS = re.compile(r'([(\[])([^()\[\]]*)[)\]]')


def _identity(name: str):
    '''What a release name identifies: (title, regions, languages, other tags).

    Reads No-Intro names and the older GoodTools ones alike, so
    `Final Fantasy Tactics Advance (E) (M5)` and `Final Fantasy Tactics
    Advance (Europe) (En,Fr,De,Es,It)` identify the same release. Languages
    are a set, a count (`M5`), or None when the name gives none. `[!]`, a
    verified dump, says nothing about which release it is.
    '''
    text = _without_platform_tags(_without_suffix(name))
    title = ' '.join(re.findall(r'[0-9a-z]+', re.split(r'[(\[]', text, maxsplit=1)[0].casefold()))
    regions, languages, other = set(), None, []
    for bracket, content in _ALL_TAGS.findall(text):
        parts = [part.strip() for part in content.split(',') if part.strip()]
        low = [part.casefold() for part in parts]
        if bracket == '[':
            if content.strip() != '!':
                other.append('[' + ' '.join(re.findall(r'[0-9a-z+]+', content.casefold())) + ']')
            continue
        if low and all(part in _REGIONS for part in low):
            regions.update(low)
        elif not regions and len(low) == 1 and low[0] in _GOODTOOLS_REGIONS:
            regions.add(_GOODTOOLS_REGIONS[low[0]])
        elif not regions and len(low) == 1 and 1 < len(low[0]) <= 3 and set(low[0]) <= set('uej'):
            regions.update(_GOODTOOLS_REGIONS[c] for c in low[0])
        elif len(low) == 1 and re.fullmatch(r'm([1-9][0-9]?)', low[0]):
            languages = int(low[0][1:])
        elif parts and all(re.fullmatch(r'[A-Z][a-z](?:-[A-Za-z]+)?', part) for part in parts):
            languages = frozenset(low)
        else:
            other.append(' '.join(re.findall(r'[0-9a-z]+', content.casefold())))
    # Words outside the tags after the title, as in `Alien 3 (USA) + Predator
    # (USA)`, name something more than the release: they count as a tag.
    rest = _ALL_TAGS.sub(' ', text[len(re.split(r'[(\[]', text, maxsplit=1)[0]):])
    words = re.findall(r'[0-9a-z]+', rest.casefold())
    if words:
        other.append('+ ' + ' '.join(words))
    return title, frozenset(regions), languages, tuple(sorted(other))


def _languages_agree(a, b) -> bool:
    """Explicit language lists must agree; a GoodTools count (`M6`) decides nothing.

    GoodTools counted languages its own way: Final Fantasy VI Advance's
    European release is `(E) (M6)` there and `(En,Fr,De,Es,It)` in No-Intro.
    The hash check settles which dump it is.
    """
    if a is None or b is None or isinstance(a, int) or isinstance(b, int):
        return True
    return a == b


def has_extra_tags(name: str) -> bool:
    """Whether a release name carries a bracketed tag other than `[!]`: a hack, fix or trainer, often."""
    return bool(_identity(name)[3] and any(tag.startswith('[') for tag in _identity(name)[3]))


def same_release(a: str, b: str) -> bool:
    '''Whether two release names, No-Intro or GoodTools, identify the same release.'''
    one, two = _identity(a), _identity(b)
    return (bool(one[0]) and one[0] == two[0] and one[1] == two[1] and one[3] == two[3]
            and _languages_agree(one[2], two[2]))


def prefer_releases(releases: Sequence[T], *, replaced: str, names: Iterable[str],
                    title: Callable[[T], str] = lambda r: getattr(r, 'title', '')) -> tuple[list[T], list[T]]:
    '''Split a replacement's search results into (named, kept).

    `kept` is every release except those named like the file being replaced:
    a download of that same file can never be its replacement. `named` is the
    part of `kept` that names one of the releases the request wants, in
    No-Intro's or GoodTools' convention (`same_release`), to be tried first.
    The same-file rule stays exact: two dumps can differ only in their
    languages. Order is preserved.
    '''
    old = release_key(Path(str(replaced or '')).name)
    names = [n for n in names if release_key(n)]
    wanted = {release_key(n) for n in names}
    kept = [r for r in releases if not old or release_key(title(r)) != old]
    named = [r for r in kept if release_key(title(r)) in wanted
             or any(same_release(title(r), n) for n in names)]
    return named, kept


_WORDS = re.compile(r"[a-z0-9]+")


def is_format_release(word: str, title: str, path: str = "") -> bool:
    '''Whether a release's name, or the file it names inside a torrent, says it is in format `word`.

    For "chd", "Game (USA) [CHD]", "Game (USA) CHD" and "Game (USA).chd" do;
    a release that says nothing about its format does not, and is simply
    tried later.
    '''
    return word in _WORDS.findall(f"{title} {path}".lower())


def is_chd_release(title: str, path: str = "") -> bool:
    """Whether a release's name, or the file it names inside a torrent, says it is a CHD."""
    return is_format_release("chd", title, path)
