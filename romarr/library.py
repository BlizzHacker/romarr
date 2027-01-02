"""Getting a finished download into RomM's library.

RomM reads a directory tree: `<library>/<platform-slug>/<rom file>`. Nothing
more clever than that is required, which is why this module is small — but the
details it does handle are the ones that silently corrupt a library:

  * archives (game releases are usually zipped or 7z'd, not bare ROMs)
  * choosing the ROM among the readmes and box art
  * never overwriting an existing ROM without being told to
  * never writing outside the library root, even if an archive contains
    `../../etc/passwd` — a real and old attack against every extractor
"""

from __future__ import annotations

from .import_duplicates import duplicate_reason, stream_sha1
from .tar_archive import TAR_SUFFIXES, TarSource, is_tar_name
from .switch_attach import ATTACH_PLATFORMS, attach_dir as switch_attach_dir, is_real_directory_chain
from . import game_packages, package_facts

import contextlib
import json
import logging
import errno
import stat
import os
import re
import shutil
import subprocess
import threading
import tempfile
import time
import zipfile
import zlib
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath

from .dat import BAD_DUMP, UNKNOWN, VERIFIED, Match, cartridge_hashes, hash_bytes, hash_stream, lookup_hash_variants
from .platforms import Platform, resolve, romm_fs_slug
from .nested_zip import (MAX_OUTER_ZIP_MEMBERS, NestedZipIndex, StagingBudget,
                         check_zip_central_directory)
from .selection import (_XBOX360_CONTENT_ID, _basename, _cue_and_gdi_names, _layout_member_name, _names_in_sheet,
                        _parent, pick_all_rom_sets, pick_rom_set)

log = logging.getLogger(__name__)

#: Formats a finished download arrives in.
#:
#: `.zip` was the whole list, which was survivable while only cartridges were
#: supported. It is not survivable now: the live library's disc platforms are
#: overwhelmingly `.7z` -- 2,621 PlayStation entries, 2,409 PS2, 1,470 Wii --
#: and an importer that cannot open the format the content ships in supports
#: the platform on paper only.
ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar") + TAR_SUFFIXES


def is_archive_name(name):
    """Recognize complete archive extensions, including compressed TAR names."""
    return str(name).lower().endswith(ARCHIVE_SUFFIXES)


#: A volume of a split archive: `.001`, `.r00` or `.z01`.
_SPLIT_VOLUME = re.compile(r"\.(?:\d{3}|[r-z]\d{2})$", re.IGNORECASE)


def _unread_name(name: str, *, unpacked: bool = False) -> bool:
    """Whether a file's name says its contents are not known yet.

    An archive nobody opened, one volume of an incomplete set, or a file its
    client is still writing may each hold the ROM. A member `unpacked` from an
    archive is complete whatever it is called, but `game.zip.partial` is still
    an archive nobody opened.
    """
    from .downloaders import IN_PROGRESS_SUFFIXES

    path = PurePosixPath(name)
    if path.suffix.lower() in IN_PROGRESS_SUFFIXES:
        if not unpacked:
            return True
        name = path.stem
    return is_archive_name(name) or _SPLIT_VOLUME.search(name) is not None


#: Handled by the standard library, with no tool to install.
_STDLIB_ARCHIVES = (".zip",)


def _bsdtar() -> str | None:
    """A libarchive `bsdtar`, which reads 7z, rar and zip uniformly.

    `RommStreamServer` already reaches for exactly this and for the same
    reason, so this is a second user of a proven choice rather than a new
    dependency. Windows ships it as `tar.exe`; Alpine needs
    `libarchive-tools`, which the Dockerfile installs.

    GNU tar is explicitly rejected. It answers to the same name on most Linux
    systems and cannot read a 7z, so accepting it on name alone would turn a
    missing dependency into a corrupt-archive error pointing at the download.

    Every `PATH` entry is searched rather than the first hit per name, because
    a machine with both is the normal case, not a corner: Windows ships
    libarchive as `System32\\tar.exe` while Git for Windows puts GNU tar
    earlier on the same `PATH`, and a Linux box with `libarchive-tools`
    installed alongside GNU tar looks identical. Stopping at the first binary
    called `tar` finds the one that cannot do the job and concludes the job
    cannot be done.
    """
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        for name in ("bsdtar", "tar"):
            path = shutil.which(name, path=directory)
            if path and _is_libarchive(path):
                return path
    return None


def _is_libarchive(path: str) -> bool:
    try:
        out = subprocess.run([path, "--version"], capture_output=True,
                             text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return "libarchive" in (out.stdout + out.stderr).lower()


@lru_cache(maxsize=1)
def bsdtar_path() -> str | None:
    """`_bsdtar()`, resolved once. `None` when no usable tool is installed."""
    return _bsdtar()


@dataclass(frozen=True)
class RarTool:
    """An installed program that reads RAR archives, split sets included.

    `kind` is `"7z"` (7-Zip; `path` is the program) or `"unar"` (`path` is
    `unar`, `lister` is its companion `lsar`).
    """

    kind: str
    path: str
    lister: str = ""


def _reads_rar(path: str) -> bool:
    """Whether this 7-Zip build carries the RAR decoders.

    Some distributions build 7-Zip without its RAR code because the RAR
    licence is not free: Alpine's `7zip` is built with `DISABLE_RAR`, and
    Debian's lists the RAR format but ships the decoders separately in
    `7zip-rar` (non-free). Such a build answers to the same name, and the
    format line alone says nothing, so the `Rar2`/`Rar3`/`Rar5` codecs in
    `7z i` are what is checked.
    """
    try:
        out = subprocess.run([path, "i"], capture_output=True, text=True,
                             timeout=10, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    codecs = set(re.findall(r"\bRar\d\b", out.stdout))
    return {"Rar2", "Rar3", "Rar5"} <= codecs


def _seven_zip_candidates() -> list[str | None]:
    """Look on PATH and in the standard Windows 7-Zip installation folders."""
    candidates = [shutil.which(name) for name in ("7zz", "7z")]
    if os.name == "nt":
        for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_var)
            if base:
                candidates.append(os.path.join(base, "7-Zip", "7z.exe"))
    return candidates


def seven_zip_path() -> str | None:
    """Find 7-Zip for ZIP codecs, without requiring the optional RAR module."""
    return next((path for path in _seven_zip_candidates() if path and os.path.isfile(path)), None)


def rar_tools() -> list[RarTool]:
    """Every installed RAR reader, best first: 7-Zip with RAR support, then unar."""
    tools = []
    seen: set[str] = set()
    for path in _seven_zip_candidates():
        if not path or not os.path.isfile(path):
            continue
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        if _reads_rar(path):
            tools.append(RarTool("7z", path))
            break
    unar, lsar = shutil.which("unar"), shutil.which("lsar")
    if unar and lsar:
        tools.append(RarTool("unar", unar, lsar))
    return tools


def _rar_tool() -> RarTool | None:
    """The best installed RAR reader, or None."""
    tools = rar_tools()
    return tools[0] if tools else None


@lru_cache(maxsize=1)
def rar_tool() -> RarTool | None:
    """`_rar_tool()`, resolved once. `None` when only bsdtar (or nothing) can read RAR.

    libarchive reads one RAR volume at a time, so it cannot join a release
    split into `.part1.rar`/`.r00`/`.001` volumes, and it refuses some RAR
    data (some solid archives, filters inside PPMd blocks, some older data).
    7-Zip and unar read split sets, so a `.rar` goes to one of them whenever
    one is installed; 7-Zip is preferred.
    """
    return _rar_tool()


_RAR4_SIGNATURE = b"Rar!\x1a\x07\x00"
_RAR5_SIGNATURE = b"Rar!\x1a\x07\x01\x00"
_7Z_SIGNATURE = b"7z\xbc\xaf\x27\x1c"
_ZIP_SIGNATURE = b"PK\x03\x04"
_ZIP_SPAN_SIGNATURE = b"PK\x07\x08"


def _rar_signature(path: Path) -> bytes:
    """The RAR signature `path` starts with, or `b""` if it is not a RAR."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(8)
    except OSError:
        return b""
    for signature in (_RAR5_SIGNATURE, _RAR4_SIGNATURE):
        if head.startswith(signature):
            return signature
    return b""


def _split_archive_kind(path: Path) -> str:
    """Return `'7z'` or `'zip'` when `path` starts with that archive magic, else `''`."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(6)
    except OSError:
        return ""
    if head.startswith(_7Z_SIGNATURE):
        return "7z"
    if head.startswith(_ZIP_SIGNATURE):
        return "zip"
    return ""


def split_archive_sets(files) -> tuple[dict[Path, list[Path]], set[Path]]:
    """Group non-RAR split archives (`.7z.001`.., `.zip.001`.., `.001`.., `.zip`+`.z01`..).

    Returns `(sets, later)` matching `rar_sets`: `sets` maps the archive entry
    point to all volumes in order, and `later` holds companion volumes that must
    never be inspected on their own.
    """
    numbered: dict[tuple[Path, str], dict[int, Path]] = {}
    zsplit: dict[tuple[Path, str], dict[int, Path]] = {}
    zip_heads: dict[tuple[Path, str], Path] = {}
    for path in files:
        name = path.name.lower()
        match = re.fullmatch(r"(.+)\.(\d{3})", name)
        if match and int(match[2]) > 0:
            numbered.setdefault((path.parent, match[1]), {})[int(match[2])] = path
            continue
        match = re.fullmatch(r"(.+)\.z(\d{2})", name)
        if match and int(match[2]) > 0:
            zsplit.setdefault((path.parent, match[1]), {})[int(match[2])] = path
            continue
        if name.endswith(".zip"):
            zip_heads[(path.parent, name[:-4])] = path

    sets: dict[Path, list[Path]] = {}
    later: set[Path] = set()
    for _key, volumes in numbered.items():
        numbers = sorted(volumes)
        if numbers != list(range(1, len(numbers) + 1)):
            continue
        ordered = [volumes[n] for n in numbers]
        if _rar_signature(ordered[0]):
            continue
        if not _split_archive_kind(ordered[0]):
            continue
        sets[ordered[0]] = ordered
        later.update(ordered[1:])
    for key, zvols in zsplit.items():
        head = zip_heads.get(key)
        if head is None:
            continue
        numbers = sorted(zvols)
        if numbers != list(range(1, len(numbers) + 1)):
            continue
        ordered = [head] + [zvols[n] for n in numbers]
        sets[head] = ordered
        later.update(ordered[1:])
    return sets, later


def _rar_volume_key(path: Path) -> tuple[tuple[str, str], int] | None:
    """`((scheme, stem), number)` when `path` is named like a RAR volume.

    Volume numbers count from 1 in archive order. The three schemes scene
    releases use are `name.part01.rar`, the older `name.rar` + `name.r00` ..
    `name.r99` + `name.s00` .., and `name.001` (a RAR renamed to the generic
    split-file naming). A `.001` is only a RAR volume if it starts with a RAR
    signature, which `rar_sets` checks; the name alone says nothing.
    """
    name = path.name.lower()
    match = re.fullmatch(r"(.+)\.part(\d+)\.rar", name)
    if match:
        return ("part", match[1]), int(match[2])
    if name.endswith(".rar"):
        return ("old", name[:-4]), 1
    match = re.fullmatch(r"(.+)\.([r-z])(\d\d)", name)
    if match:
        return ("old", match[1]), 2 + (ord(match[2]) - ord("r")) * 100 + int(match[3])
    match = re.fullmatch(r"(.+)\.(\d{3})", name)
    if match and int(match[2]) > 0:
        return ("num", match[1]), int(match[2])
    return None


def rar_sets(files) -> tuple[dict[Path, list[Path]], set[Path]]:
    """Group RAR volumes among `files` (paths in one directory tree).

    Returns `(sets, later)`: `sets` maps each set's first volume to every
    volume in order (a lone `.rar` maps to itself), and `later` holds the
    volumes after the first, which must be read through the first, never on
    their own: bsdtar lists a later RAR 4 volume as holding the same file
    again, and a later RAR 5 volume as empty. A numbered set counts only when
    its `.001` starts with a RAR signature and its numbers run from 1 without
    a gap; a set with a gap is left alone, so the import fails on the missing
    part as before.
    """
    groups: dict[tuple[Path, tuple[str, str]], dict[int, Path]] = {}
    for path in files:
        key = _rar_volume_key(path)
        if key is None:
            continue
        (scheme, stem), number = key
        groups.setdefault((path.parent, (scheme, stem)), {})[number] = path
    sets: dict[Path, list[Path]] = {}
    later: set[Path] = set()
    for (_folder, (scheme, _stem)), volumes in groups.items():
        numbers = sorted(volumes)
        if numbers != list(range(1, len(numbers) + 1)):
            continue
        ordered = [volumes[n] for n in numbers]
        if scheme == "num" and not _rar_signature(ordered[0]):
            continue
        if scheme == "old" and ordered[0].suffix.lower() != ".rar":
            continue
        sets[ordered[0]] = ordered
        later.update(ordered[1:])
    return sets, later


@dataclass(frozen=True)
class ImportResult:
    ok: bool
    destination: Path | None
    reason: str = ""
    #: What the DAT said about the bytes that actually landed. `unknown` when
    #: no DAT is loaded, which is the default and is not a failure.
    verification: Match = field(default_factory=lambda: Match(UNKNOWN))
    #: What the game is, once a metadata provider has been asked. Empty
    #: when none is configured -- metadata is an enhancement and its
    #: absence must never look like a failed import.
    info: dict = field(default_factory=dict)
    import_method: str = ""
    fallback_reason: str = ""
    sha1: str = ""
    #: The download was read and holds files, none of them for this platform.
    #: That is the release's doing, unlike a missing path or a full disc.
    no_rom: bool = False
    #: The archive itself turned out damaged while a member was copied: cut
    #: off, or failing its checks (see `archive_damaged`). Set from the failure
    #: itself, not from `reason`, which says nothing reliable about it.
    damaged: bool = False


#: What an archive tool says when the archive is cut off or fails its checks.
_DAMAGE_SIGNS = (
    "end-of-central-directory", "end of central directory", "truncated", "unexpected end",
    "unexpected eof", "bad crc", "crc error", "crc failed", "crc mismatch", "data error",
    "damaged archive", "corrupt archive", "corrupted archive", "archive is corrupt",
    "bad magic number", "damaged header")


def archive_damaged(failure) -> bool:
    """Whether an archive failure (an exception, or a failure's text) says the archive is damaged.

    Only a zip, 7z or RAR that is cut off or fails its checks: never an
    archive ROMarr cannot open by design (a missing tool, an unsupported
    format or nesting, a password). A zip error is damage by its type. A
    file name never decides it, so quoted names are dropped before text is
    read, and a tool's own diagnostics are read instead of its command line.
    """
    if isinstance(failure, (MissingArchiveTool, UnsupportedNestedArchive)):
        return False
    if isinstance(failure, (zipfile.BadZipFile, EOFError, zlib.error, ShortMember)):
        return True
    text = str(failure)
    if isinstance(failure, subprocess.CalledProcessError):
        said = failure.stderr or failure.output or ""
        text = said.decode("utf-8", "replace") if isinstance(said, bytes) else str(said)
    text = re.sub(r"'[^']*'|\"[^\"]*\"", " ", text).casefold()
    if "password" in text or "passphrase" in text or "encrypted" in text:
        return False
    return any(sign in text for sign in _DAMAGE_SIGNS)


def is_safe_name(name: str, root: Path | None = None) -> bool:
    """Whether extracting `name` under `root` stays under `root`.

    Applied to every format, not only zip. The check used to live inside the
    zip reader, so adding 7z and rar would have added two formats with no
    zip-slip protection at all -- and the format an attacker chooses is the one
    with the gap.

    Checked lexically without touching the filesystem so listing an archive
    with tens of thousands of entries on a network share or bind mount does not
    stat/resolve every entry on disk (#919).
    """
    if not name or "\x00" in name or name.endswith(("/", "\\")) or name.lstrip().startswith("-"):
        return False
    normalized = name.replace("\\", "/")
    if normalized.startswith("/"):
        return False
    parts = normalized.split("/")
    if parts and len(parts[0]) >= 2 and parts[0][1] == ":":
        return False
    depth = 0
    for part in parts:
        if not part or part == ".":
            continue
        if part == "..":
            depth -= 1
            if depth < 0:
                return False
        else:
            depth += 1
    return depth > 0


#: File and folder names archivers and NAS boxes leave beside the payload.
#: They are not part of a game and do not make an archive multi-file.
_CLUTTER_NAMES = frozenset({
    "__macosx", ".ds_store", "thumbs.db", "desktop.ini", "@eadir",
    ".@__thumb", "#recycle", ".appledouble",
})


def is_clutter(member: str) -> bool:
    """Whether an archive member is OS/NAS clutter rather than game data."""
    for part in PurePosixPath(str(member).replace("\\", "/")).parts:
        lowered = part.lower()
        if lowered in _CLUTTER_NAMES or lowered.startswith("._"):
            return True
    return False


def safe_members(archive: zipfile.ZipFile, root: Path) -> list[str]:
    """Archive entries that stay inside `root` when extracted.

    A zip may contain absolute paths or `../` traversal. Extracting those writes
    outside the library -- the classic zip-slip. Anything that does not resolve
    inside root is dropped rather than sanitised, because a release that needs
    sanitising is not one to trust.
    """
    keep = []
    for name in archive.namelist():
        if name.endswith("/"):
            continue
        if is_safe_name(name, root):
            keep.append(name)
        else:
            log.warning("refusing archive entry outside root: %r", name)
    return keep


class _Source:
    """Where the files of a finished download are, and how to get at them.

    Three shapes exist -- a zip, an archive only `bsdtar` can read, and a plain
    file or directory the client already unpacked -- and each answers the same
    three questions. `pick_rom_set` needs `read` to parse a `.cue`, and only
    something that knows the shape can provide it.
    """

    def close(self) -> None:
        """Release temporary archive state when this source owns any."""
        return None

    @contextlib.contextmanager
    def session(self):
        """Keep this source's reader open for a run of operations.

        A no-op by default; a ZIP reuses one reader inside a session.
        """
        yield self

    def names(self) -> list[str]:
        raise NotImplementedError

    def rom_sets(self, platform):
        """Select ROM sets from the members this source exposes."""
        return pick_all_rom_sets(self.names(), platform, read=self.read, head=self.head)

    def read(self, name: str) -> bytes | None:
        raise NotImplementedError

    def head(self, name: str, size: int) -> bytes | None:
        """The first `size` bytes of a member, or None when that is not cheap.

        Stream-capable sources can answer without extracting a whole member.
        Tools that would have to extract a member return None.
        """
        return None

    def loose_path(self, name: str) -> Path | None:
        """Where a member lies on disk as a file of its own, or None."""
        return None

    def copy(self, name: str, destination: Path, *, max_bytes: int | None = None) -> int:
        raise NotImplementedError

    def hash(self, name: str, suffix: str = "") -> dict | None:
        """`hash_bytes` for one member, streamed rather than read whole.

        Verifying a disc set used to `read` every member into memory: a PS3
        image is tens of gigabytes, and a multi-disc archive took a 92 GB host
        to its OOM killer. The shapes below stream; this fallback keeps any
        other `_Source` working as before.
        """
        data = self.read(name)
        return None if data is None else hash_bytes(data, suffix=suffix)

    def hash_variants(self, name: str, suffix: str = "") -> tuple[dict, ...]:
        """Return all DAT hash variants (e.g. headerless + headered) in one pass."""
        h = self.hash(name, suffix)
        return (h,) if h is not None else ()


class _ZipSource(_Source):
    def __init__(self, path: Path):
        self.path = path
        self.prefer_hardlinks = False
        self.last_transfer = ("copy", "")
        self.transfers = {}
        self._archive = None
        self._sessions = 0
        self._cached_names: list[str] | None = None

    @contextlib.contextmanager
    def session(self):
        # Inside a session one reader serves every operation: opening a
        # ZipFile re-parses the central directory, so an open per member made
        # extracting a large archive cost (members x entries). Outside one,
        # each call opens and closes its own reader, so a directory import
        # holding many sources never holds a file open per archive.
        self._sessions += 1
        try:
            yield self
        finally:
            self._sessions -= 1
            if self._sessions == 0:
                self.close()

    @contextlib.contextmanager
    def _reader(self):
        if self._archive is not None:
            yield self._archive
        elif self._sessions:
            self._archive = zipfile.ZipFile(self.path)
            yield self._archive
        else:
            with zipfile.ZipFile(self.path) as archive:
                yield archive

    def close(self) -> None:
        archive, self._archive = self._archive, None
        if archive is not None:
            archive.close()

    def names(self):
        if self._cached_names is None:
            with self._reader() as archive:
                self._cached_names = safe_members(archive, self.path.parent)
        return list(self._cached_names)

    def all_member_names(self) -> list[str]:
        """Every file entry, including any `names()` refuses as unsafe."""
        with self._reader() as archive:
            return [n for n in archive.namelist() if not n.endswith("/")]

    def read(self, name):
        with self._reader() as archive:
            return archive.read(name)

    def head(self, name, size):
        try:
            with self._reader() as archive, archive.open(name) as member:
                return member.read(size)
        except (OSError, RuntimeError, zipfile.BadZipFile, KeyError, NotImplementedError):
            return None

    def member_size(self, name) -> int | None:
        try:
            with self._reader() as archive:
                return int(archive.getinfo(name).file_size)
        except (OSError, RuntimeError, zipfile.BadZipFile, KeyError):
            return None

    def copy(self, name, destination, *, max_bytes: int | None = None) -> int:
        if max_bytes is not None:
            declared = self.member_size(name)
            if declared is not None and declared > max_bytes:
                raise ArchiveSizeLimitError(
                    f"{name} expands to {declared} bytes, exceeding the {max_bytes}-byte limit"
                )
        written = 0
        try:
            with self._reader() as archive, archive.open(name) as src, \
                    open(destination, "wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if max_bytes is not None and written > max_bytes:
                        raise ArchiveSizeLimitError(
                            f"{name} exceeded the {max_bytes}-byte extraction limit"
                        )
                    dst.write(chunk)
        except ArchiveSizeLimitError:
            with contextlib.suppress(OSError):
                Path(destination).unlink(missing_ok=True)
            raise
        return written

    def hash(self, name, suffix=""):
        """Hash one member as it decompresses, a chunk at a time."""
        with self._reader() as archive, archive.open(name) as src:
            return hash_stream(src, suffix=suffix)

    def hash_variants(self, name, suffix=""):
        """Hash one member into all DAT variants in a single streaming read."""
        with self._reader() as archive, archive.open(name) as src:
            return cartridge_hashes(src, suffix)


#: bsdtar treats every member argument as a shell-style glob: `[` opens a
#: character class, `*`/`?` are wildcards, `\` escapes. Scene names are full of
#: brackets -- every Switch release ships as
#: `Title [010012101468C000][v0][US].nsp` -- and the literal member name can
#: never match the pattern it parses as, so extraction reports "Not found in
#: archive" for a member that `-tf` lists fine. Backslash-escaping every
#: metacharacter makes the pattern mean exactly the name.
_GLOB_METACHARS = re.compile(r"([*?[\]\\])")


def bsdtar_pattern(name: str) -> str:
    """Escape glob metacharacters so bsdtar matches `name` literally."""
    return _GLOB_METACHARS.sub(r"\\\1", name)


class _BsdtarSource(_Source):
    """7z and rar, via libarchive.

    Every member is read by re-invoking `bsdtar` rather than unpacking the
    archive once. A disc release is a handful of files and the sheet is a few
    hundred bytes, so the cost is small -- and unpacking the whole thing means
    materialising up to twelve gigabytes to keep four of them.
    """

    def __init__(self, path: Path, tool: str):
        self.path = path
        self.tool = tool
        self._cached_names: list[str] | None = None

    def _run(self, args: list[str], **kw):
        return subprocess.run(args, capture_output=True, check=True,
                              timeout=600, stdin=subprocess.DEVNULL, **kw)

    def _list_command(self) -> list[str]:
        """The command that lists the members, one per line."""
        return [self.tool, "-tf", str(self.path)]

    def _list(self, stdout: str) -> list[str]:
        """Member names from the list command's output."""
        return [line.strip() for line in stdout.splitlines()]

    def _extract_command(self, name: str) -> list[str]:
        """The command that writes member `name`, and nothing else, to stdout."""
        return [self.tool, "-xOf", str(self.path), "--", bsdtar_pattern(name)]

    def _check_size(self, name: str, written: int) -> None:
        """Raise if `written` bytes cannot be the whole of member `name`.

        bsdtar exits non-zero when it cannot finish a member, so there is
        nothing to check here; tools that exit 0 on a short read override it.
        """

    #: Text encoding of the list command's output; None is the locale's.
    _list_encoding: str | None = None

    def names(self):
        if self._cached_names is None:
            out = self._run(self._list_command(), text=True, encoding=self._list_encoding)
            self._cached_names = [
                n for n in self._list(out.stdout)
                if n and not n.endswith("/") and is_safe_name(n, self.path.parent)
            ]
        return list(self._cached_names)

    def read(self, name):
        data = self._run(self._extract_command(name)).stdout
        self._check_size(name, len(data))
        return data

    def member_size(self, name: str) -> int | None:
        return None

    #: How much of a tool's diagnostics a failed copy keeps.
    _DIAGNOSTICS = 4096

    def _failed(self, proc_args, returncode: int, errors, name: str) -> subprocess.CalledProcessError:
        """The failure of a copy, carrying what the tool said, so damage can be told apart.

        Tools print member and archive names unquoted beside their errors
        (`Encrypted Adventure.sfc : Error : CRC Failed`), so both are taken
        out of the diagnostics first: a name never decides what they mean.
        """
        said = b""
        with contextlib.suppress(OSError):
            errors.seek(0)
            said = errors.read(self._DIAGNOSTICS)
        text = said.decode("utf-8", "replace")
        for known in sorted({str(self.path), self.path.name, name, PurePosixPath(name).name} - {""},
                            key=len, reverse=True):
            text = text.replace(known, "<name>")
        return subprocess.CalledProcessError(returncode, proc_args, stderr=text.encode("utf-8"))

    def copy(self, name, destination, *, max_bytes: int | None = None) -> int:
        # The tool's diagnostics go to a temporary file, never a pipe, so a
        # chatty tool cannot fill a pipe and stall the copy.
        with tempfile.TemporaryFile() as errors:
            return self._copy(name, destination, max_bytes, errors)

    def _copy(self, name, destination, max_bytes, errors) -> int:
        if max_bytes is None:
            with open(destination, "wb") as dst:
                done = subprocess.run(self._extract_command(name), stdout=dst, stderr=errors,
                                      check=False, timeout=600, stdin=subprocess.DEVNULL)
            if done.returncode:
                with contextlib.suppress(OSError):
                    Path(destination).unlink(missing_ok=True)
                raise self._failed(done.args, done.returncode, errors, name)
            written = Path(destination).stat().st_size
            self._check_size(name, written)
            return written
        declared = self.member_size(name)
        if declared is not None and declared > max_bytes:
            raise ArchiveSizeLimitError(
                f"{name} expands to {declared} bytes, exceeding the {max_bytes}-byte limit"
            )
        written = 0
        stalled = threading.Event()
        finished = threading.Event()
        last_byte = [time.monotonic()]
        proc = subprocess.Popen(
            self._extract_command(name),
            stdout=subprocess.PIPE,
            stderr=errors,
            stdin=subprocess.DEVNULL,
        )

        def watchdog() -> None:
            while not finished.wait(1):
                if time.monotonic() - last_byte[0] > self.STALL_TIMEOUT:
                    stalled.set()
                    if proc.poll() is None:
                        with contextlib.suppress(OSError):
                            proc.kill()
                    return

        guard = threading.Thread(target=watchdog, daemon=True)
        guard.start()
        try:
            with open(destination, "wb") as dst:
                if proc.stdout is None:
                    raise RuntimeError(f"{Path(self.tool).name} stdout unavailable")
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    last_byte[0] = time.monotonic()
                    written += len(chunk)
                    if written > max_bytes:
                        proc.kill()
                        raise ArchiveSizeLimitError(
                            f"{name} exceeded the {max_bytes}-byte extraction limit"
                        )
                    dst.write(chunk)
            proc.wait(timeout=self.STALL_TIMEOUT)
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=5)
            with contextlib.suppress(OSError):
                Path(destination).unlink(missing_ok=True)
            raise
        finally:
            finished.set()
            guard.join()
        if stalled.is_set():
            with contextlib.suppress(OSError):
                Path(destination).unlink(missing_ok=True)
            raise TimeoutError(
                f"{Path(self.tool).name} produced nothing for {self.STALL_TIMEOUT}s "
                f"while extracting {name!r}"
            )
        if proc.returncode:
            with contextlib.suppress(OSError):
                Path(destination).unlink(missing_ok=True)
            raise self._failed(proc.args, proc.returncode, errors, name)
        self._check_size(name, written)
        return written

    #: Seconds `bsdtar` may go without producing a byte before `hash` gives
    #: up on the member. Not a deadline on the whole read: a 40 GB disc off a
    #: spinning array legitimately takes longer than `_run`'s 600 seconds, and
    #: failing it would undo the point of streaming. A stall is what hangs.
    STALL_TIMEOUT = 600

    def hash(self, name, suffix=""):
        """Hash one member as `bsdtar` streams it out of the archive."""
        variants = self.hash_variants(name, suffix)
        return variants[0] if variants else None

    def hash_variants(self, name, suffix=""):
        """Hash one member into all DAT variants as `bsdtar` streams it out.

        A watchdog kills `bsdtar` if it produces nothing for `STALL_TIMEOUT`
        seconds; the stall surfaces as `TimeoutError`, which `verify_set`
        reports as UNKNOWN rather than blocking the import forever.
        """
        stalled = threading.Event()
        finished = threading.Event()
        last_byte = [time.monotonic()]
        written = [0]
        with subprocess.Popen(self._extract_command(name),
                              stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL) as proc:

            class _Progress:
                """`proc.stdout` that records when data last arrived."""

                def read(self, size):
                    block = proc.stdout.read1(size)
                    last_byte[0] = time.monotonic()
                    written[0] += len(block)
                    return block

            def watchdog():
                while not finished.wait(1):
                    if time.monotonic() - last_byte[0] > self.STALL_TIMEOUT:
                        stalled.set()
                        if proc.poll() is None:
                            try:
                                proc.kill()
                            except OSError:
                                # It may have exited between poll() and kill().
                                pass
                        return

            guard = threading.Thread(target=watchdog, daemon=True)
            guard.start()
            exited_after_eof = False
            try:
                hashes = cartridge_hashes(_Progress(), suffix)
                try:
                    # EOF only means stdout closed. Keep the child bounded too:
                    # a broken helper can close stdout and then hang forever.
                    proc.wait(timeout=self.STALL_TIMEOUT)
                except subprocess.TimeoutExpired:
                    exited_after_eof = True
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                raise
            finally:
                finished.set()
                guard.join()
        if exited_after_eof:
            raise TimeoutError(f"{Path(self.tool).name} did not exit within {self.STALL_TIMEOUT}s "
                               f"after finishing {name!r}")
        if stalled.is_set():
            raise TimeoutError(f"{Path(self.tool).name} produced nothing for {self.STALL_TIMEOUT}s "
                               f"while extracting {name!r}")
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, proc.args)
        self._check_size(name, written[0])
        return hashes


class _RarToolSource(_BsdtarSource):
    """A RAR archive, split or not, read with 7-Zip or unar.

    `volumes` is every volume in order, the first being `path`; both tools
    find the later volumes themselves from the first one's name. unar does
    not recognise a RAR named `name.001`, so for that naming it is handed
    symlinks under the names RAR itself would have used, in a temporary
    directory this source removes on `close`.

    Both tools exit 0 for some short reads (unar when a later volume is
    missing, 7-Zip when no member matched), so every extraction is checked
    against the size the listing reported.
    """

    #: 7-Zip is told to list in UTF-8 (-sccUTF-8) and lsar writes JSON in UTF-8.
    _list_encoding = "utf-8"

    def __init__(self, path: Path, tool: RarTool, volumes: list[Path] | None = None):
        super().__init__(path, tool.path)
        self.rar = tool
        self.volumes = volumes or [path]
        self._sizes: dict[str, int] = {}
        self._indexes: dict[str, int] = {}
        self._staged: str | None = None
        self.archive = path
        key = _rar_volume_key(path)
        # unar opens a lone `.001` by its contents; only a set needs RAR's names.
        if tool.kind == "unar" and len(self.volumes) > 1 and key and key[0][0] == "num":
            try:
                self.archive = self._stage_rar_names()
            except OSError as exc:
                self.close()
                raise RuntimeError(
                    f"{path.name}: unar needs the volumes under RAR's own names, and "
                    f"they could not be linked in a temporary folder ({exc})") from exc

    def _stage_rar_names(self) -> Path:
        """Symlink each `.NNN` volume under its RAR name; return the first.

        Raises OSError when symlinks cannot be made (Windows without the
        privilege); the caller removes the folder.
        """
        self._staged = tempfile.mkdtemp(prefix="romarr-rar-")
        first = self.volumes[0]
        signature = _rar_signature(first)
        try:
            with open(first, "rb") as handle:
                head = handle.read(13)
        except OSError:
            head = b""
        # RAR 4 main header flag 0x0010 says the volumes are named name.partN.rar;
        # without it RAR expects name.rar, name.r00, ... RAR 5 always uses partN.
        part_names = (signature == _RAR5_SIGNATURE
                      or (len(head) >= 12 and head[7 + 2] == 0x73
                          and int.from_bytes(head[10:12], "little") & 0x0010))
        width = max(2, len(str(len(self.volumes))))
        for number, volume in enumerate(self.volumes, start=1):
            if part_names:
                staged = f"set.part{number:0{width}d}.rar"
            elif number == 1:
                staged = "set.rar"
            else:
                letter = chr(ord("r") + (number - 2) // 100)
                staged = f"set.{letter}{(number - 2) % 100:02d}"
            os.symlink(volume.resolve(), os.path.join(self._staged, staged))
        return Path(self._staged) / (f"set.part{1:0{width}d}.rar" if part_names else "set.rar")

    def close(self) -> None:
        """Remove the staged symlinks, if any."""
        if self._staged:
            shutil.rmtree(self._staged, ignore_errors=True)
            self._staged = None

    def _type_switch(self) -> list[str]:
        """7-Zip reads a `.001` as a generic split file unless told which RAR it is.

        `-trar` selects only the RAR 4 reader, so a RAR 5 set needs `-trar5`.
        """
        if self.path.suffix.lower() == ".rar":
            return []
        return ["-trar5"] if _rar_signature(self.path) == _RAR5_SIGNATURE else ["-trar"]

    def _list_command(self) -> list[str]:
        """7-Zip's technical listing, or lsar's JSON listing, of the whole set."""
        if self.rar.kind == "7z":
            return [self.rar.path, "l", "-slt", "-ba", "-sccUTF-8", *self._type_switch(),
                    "--", str(self.archive)]
        return [self.rar.lister, "-j", str(self.archive)]

    def _list(self, stdout: str) -> list[str]:
        """Parse 7-Zip's technical listing or lsar's JSON, keeping sizes and indexes."""
        names = []
        if self.rar.kind == "7z":
            entry: dict[str, str] = {}
            for line in [*stdout.splitlines(), ""]:
                if line.strip():
                    key, _, value = line.partition(" = ")
                    entry[key.strip()] = value
                    continue
                if entry.get("Path") and entry.get("Folder") != "+":
                    names.append(entry["Path"])
                    if entry.get("Size", "").isdigit():
                        self._sizes[entry["Path"]] = int(entry["Size"])
                entry = {}
            return names
        listing = json.loads(stdout or "{}")
        for item in listing.get("lsarContents", []):
            name = item.get("XADFileName")
            if not name or item.get("XADIsDirectory"):
                continue
            if not isinstance(item.get("XADIndex"), int):
                continue  # unar extracts by index; an entry without one cannot be read
            names.append(name)
            self._indexes[name] = item["XADIndex"]
            if isinstance(item.get("XADFileSize"), int):
                self._sizes[name] = item["XADFileSize"]
        return names

    def _extract_command(self, name: str) -> list[str]:
        """The command that writes member `name` to stdout.

        7-Zip gets the name with `-spd`, so brackets and `*` are literal; unar
        gets the member's index from the listing, so no name is parsed at all.
        """
        if not self._sizes and not self._indexes:
            self.names()
        if self.rar.kind == "7z":
            # -spd: match the name literally, never as a wildcard.
            return [self.rar.path, "e", "-so", "-spd", "-bd", "-y", *self._type_switch(),
                    "--", str(self.archive), name]
        if name not in self._indexes:
            raise ValueError(f"{name!r} is not in {self.path.name}")
        return [self.rar.path, "-q", "-o", "-", "-i", str(self.archive),
                str(self._indexes[name])]

    def member_size(self, name: str) -> int | None:
        if not self._sizes and not self._indexes:
            self.names()
        return self._sizes.get(name)

    def _check_size(self, name: str, written: int) -> None:
        """Raise when the bytes written differ from the size the listing gave."""
        expected = self._sizes.get(name)
        if expected is not None and written != expected:
            raise ShortMember(
                f"{self.path.name}: {name} came out as {written} bytes, but the "
                f"archive lists {expected}; a volume of the set may be missing "
                "or damaged")


class _SplitSevenZipSource(_RarToolSource):
    """A split 7-Zip or spanned ZIP set read with 7-Zip (`7zz`/`7z`)."""

    def _type_switch(self) -> list[str]:
        return []


class _SplitZipSource(_Source):
    """Concatenate `.zip.001` / `.001` split ZIP volumes into a bounded staged ZIP.

    Outer split ZIP sets use their own `_MAX_MIXED_NESTED_BYTES` (32 GiB)
    staging ceiling rather than consuming the smaller 512 MiB nested-archive
    `StagingBudget`, so ordinary disc and PC bundles remain inspectable while
    nested inner archives retain their stricter budget.
    """

    def __init__(self, volumes: list[Path], *, outer_max_bytes: int | None = None):
        self.volumes = list(volumes)
        self._tmpdir: Path | None = None
        self._inner: _Source | None = None
        cap = _MAX_MIXED_NESTED_BYTES if outer_max_bytes is None else outer_max_bytes
        total = 0
        try:
            for vol in self.volumes:
                size = vol.stat().st_size
                total += size
                if total > cap:
                    raise ArchiveSizeLimitError("split ZIP exceeds outer staging safety limit")
            self._tmpdir = Path(tempfile.mkdtemp(prefix="romarr-splitzip-"))
            staged = self._tmpdir / "combined.zip"
            with open(staged, "wb") as dst:
                for vol in self.volumes:
                    with open(vol, "rb") as src:
                        shutil.copyfileobj(src, dst, length=1 << 20)
            check_zip_central_directory(staged, max_members=MAX_OUTER_ZIP_MEMBERS)
            self._inner = _ZipSource(staged)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        inner, self._inner = self._inner, None
        if inner is not None:
            inner.close()
        if self._tmpdir is not None and self._tmpdir.exists():
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None

    def session(self):
        return self._inner.session()

    def names(self):
        return self._inner.names()

    def member_size(self, name):
        return self._inner.member_size(name)

    def read(self, name):
        return self._inner.read(name)

    def head(self, name, size):
        return self._inner.head(name, size)

    def copy(self, name, destination, *, max_bytes: int | None = None):
        return self._inner.copy(name, destination, max_bytes=max_bytes)

    def hash(self, name, suffix=""):
        return self._inner.hash(name, suffix)

    def hash_variants(self, name, suffix=""):
        return self._inner.hash_variants(name, suffix)


def _split_archive_source(
    first: Path,
    volumes: list[Path],
) -> _Source:
    """Open a split `.7z.001`, `.zip.001`, `.001`, or spanned `.zip`+`.z01` set."""
    kind = _split_archive_kind(first)
    if kind == "zip" and not any(re.fullmatch(r".+\.z\d{2}", v.name.lower()) for v in volumes[1:]):
        return _SplitZipSource(volumes)
    tool = seven_zip_path()
    if tool is None:
        raise MissingArchiveTool(
            f"{first.name} is part of a split archive ({len(volumes)} volume(s)) and "
            "7-Zip (7zz/7z) is not installed, so its volumes cannot be joined. "
            "Install 7-Zip or use the official ROMarr container image, which ships 7zz."
        )
    return _SplitSevenZipSource(first, RarTool("7z", tool), volumes)


def _companion_volumes_for(download: Path, member_paths=None) -> tuple[list[Path], str]:
    """Discover permitted companion volumes for a single-file `.001`/RAR entry path."""
    if member_paths is not None:
        candidates = [Path(p) for p in member_paths if Path(p).is_file() and not Path(p).is_symlink()]
        if download not in candidates:
            candidates.append(download)
    else:
        try:
            candidates = [
                p for p in sorted(download.parent.iterdir())
                if p.is_file() and not p.is_symlink()
            ]
        except OSError:
            candidates = [download]
    rar_groups, _ = rar_sets(candidates)
    if download in rar_groups:
        return rar_groups[download], "rar"
    split_groups, _ = split_archive_sets(candidates)
    if download in split_groups:
        return split_groups[download], "split"
    if _rar_signature(download):
        return [download], "rar"
    if _split_archive_kind(download):
        return [download], "split"
    return [download], ""


def _walk_files_within(root_dir: Path, member_paths: list[Path] | None = None) -> list[Path]:
    """List regular files inside `root_dir`, rejecting symlinks that escape it.

    Resolves `root_dir` once and walks with `os.scandir` so non-symlink files
    in non-symlink directories never pay a per-file `resolve()` syscall (#919).
    """
    root_resolved = root_dir.resolve()
    if member_paths is not None:
        verified_parents: dict[Path, bool] = {}

        def _parent_inside(parent: Path) -> bool:
            cached = verified_parents.get(parent)
            if cached is not None:
                return cached
            inside = parent.resolve().is_relative_to(root_resolved)
            verified_parents[parent] = inside
            return inside

        for entry in member_paths:
            if entry.is_symlink():
                if not entry.resolve().is_relative_to(root_resolved):
                    raise ValueError(f"source escapes download directory: {entry}")
            elif not _parent_inside(entry.parent):
                raise ValueError(f"source escapes download directory: {entry}")
        return list(member_paths)

    files: list[Path] = []
    stack: list[Path] = [root_dir]
    while stack:
        current = stack.pop()
        with os.scandir(current) as it:
            entries = sorted(it, key=lambda e: e.name)
        subdirs: list[Path] = []
        for entry in entries:
            if entry.is_symlink():
                entry_path = Path(entry.path)
                resolved = entry_path.resolve()
                if resolved.is_file():
                    if not resolved.is_relative_to(root_resolved):
                        raise ValueError(f"source escapes download directory: {entry_path}")
                    files.append(entry_path)
            elif entry.is_dir(follow_symlinks=False):
                subdirs.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                files.append(Path(entry.path))
        # Push subdirs in reverse so popping visits them in sorted order.
        stack.extend(reversed(subdirs))
    return files


class _PathSource(_Source):
    """A bare ROM file, or a directory the download client already unpacked."""

    def __init__(self, path: Path, member_paths: list[Path] | None = None):
        self.path = path
        self.member_paths = member_paths
        self.prefer_hardlinks = False
        self.last_transfer = ("copy", "")
        self.transfers = {}
        self._cached_names: list[str] | None = None

    def names(self):
        if self._cached_names is None:
            if self.path.is_file():
                self._cached_names = [self.path.name]
            else:
                files = _walk_files_within(self.path, self.member_paths)
                self._cached_names = [str(p.relative_to(self.path)).replace("\\", "/") for p in files]
        return list(self._cached_names)

    def read(self, name):
        target = self.path if self.path.is_file() else self.path / name
        try:
            return target.read_bytes()
        except OSError:
            return None

    def head(self, name, size):
        """Read the start of a regular file without following a link."""
        return game_packages.read_head(self.path if self.path.is_file() else self.path / name, size)

    def loose_path(self, name):
        """The file itself: this source holds nothing but loose files."""
        return self.path if self.path.is_file() else self.path / name

    def hash(self, name, suffix=""):
        """Hash the file a chunk at a time; None if it can't be opened."""
        target = self.path if self.path.is_file() else self.path / name
        try:
            with open(target, "rb") as handle:
                return hash_stream(handle, suffix=suffix)
        except OSError:
            return None

    def hash_variants(self, name, suffix=""):
        """Hash the file into all DAT variants in one read; () if unreadable."""
        target = self.path if self.path.is_file() else self.path / name
        try:
            with open(target, "rb") as handle:
                return cartridge_hashes(handle, suffix)
        except OSError:
            return ()

    def copy(self, name, destination, *, max_bytes: int | None = None) -> int:
        source = self.path if self.path.is_file() else self.path / name
        if max_bytes is not None:
            size = source.stat().st_size
            if size > max_bytes:
                raise ArchiveSizeLimitError(
                    f"{name} is {size} bytes, exceeding the {max_bytes}-byte limit"
                )
        # The source belongs to the download client.  Copy its bytes, not its
        # permission bits: propagating a client's private 0700/0600 mode made
        # the imported library file unreadable to the shared media group.
        # A new destination therefore follows the process umask, while the
        # source inode, owner, group and mode remain untouched.
        self.last_transfer = ("copy", "")
        if self.prefer_hardlinks:
            original = source.lstat()
            mode = original.st_mode
            # Shared libraries need readable files. Never chmod a seeded inode.
            if not stat.S_ISREG(mode):
                reason = "source is not an unchanged regular file"
            elif mode & 0o444 != 0o444:
                reason = "source permissions do not allow shared library reads"
            else:
                try:
                    os.link(source, destination, follow_symlinks=False)
                except OSError as exc:
                    if exc.errno not in {errno.EXDEV, errno.EPERM, errno.EACCES,
                                         errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS,
                                         errno.EMLINK}:
                        raise
                    reason = f"hardlink unavailable: {exc.strerror or exc}"
                else:
                    linked = Path(destination).lstat()
                    current = source.lstat()
                    def identity(value):
                        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
                    if (not stat.S_ISREG(linked.st_mode)
                            or identity(linked) != identity(original)
                            or identity(current) != identity(original)):
                        Path(destination).unlink()
                        raise OSError(errno.ESTALE, "source changed while creating hardlink")
                    self.last_transfer = ("hardlink", "")
                    self.transfers[name] = self.last_transfer
                    return int(linked.st_size)
            self.last_transfer = ("copy", reason)
        shutil.copyfile(source, destination)
        self.transfers[name] = self.last_transfer
        return int(Path(destination).stat().st_size)


def _complete_nested_zip_sets(sets, read):
    """Reject incomplete nested playlists and readable CUE/GDI disc sheets.

    An unreadable disc sheet retains the existing companion-file fallback.
    """
    accepted = []
    for game in sets:
        if game.primary.lower().endswith(".m3u"):
            try:
                raw = read(game.primary)
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
                raw = None
            if raw is None:
                log.warning("skipping unreadable nested ZIP playlist %r", game.primary)
                continue
            contents = raw.decode("utf-8-sig", errors="replace") if isinstance(raw, bytes) else str(raw)
            requested = [line.strip() for line in contents.splitlines()
                         if line.strip() and not line.lstrip().startswith("#")]
            present = {Path(name.replace("\\", "/")).name.casefold()
                       for name in game.members if name != game.primary}
            normalized = [name[2:] if name.startswith("./") else name
                          for name in requested]
            valid = bool(normalized) and all(
                name not in ("", ".", "..") and "/" not in name
                and "\\" not in name and ":" not in name
                and name.casefold() in present for name in normalized)
            if not valid:
                log.warning("skipping incomplete nested ZIP playlist %r", game.primary)
                continue

        # Playlists may reference CUE/GDI files; verify their track lists too.
        members = list(game.members)
        sheets = [member for member in members
                  if member.lower().endswith((".cue", ".gdi"))]
        # Index once for this set, preserving _resolve_beside's first-match,
        # case-insensitive, same-directory companion resolution.
        by_directory = {}
        if sheets:
            for member in members:
                by_directory.setdefault(_parent(member), {}).setdefault(
                    _basename(member).lower(), member)
        incomplete_sheet = None
        for sheet in sheets:
            named = _names_in_sheet(sheet, read, _cue_and_gdi_names)
            if named is None:
                continue
            by_key = by_directory[_parent(sheet)]
            # Multi-file disc imports flatten companions on publication. A
            # reference to another directory cannot safely resolve after that.
            if not named or any(
                not (reference := name.replace("\\", "/").removeprefix("./"))
                or "/" in reference or ":" in reference
                or reference in (".", "..")
                or (match := by_key.get(reference.lower())) is None
                or match == sheet for name in named
            ):
                incomplete_sheet = sheet
                break
        if incomplete_sheet is not None:
            log.warning("skipping incomplete nested ZIP disc sheet %r", incomplete_sheet)
            continue
        accepted.append(game)
    return accepted

class _NestedZipSource(_Source):
    """Present nested ZIP members through the existing streaming ZIP readers.

    Each inner archive owns its own ROM sets, so matching CUE/BIN names in
    different inner archives cannot be combined into an invalid disc.
    """

    def __init__(self, path: Path, staging_budget=None):
        self.path = path
        self._index = NestedZipIndex(path, is_safe_name, staging_budget=staging_budget)
        self._sources = {}

    def close(self):
        """Close the staged inner ZIP containers used by this source."""
        self._index.close()

    def names(self):
        """Expose members with their full nested archive provenance."""
        return self._index.names()

    def _member_source(self, name):
        """Resolve a qualified name to its owning ZIP reader and member."""
        leaf = self._index.member(name)
        if leaf is None:
            return None, None
        if leaf.archive_path not in self._sources:
            self._sources[leaf.archive_path] = _ZipSource(leaf.archive_path)
        return self._sources[leaf.archive_path], leaf

    def group_key(self, name):
        """Keep CUE/BIN sidecars inside the ZIP that actually owns them."""
        leaf = self._index.member(name)
        return leaf.archive_path if leaf else None

    def member_size(self, name):
        """Return a ZIP member's declared size for a review-only preview."""
        leaf = self._index.member(name)
        return leaf.size if leaf else None

    def rom_sets(self, platform):
        """Keep complete digital installers, but isolate each disc archive."""
        if platform.media == "digital":
            # A PC installer can span outer and inner ZIPs: setup.exe may
            # depend on .bin files in either container. Preserve one set.
            return pick_all_rom_sets(self.names(), platform, read=self.read, head=self.head)
        groups = {}
        for name in self.names():
            groups.setdefault(self.group_key(name), []).append(name)
        selected = [game for names in groups.values()
                    for game in pick_all_rom_sets(names, platform, read=self.read, head=self.head)]
        return _complete_nested_zip_sets(selected, self.read)

    def read(self, name):
        """Read a small descriptor using the member's original ZIP source."""
        source, leaf = self._member_source(name)
        return source.read(leaf.member) if source else None

    def head(self, name, size):
        source, leaf = self._member_source(name)
        return source.head(leaf.member, size) if source else None

    def hash(self, name, suffix=""):
        """Reuse streamed ZIP hashing; never materialize a disc image."""
        source, leaf = self._member_source(name)
        return source.hash(leaf.member, suffix) if source else None

    def hash_variants(self, name, suffix=""):
        """Reuse streamed ZIP variant hashing; never materialize a disc image."""
        source, leaf = self._member_source(name)
        return source.hash_variants(leaf.member, suffix) if source else ()

    def copy(self, name, destination, *, max_bytes: int | None = None) -> int:
        """Copy one selected leaf without changing its original download."""
        source, leaf = self._member_source(name)
        if source is None:
            raise ValueError(f"nested ZIP member no longer exists: {name!r}")
        if max_bytes is None:
            return source.copy(leaf.member, destination)
        return source.copy(leaf.member, destination, max_bytes=max_bytes)


class _DirectorySource(_PathSource):
    """Index loose files and archives, keeping ROM sets within each source."""

    def __init__(self, path, member_paths: list[Path] | None = None,
                 platform: Platform | None = None):
        """Index each archive once and keep its members tied to their source."""
        super().__init__(path, member_paths)
        self._platform = platform
        self.members = {}
        self._cleanup = ExitStack()
        self._staging_budget = StagingBudget()
        try:
            self._index_sources(path)
        except BaseException:
            self.close()
            raise

    def _index_sources(self, path):
        """Index a directory while sharing one temporary-staging budget."""
        # Every file passes the escape check before any is opened: grouping
        # reads the first bytes of a .001, and a set's tool reads all its volumes.
        files = _walk_files_within(path, self.member_paths)
        volume_sets, later_volumes = rar_sets(files)
        split_sets, split_later = split_archive_sets(files)
        later_volumes = later_volumes | split_later
        for entry in files:
            if entry in later_volumes:
                # Read through the set's first volume, never on its own.
                continue
            relative = entry.relative_to(path).as_posix()
            if (entry not in volume_sets and entry not in split_sets
                    and not is_archive_name(entry.name)):
                if relative in self.members:
                    raise ValueError(f"duplicate source member: {relative}")
                self.members[relative] = (self, relative)
                continue
            if (self._platform is not None and self._platform.archive_is_the_rom
                    and entry not in volume_sets and entry not in split_sets
                    and not is_tar_name(entry.name)):
                if relative in self.members:
                    raise ValueError(f"duplicate source member: {relative}")
                self.members[relative] = (self, relative)
                continue
            try:
                if entry in volume_sets:
                    archive = _maybe_wrap_mixed_nested(
                        _rar_source(entry, volume_sets[entry]),
                        self._platform, staging_budget=self._staging_budget)
                elif entry in split_sets:
                    archive = _maybe_wrap_mixed_nested(
                        _split_archive_source(entry, split_sets[entry]),
                        self._platform, staging_budget=self._staging_budget)
                else:
                    archive = _source_for(
                        entry, self._platform, staging_budget=self._staging_budget)
                self._cleanup.callback(archive.close)
                for member in archive.names():
                    name = relative + "/" + member
                    if name in self.members:
                        raise ValueError(f"duplicate archive member: {member}")
                    self.members[name] = (archive, member)
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile,
                    MissingArchiveTool, subprocess.SubprocessError) as exc:
                detail = getattr(exc, "stderr", None) or str(exc)
                if isinstance(detail, bytes):
                    detail = detail.decode(errors="replace")
                raise ValueError(f"cannot inspect {relative}: {detail}") from exc

    def close(self):
        """Release every owned source, even if one cleanup callback fails."""
        self._cleanup.close()

    def names(self):
        """List loose paths and archive members using distinct source paths."""
        return list(self.members)

    def rom_sets(self, platform):
        """Keep companions together without joining files from different archives."""
        groups = {}
        for name, (source, member) in self.members.items():
            key = ((source, source.group_key(member))
                   if isinstance(source, _NestedZipSource) else source)
            groups.setdefault(key, []).append(name)
        selected = []
        for key, names in groups.items():
            games = pick_all_rom_sets(names, platform, read=self.read, head=self.head)
            if isinstance(key, tuple) and isinstance(key[0], _NestedZipSource):
                games = _complete_nested_zip_sets(games, self.read)
            selected.extend(games)
        return selected

    def member_size(self, name):
        """Expose nested ZIP member sizes without reading their payloads."""
        entry = self.members.get(name)
        if entry is None:
            return None
        source, member = entry
        return source.member_size(member) if isinstance(source, _NestedZipSource) else None

    def read(self, name):
        """Read a loose file or delegate an archive member to its archive."""
        if name not in self.members:
            return None
        source, member = self.members[name]
        return super().read(member) if source is self else source.read(member)

    def head(self, name, size):
        if name not in self.members:
            return None
        source, member = self.members[name]
        return super().head(member, size) if source is self else source.head(member, size)

    def loose_path(self, name):
        """The file, unless the member is inside one of the archives."""
        source, member = self.members.get(name, (None, ""))
        return super().loose_path(member) if source is self else None

    def hash(self, name, suffix=""):
        """Hash through the owning source so large members can be streamed."""
        if name not in self.members:
            return None
        source, member = self.members[name]
        return super().hash(member, suffix) if source is self else source.hash(member, suffix)

    def hash_variants(self, name, suffix=""):
        """Hash variants through the owning source so large members can be streamed."""
        if name not in self.members:
            return ()
        source, member = self.members[name]
        return super().hash_variants(member, suffix) if source is self else source.hash_variants(member, suffix)

    def copy(self, name, destination, *, max_bytes: int | None = None) -> int:
        """Extract archive members and record that they cannot be hardlinked."""
        source, member = self.members[name]
        if source is self:
            if max_bytes is None:
                return super().copy(member, destination)
            return super().copy(member, destination, max_bytes=max_bytes)
        written = (
            source.copy(member, destination)
            if max_bytes is None
            else source.copy(member, destination, max_bytes=max_bytes)
        )
        self.last_transfer = ("extracted", "archive members require extraction")
        self.transfers[name] = self.last_transfer
        return written


class ShortMember(RuntimeError):
    """A member came out a different size from the one its archive lists: the
    archive, or a volume of its set, is cut off or damaged."""


class MissingArchiveTool(Exception):
    """The download is in a format no installed tool can open."""


class ArchiveSizeLimitError(ValueError):
    """Raised when an archive member or extraction exceeds its byte budget."""


class UnsupportedNestedArchive(Exception):
    """An archive contains nested archive layers that cannot be safely unpacked (#382)."""


_MIXED_NESTED_SUFFIXES = (".zip", ".7z", ".rar")
_MAX_MIXED_NESTED_ARCHIVES = 32
_MAX_MIXED_NESTED_BYTES = 32 * 1024 * 1024 * 1024  # 32 GiB safety ceiling


def _is_nested_archive_member(name: str) -> bool:
    low = str(name or "").replace("\\", "/").lower()
    return not low.endswith("/") and low.endswith(_MIXED_NESTED_SUFFIXES)


def _open_flat_archive(archive_path: Path) -> _Source:
    """Open a single extracted inner archive without further recursion."""
    suffix = archive_path.suffix.lower()
    if suffix in _STDLIB_ARCHIVES:
        check_zip_central_directory(archive_path, max_members=MAX_OUTER_ZIP_MEMBERS)
        return _ZipSource(archive_path)
    if suffix == ".rar":
        tool = rar_tool()
        if tool is None:
            raise UnsupportedNestedArchive(
                f"Nested RAR archive {archive_path.name} cannot be read because no RAR tool (7z/unar) is installed"
            )
        return _RarToolSource(archive_path, tool)
    if is_archive_name(archive_path.name):
        tool = bsdtar_path()
        if tool is None:
            raise UnsupportedNestedArchive(
                f"Nested {suffix} archive {archive_path.name} cannot be read because bsdtar is not installed"
            )
        return _BsdtarSource(archive_path, tool)
    raise UnsupportedNestedArchive(f"Unsupported nested archive format: {archive_path.name}")


class _MixedNestedArchiveSource(_Source):
    """Read mixed nested archives (e.g., RAR containing 7z/ZIP + standalone updates) safely (#382).

    Preserves the original outer archive, bounds recursion to 2 layers, enforces
    safe paths and temporary staging limits, and always cleans up staged files on close().
    """

    def __init__(self, outer: _Source, *, staging_budget: StagingBudget | None = None):
        self.outer = outer
        self.staging_budget = staging_budget
        self._tmpdir: Path | None = None
        self._inner_sources: dict[str, _Source] = {}
        # Maps virtual member name -> (source_kind, outer_or_inner_key, inner_member_name)
        self._index: dict[str, tuple[str, str, str]] = {}
        self._indexed = False

    def _build_index(self) -> None:
        if self._indexed:
            return
        self._indexed = True
        outer_names = self.outer.names()
        nested_count = 0
        staged_bytes = 0
        try:
            for member in outer_names:
                norm = member.replace("\\", "/").lstrip("/")
                if not norm or norm.endswith("/") or ".." in PurePosixPath(norm).parts:
                    continue
                if not _is_nested_archive_member(norm):
                    self._index[norm] = ("outer", "", member)
                    continue
                nested_count += 1
                if nested_count > _MAX_MIXED_NESTED_ARCHIVES:
                    raise UnsupportedNestedArchive(
                        f"Archive contains more than {_MAX_MIXED_NESTED_ARCHIVES} nested archives"
                    )
                if self._tmpdir is None:
                    self._tmpdir = Path(tempfile.mkdtemp(prefix="romarr-mixed-"))
                safe_name = f"{nested_count:03d}-{Path(norm).name}"
                staged_path = (self._tmpdir / safe_name).resolve()
                if not staged_path.is_relative_to(self._tmpdir.resolve()):
                    raise UnsupportedNestedArchive(f"Unsafe nested archive path: {member}")
                remaining = _MAX_MIXED_NESTED_BYTES - staged_bytes
                if self.staging_budget is not None:
                    budget_left = max(0, self.staging_budget.limit - self.staging_budget.used)
                    remaining = min(remaining, budget_left)
                if remaining <= 0:
                    raise UnsupportedNestedArchive("Nested archives exceed temporary staging safety limit")
                try:
                    self.outer.copy(member, staged_path, max_bytes=remaining)
                except ArchiveSizeLimitError as exc:
                    raise UnsupportedNestedArchive(
                        "Nested archives exceed temporary staging safety limit"
                    ) from exc
                if staged_path.is_symlink() or not staged_path.is_file():
                    raise UnsupportedNestedArchive(f"Nested archive is not a regular file: {member}")
                size = staged_path.stat().st_size
                staged_bytes += size
                if staged_bytes > _MAX_MIXED_NESTED_BYTES:
                    raise UnsupportedNestedArchive("Nested archives exceed temporary staging safety limit")
                if self.staging_budget is not None:
                    self.staging_budget.reserve(size)
                inner_src = _open_flat_archive(staged_path)
                self._inner_sources[norm] = inner_src
                prefix = str(PurePosixPath(norm).with_suffix(""))
                for inner_member in inner_src.names():
                    inorm = inner_member.replace("\\", "/").lstrip("/")
                    if not inorm or inorm.endswith("/") or ".." in PurePosixPath(inorm).parts:
                        continue
                    if _is_nested_archive_member(inorm):
                        raise UnsupportedNestedArchive(
                            f"Unsupported nested archive depth > 2: {norm} -> {inorm}"
                        )
                    virtual = f"{prefix}/{inorm}"
                    self._index[virtual] = ("inner", norm, inner_member)
        except Exception:
            self.close()
            raise

    def names(self) -> list[str]:
        self._build_index()
        return list(self._index.keys())

    def read(self, name: str) -> bytes | None:
        self._build_index()
        entry = self._index.get(name)
        if entry is None:
            return None
        kind, key, real_name = entry
        if kind == "outer":
            return self.outer.read(real_name)
        return self._inner_sources[key].read(real_name)

    def head(self, name, size):
        self._build_index()
        entry = self._index.get(name)
        if entry is None:
            return None
        kind, key, real_name = entry
        source = self.outer if kind == "outer" else self._inner_sources[key]
        return source.head(real_name, size)

    def copy(self, name: str, destination: Path, *, max_bytes: int | None = None) -> int:
        self._build_index()
        entry = self._index.get(name)
        if entry is None:
            raise KeyError(f"Member not found in mixed archive: {name}")
        kind, key, real_name = entry
        target = self.outer if kind == "outer" else self._inner_sources[key]
        if max_bytes is None:
            return target.copy(real_name, destination)
        return target.copy(real_name, destination, max_bytes=max_bytes)

    def close(self) -> None:
        for src in list(self._inner_sources.values()):
            try:
                src.close()
            except Exception:
                pass
        self._inner_sources.clear()
        try:
            self.outer.close()
        except Exception:
            pass
        if self._tmpdir is not None and self._tmpdir.exists():
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None


def _rar_source(first: Path, volumes: list[Path]) -> _Source:
    """A source for a RAR archive or split set, given its volumes in order.

    7-Zip or unar when installed (`rar_tool`); otherwise bsdtar for a single
    archive, as before. A split set with neither raises MissingArchiveTool
    naming the fix, because bsdtar would open the first volume alone and fail
    partway through the data.
    """
    tool = rar_tool()
    if tool is not None:
        return _RarToolSource(first, tool, volumes)
    if len(volumes) > 1:
        raise MissingArchiveTool(
            f"{first.name} is the first of {len(volumes)} parts of a split RAR "
            "archive. bsdtar reads one part at a time, so it cannot join them. "
            "Install 7-Zip with RAR support (the official 7zz build from "
            "https://github.com/ip7z/7zip/releases; Alpine's and Debian's 7zip "
            "packages leave RAR out) or unar (apt install unar), or use "
            "the ROMarr browser image, which ships unar.")
    tool_path = bsdtar_path()
    if tool_path is None:
        raise MissingArchiveTool(
            f"{first.name} is a .rar archive and no tool that reads RAR is "
            "installed. Install libarchive-tools (bsdtar), 7-Zip with RAR "
            "support, or unar, or use the official ROMarr image.")
    return _BsdtarSource(first, tool_path)


def _check_scoped_rar_volumes(member_paths: list[Path]) -> None:
    """Keep external RAR readers from discovering unreported adjacent volumes."""
    allowed = set(member_paths)
    families = {}
    for member in member_paths:
        key = _rar_volume_key(member)
        if key is None:
            continue
        family, number = key
        if family[0] == "num" and (number != 1 or not _rar_signature(member)):
            continue
        families.setdefault(member.parent, set()).add(family)
    for folder, recognized in families.items():
        for entry in folder.iterdir():
            key = _rar_volume_key(entry)
            if entry not in allowed and key is not None and key[0] in recognized:
                raise ValueError(f"RAR volume is outside the reported download: {entry.name}")


def _source_for(download: Path, platform: Platform | None = None, *,
                staging_budget: StagingBudget | None = None,
                member_paths: list[Path] | None = None) -> _Source:
    """Choose an archive, directory, or plain-file source for this platform."""
    if member_paths is not None:
        _check_scoped_rar_volumes(member_paths)
    # When the download is a directory whose only non-hidden file is an archive,
    # unwrap it so the import looks inside the selected archive (#115).
    if download.is_dir():
        entries = (download.iterdir() if member_paths is None else
                   {download / member.relative_to(download).parts[0] for member in member_paths})
        non_hidden = [p for p in entries if not p.name.startswith(".")]
        if len(non_hidden) == 1 and non_hidden[0].is_file():
            single_file = non_hidden[0]
            if not single_file.resolve().is_relative_to(download.resolve()):
                raise ValueError(f"source escapes download directory: {single_file}")
            if is_archive_name(single_file.name):
                return _source_for(single_file, platform, staging_budget=staging_budget)

    # For MAME, FBNeo and DOSBox the archive IS the ROM: the core opens it and
    # expects its internal layout. Looking inside would pick one chip dump out
    # of a romset and import that, which succeeds and leaves an entry no core
    # can load. Treat it as a plain file.
    if (platform is not None and platform.archive_is_the_rom
            and download.is_file() and not is_tar_name(download.name)):
        return _PathSource(download)

    if download.is_dir():
        if (platform is None or (not platform.archive_is_the_rom
                                 and platform.media != "digital")):
            return _DirectorySource(download, member_paths, platform=platform)
        # Digital (PC) and archive-as-ROM (Arcade/DOS/Vita) downloads from Usenet
        # or scene releases frequently arrive as directories of bundled/split
        # archives (.rar/.r00/.7z.001/.zip.001 + .par2/.nfo) with no bare ROM yet.
        dir_files = _walk_files_within(download, member_paths)
        has_direct_rom = any(
            any(p.name.lower().endswith(ext) for ext in platform.extensions)
            for p in dir_files
        )
        if not has_direct_rom and dir_files:
            rar_groups, _ = rar_sets(dir_files)
            split_groups, _ = split_archive_sets(dir_files)
            has_bundle = bool(rar_groups or split_groups) or (
                platform.media == "digital" and any(is_archive_name(p.name) for p in dir_files)
            )
            if has_bundle:
                return _DirectorySource(download, member_paths, platform=platform)

    if download.is_file() and is_tar_name(download.name):
        return TarSource(download)
    suffix = download.suffix.lower()
    if download.is_file() and suffix in _STDLIB_ARCHIVES:
        # ZipFile allocates ZipInfo entries during construction. Apply the
        # bounded outer-ZIP metadata preflight before classifying its contents;
        # nested indexes reapply the stricter per-tree cap when opened.
        check_zip_central_directory(download, max_members=MAX_OUTER_ZIP_MEMBERS)
        with zipfile.ZipFile(download) as archive:
            # Flat ZIPs retain their existing reader, including streaming
            # verification. Only ZIPs containing another ZIP need an index.
            non_dirs = [info.filename.lower() for info in archive.infolist() if not info.is_dir()]
            nested_zip = any(name.endswith(".zip") for name in non_dirs)
            nested_mixed = any(name.endswith((".7z", ".rar")) for name in non_dirs)
        # A nested ZIP may be a required Windows installer payload. Keep it
        # intact, rather than silently converting its contents into unrelated
        # files. Cartridge and disc platforms still inspect nested ZIP layers.
        if (platform is None or platform.media != "digital"):
            if nested_mixed:
                return _MixedNestedArchiveSource(_ZipSource(download), staging_budget=staging_budget)
            if nested_zip:
                return _NestedZipSource(download, staging_budget=staging_budget)
        return _ZipSource(download)
    key = _rar_volume_key(download) if download.is_file() else None
    if key and key[0][0] == "num" and key[1] == 1:
        volumes, kind = _companion_volumes_for(download, member_paths)
        if kind == "rar":
            src = _rar_source(download, volumes)
            return _maybe_wrap_mixed_nested(src, platform, staging_budget=staging_budget)
        if kind == "split":
            src = _split_archive_source(download, volumes)
            return _maybe_wrap_mixed_nested(src, platform, staging_budget=staging_budget)
    if download.is_file() and suffix == ".rar" and rar_tool() is not None:
        src = _RarToolSource(download, rar_tool())
        return _maybe_wrap_mixed_nested(src, platform, staging_budget=staging_budget)
    if download.is_file() and is_archive_name(download.name):
        tool = bsdtar_path()
        if tool is None:
            raise MissingArchiveTool(
                f"{download.name} is a {suffix} archive and bsdtar is not "
                "installed, so its contents cannot be read. Install "
                "libarchive-tools (Debian/Alpine) or use the official ROMarr "
                "image, which ships it.")
        src = _BsdtarSource(download, tool)
        return _maybe_wrap_mixed_nested(src, platform, staging_budget=staging_budget)
    return _PathSource(download, member_paths)


def _maybe_wrap_mixed_nested(
    source: _Source, platform: Platform | None, *, staging_budget: StagingBudget | None = None
) -> _Source:
    """Wrap an archive source in _MixedNestedArchiveSource when it contains nested archives (#382)."""
    if platform is not None and (platform.media == "digital" or platform.archive_is_the_rom):
        return source
    try:
        names = source.names()
    except Exception:
        return source
    if any(_is_nested_archive_member(name) for name in names):
        return _MixedNestedArchiveSource(source, staging_budget=staging_budget)
    return source


def open_archive(first: Path, volumes: list[Path] | None = None) -> _Source:
    """A reader for one archive file, or for a split RAR/7z/ZIP set given its volumes.

    One layer only: a zip is read as the zip it is, never unwrapped into the
    zips inside it, because the batch decompressor writes out what an archive
    holds rather than choosing ROMs from it. Split sets go to 7-Zip, unar, or
    `_SplitZipSource`; a single archive is opened exactly as the importer opens
    it (`_source_for`).
    """
    if volumes and len(volumes) > 1:
        if _rar_signature(first) or first.suffix.lower() == ".rar":
            return _rar_source(first, list(volumes))
        return _split_archive_source(first, list(volumes))
    if first.suffix.lower() in _STDLIB_ARCHIVES:
        check_zip_central_directory(first, max_members=MAX_OUTER_ZIP_MEMBERS)
        return _ZipSource(first)
    return _source_for(first)


def list_candidates(download: Path) -> list[str]:
    """Every file a completed download offers, looking inside an archive if needed."""
    source = _source_for(download)
    try:
        return source.names()
    finally:
        source.close()


def verify_set(source, members, dats) -> Match:
    """What a DAT says about the files that are about to be imported.

    Verified means **every** member matched. Redump lists each track of a disc
    as its own `<rom>`, so a cue with a good checksum beside a corrupt track
    is not a good import -- and reporting the set on the strength of its first
    member is how that would be missed.

    Read from the source rather than the destination on purpose: it is the
    same bytes, and doing it here means a refusal can happen before anything
    is written.
    """
    if dats is None:
        return Match(UNKNOWN)
    verdicts = []
    for member in members:
        suffix = Path(member.replace("\\", "/")).suffix
        try:
            variants = source.hash_variants(member, suffix)
        except Exception:
            return Match(UNKNOWN, detail=f"could not read {member!r} to verify")
        if not variants:
            return Match(UNKNOWN, detail=f"could not read {member!r} to verify")
        match, _ = lookup_hash_variants(dats, variants)
        verdicts.append(match)

    if not verdicts:
        return Match(UNKNOWN)
    bad = next((v for v in verdicts if v.status == BAD_DUMP), None)
    if bad is not None:
        return bad
    if all(v.status == VERIFIED for v in verdicts):
        # Every member matched; name the game they all belong to.
        return verdicts[0]
    return Match(UNKNOWN)


#: The two directory layouts RomM understands, and every folder-based
#: frontend after it. Named for what RomM calls them in its own docs so an
#: operator can match this to the setting they already know.
#:
#:   flat  -- <root>/<platform>/<rom>            (RomM "Structure A")
#:   nested -- <root>/<platform>/roms/<rom>      (RomM "Structure B")
#:
#: A translation, when the policy keeps it beside the original, goes one
#: level deeper in a folder RomM treats as a variant rather than a second
#: game. That subfolder is the same in both layouts.
TRANSLATION_SUBDIR = "Translations"


def _custom_platform_folder(slug: str, platform_folders) -> str | None:
    """Resolve an operator's custom folder name for `slug`, if configured.

    Accepts either a dict (`{"win": "Windows", "ps2": "PlayStation 2"}`) or a
    list of `{"platform": ..., "folder": ...}` rows. Keys are normalised via
    `resolve()` so `"pc"`, `"windows"`, and `"win"` all map to the `win` slug.
    Rejects path separators and traversal segments so a folder override stays a
    single directory name under `library_root`.
    """
    if not platform_folders:
        return None
    target_plat = resolve(slug)
    canonical = target_plat.slug if target_plat is not None else str(slug or "").strip().lower()
    raw_map: dict[str, str] = {}
    if isinstance(platform_folders, dict):
        items = list(platform_folders.items())
    elif isinstance(platform_folders, list):
        items = [
            (row.get("platform") or row.get("slug") or "",
             row.get("folder") or row.get("name") or "")
            for row in platform_folders if isinstance(row, dict)
        ]
    else:
        return None
    for k, v in items:
        key_str = str(k or "").strip()
        val_str = str(v or "").strip()
        if not key_str or not val_str:
            continue
        if "/" in val_str or "\\" in val_str or val_str in (".", ".."):
            continue
        resolved = resolve(key_str)
        norm_key = resolved.slug if resolved is not None else key_str.lower()
        raw_map[norm_key] = val_str
        raw_map[key_str.lower()] = val_str
    return raw_map.get(canonical) or raw_map.get(str(slug or "").strip().lower())


def _digital_set_name(download: Path) -> str:
    """Folder name for a multi-file digital (PC) import.

    `Path.stem` strips the last dot-separated segment even on directories, so a
    scene or repack folder like `Call.of.Duty.Modern.Warfare.4.[DODI.Repack]`
    was truncated to `Call.of.Duty.Modern.Warfare.4.[DODI`. Only strip the
    suffix when `download` is an archive file.
    """
    if download.is_file() and is_archive_name(download.name):
        for extension in sorted(ARCHIVE_SUFFIXES, key=len, reverse=True):
            if download.name.lower().endswith(extension):
                return download.name[:-len(extension)]
    return download.name


def package_routes(source, sets, platform, target_dir: Path, title: str,
                   roles: dict[str, str] | None = None) -> dict[str, str] | None:
    """Game-folder destinations for one download's game packages, or None.

    Each package's role (base, update, DLC) comes from the best evidence the
    platform has (a PS4 header, the title ID inside a Switch package or in a
    Switch, 3DS or Wii U name) and from its
    name otherwise; `game_packages` then picks
    `<Title>/`, `<Title>/update/` or `<Title>/dlc/`. None keeps the flat
    destination: not a package platform, a multi-file set, more than one base,
    or a link anywhere between the platform folder and the game folder.
    `roles` holds the roles a person chose in review, which win.
    """
    if platform.slug not in game_packages.PACKAGE_PLATFORMS or not sets:
        return None
    if any(group.is_multi_file for group in sets):
        return None
    packages = []
    for group in sets:
        header = game_packages.header_of(source, platform.slug, group.primary)
        role, family = game_packages.describe_package(group.primary, platform.slug, header)
        inside = package_facts.of_member(source, group.primary, platform.slug)
        role, family = inside.role or role, inside.family or family
        role = (roles or {}).get(group.primary) or role
        if role == "additional-game":
            role = game_packages.BASE   # a second game: never grouped with the first
        if role not in game_packages.PARTS:
            return None
        packages.append((group.primary, role, family))
    routes = game_packages.plan_game_folder(packages, target_dir, title, platform.slug,
                                            platform.extensions)
    if routes is None:
        return None
    if not all(is_real_directory_chain(target_dir, target_dir / relative)
               for relative in set(routes.values())):
        return None
    return routes


def package_title(download: Path, game_title: str = "") -> str:
    """The game-folder title: the request's own name, else the download's."""
    if game_title.strip():
        return game_title
    name = _digital_set_name(download)
    # A lone package file names its game without the extension.
    return download.stem if download.is_file() and name == download.name else name


def platform_dir(library_root: Path, platform: "Platform | str", *,
                 layout: str = "flat", translation: bool = False,
                 platform_folders=None) -> Path:
    """Where a ROM for this platform is filed, under the chosen layout."""
    slug = getattr(platform, "slug", platform)
    folder = _custom_platform_folder(slug, platform_folders) or romm_fs_slug(slug)
    base = library_root / folder
    if str(layout).lower() in ("nested", "romm_b", "b"):
        base = base / "roms"
    if translation:
        base = base / TRANSLATION_SUBDIR
    return base


#: Names a network or FUSE filesystem gives a file that was unlinked while a
#: server still holds it open: NFS "silly rename" (`.nfsXXXX`), Unraid's shfs
#: and other FUSE layers (`.fuse_hidden*`), Samba (`.smbdelete*`). They vanish
#: on their own once the server lets go (#547).
RELEASING_PREFIXES = (".nfs", ".fuse_hidden", ".smbdelete")


def only_releasing_files(folder: Path) -> bool:
    """Whether `folder` holds something, and all of it is files the
    filesystem is still releasing. An empty folder does not count: that is an
    interrupted import, not a finished one."""
    try:
        names = [entry.name for entry in os.scandir(folder)]
    except OSError:
        return False
    return bool(names) and all(name.startswith(RELEASING_PREFIXES) for name in names)


def remove_staging(folder: Path, *, attempts: int = 5, delay: float = 0.2) -> bool:
    """Remove an import's staging folder without ever raising.

    Cleanup happens after the ROM is published, so a failure here must not
    turn a good import into a failed one (#547). On NFS or an Unraid user
    share the staged copy can linger for a moment under a hidden name after
    the hardlink publishes it; a few short retries usually outlast that.
    Returns whether the folder is gone.
    """
    folder = Path(folder)
    for attempt in range(max(1, attempts)):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return True
        if attempt + 1 < attempts:
            time.sleep(delay)
    if only_releasing_files(folder):
        log.warning("import staging folder %s still holds a file the filesystem is "
                    "releasing; the import succeeded and the folder can be removed later",
                    folder)
    else:
        log.warning("could not remove import staging folder %s", folder)
    return False


@contextlib.contextmanager
def staging_dir(target_dir: Path):
    """A private `.romarr-import-*` folder in `target_dir`, removed on exit.

    Like `tempfile.TemporaryDirectory`, except that a cleanup failure is
    logged rather than raised, so it cannot be mistaken for a failed import.
    """
    path = tempfile.mkdtemp(prefix=".romarr-import-", dir=target_dir)
    try:
        yield path
    finally:
        remove_staging(Path(path))


# Filesystems where a hard link plus unlink of the staged name misbehaves.
# Unraid's FUSE user shares (shfs) keep the unlinked name as `.fuse_hidden*`
# and can change the file id NFS clients hold, so every client of the share
# gets "Stale file handle"; NFS clients silly-rename it to `.nfsXXXX` (#547).
_NETWORK_FS = ("nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse", "9p", "ceph", "glusterfs")
def _unescape_mount(field: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def network_filesystem(path: Path) -> bool:
    """Whether `path` lives on an NFS, SMB or FUSE mount (Linux mountinfo)."""
    try:
        text = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    target = os.path.realpath(path)
    best, fstype = "", ""
    for line in text.splitlines():
        left, sep, right = line.partition(" - ")
        fields = left.split()
        if not sep or len(fields) < 5 or not right.split():
            continue
        point = _unescape_mount(fields[4])
        inside = target == point or target.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best):
            best, fstype = point, right.split()[0].lower()
    return fstype.startswith(_NETWORK_FS)


def _claim_and_replace(staged: Path, destination: Path) -> None:
    """No-clobber publish by renaming, for filesystems where links misbehave.

    Creating the destination exclusively claims the name atomically (O_EXCL
    holds on NFSv3+ and FUSE), and the rename then replaces only that empty
    claim. Nothing is unlinked while open, so no hidden file is left behind.
    """
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        claimed = os.fstat(fd)
    finally:
        os.close(fd)
    try:
        os.replace(staged, destination)
    except OSError:
        with contextlib.suppress(OSError):
            current = os.stat(destination, follow_symlinks=False)
            if (current.st_ino, current.st_dev, current.st_size) == (
                    claimed.st_ino, claimed.st_dev, 0):
                os.unlink(destination)
        raise


def publish_staged(staged: Path, destination: Path, overwrite: bool) -> None:
    """Publish complete bytes; link gives atomic no-clobber on a shared filesystem."""
    if overwrite:
        os.replace(staged, destination)
    elif os.name != "nt" and network_filesystem(destination.parent):
        _claim_and_replace(staged, destination)
    else:
        try:
            os.link(staged, destination)
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS):
                raise
            if os.name == "nt":
                # Windows rename refuses an existing destination atomically.
                os.rename(staged, destination)
                return
            # Some library filesystems cannot hardlink even within one mount.
            # Linux provides the same no-clobber guarantee without a hardlink.
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            rename = getattr(libc, "renameat2", None)
            if rename is None:
                raise exc
            if rename(-100, os.fsencode(staged), -100, os.fsencode(destination), 1) != 0:
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error), str(destination))


#: How the reason starts when a file is where an import would write.
ALREADY_THERE = "already in the library"


def _existing_destination(destination: Path) -> str:
    if destination.is_file() and destination.stat().st_size == 0:
        return "existing zero-byte destination needs inspection; refusing to overwrite"
    return f"{ALREADY_THERE}; reconcile existing files before retrying"


_MULTIPART_TAG_RE = re.compile(
    r"(?:\s*\(\s*(?P<kind1>side|disk|disc|tape|part|vol(?:ume)?)\s+(?P<num1>\d{1,2}|[a-d])(?:\s+of\s+(?:\d{1,2}|[a-d]))?\s*\)"
    r"|\s*[-_]\s*(?P<kind2>side|disk|disc|tape)\s+(?P<num2>\d{1,2}|[a-d])\b)",
    re.IGNORECASE,
)


def is_multipart_game_names(names) -> bool:
    """True when `names` are distinct sides, disks, discs or tapes of one game.

    Requires matching parent folders, base stems and extensions, and distinct
    canonical part identifiers (e.g. `(Disk 1)` vs `(Disk 2)`, not `(Disk 1)`
    vs `(Disk 01)` or arbitrary words like `- Side Story`).
    """
    items = [str(n) for n in (names or ())]
    if len(items) < 2:
        return False
    keys = set()
    tags = set()
    for raw in items:
        norm = raw.replace("\\", "/")
        parent_path = Path(norm).parent
        leaf = Path(norm).name
        ext = Path(leaf).suffix.lower()
        stem = Path(leaf).stem
        matches = list(_MULTIPART_TAG_RE.finditer(stem))
        if not matches:
            return False
        base = " ".join(_MULTIPART_TAG_RE.sub(" ", stem).split()).casefold()
        if not base:
            return False
        # `_DirectorySource` prefixes members from per-disk archives with
        # `<archive>.zip/<member>`. Strip an archive parent whose own base
        # matches `base` so separate per-disk archives still group together,
        # while distinct region folders like `USA/` vs `Japan/` stay separate.
        if parent_path.suffix.lower() in (".zip", ".7z", ".rar"):
            parent_base = " ".join(_MULTIPART_TAG_RE.sub(" ", parent_path.stem).split()).casefold()
            if parent_base == base:
                parent_path = parent_path.parent
        parent = parent_path.as_posix().casefold()
        canonical_parts = []
        for match in matches:
            kind = (match.group("kind1") or match.group("kind2") or "").lower()
            if kind == "disc":
                kind = "disk"
            elif kind == "volume":
                kind = "vol"
            num = (match.group("num1") or match.group("num2") or "").lower()
            if num.isdigit():
                num = str(int(num))
            canonical_parts.append((kind, num))
        keys.add((parent, base, ext))
        tags.add(tuple(sorted(canonical_parts)))
    return len(keys) == 1 and len(tags) == len(items)


def _converted_duplicate(converted: Path, hash_index, published: dict, roots) -> "str | ImportResult":
    """A converted image's SHA-1, or the refusal when the library already holds those bytes.

    The set it was made from skipped the duplicate check, which reads one
    file; the image that is filed is checked as a delivered one would be,
    and its SHA-1 goes into the index the same way. "" without an index.
    """
    if hash_index is None:
        return ""
    with converted.open("rb") as image:
        sha1 = stream_sha1(image)
    reason = duplicate_reason(hash_index, sha1, roots, suffix=converted.suffix, published=published)
    return ImportResult(False, None, reason) if reason else sha1


def _publish_converted_set(converted: Path, staged_dir: Path, destination: Path,
                           overwrite: bool, staged_check) -> tuple[Path, bool, bool]:
    """Publish the one file a staged conversion made from a set: (its path, published, replaced).

    It is not published when a file already has its name (and `overwrite` is
    off); `replaced` says an existing file was overwritten, so a rollback of
    the import must not delete it as new.

    The file must be a regular file inside the set's staging folder. It is
    checked again by `staged_check`, which judges the bytes being published,
    and lands as `<set name><suffix>` beside where the set folder would go.
    """
    if converted.is_symlink() or not converted.is_file():
        raise ValueError("the converted file is not a regular file")
    if not converted.resolve(strict=True).is_relative_to(staged_dir.resolve(strict=True)):
        raise ValueError("the converted file is outside the staging folder")
    final = destination.with_name(destination.name + converted.suffix.lower())
    if not is_safe_name(final.name, destination.parent):
        raise ValueError(f"unsafe destination name: {final.name!r}")
    if staged_check is not None and staged_check(converted):
        raise ValueError("the staged check cannot rename a converted file")
    existed = final.exists() or final.is_symlink()
    if existed and (not overwrite or final.stat().st_size == 0):
        return final, False, False
    publish_staged(converted, final, overwrite)
    return final, True, existed


def import_rom(download: Path, platform: Platform, library_root: Path, *,
               overwrite: bool = False, dats=None,
               require_verified: bool = False,
               layout: str = "flat", translation: bool = False,
               rename: bool = False,
               platform_folders=None, prefer_hardlinks: bool = False, selected_primaries=None, bundle_routes=None,
               requested_game: str | None = None, catalog_platforms=None,
               hash_index=None, duplicate_roots=(),
               switch_extras: bool = False,
               member_paths: list[Path] | None = None,
               package_folders: bool = False, game_title: str = "",
               package_roles: dict[str, str] | None = None,
               disc_client=None, staged_scan=None, staged_check=None,
               staged_convert=None) -> list[ImportResult]:
    """Place every ROM from a finished download into the library.

    A cartridge zip may hold several games (a 3-in-1 collection, a bundle)
    and every one is imported.  A disc lands as a directory holding every
    file of the set, which is the layout the live library already uses for
    multi-track rips.

    `layout` picks the directory shape (see `platform_dir`); `translation`
    files the set in the platform's Translations subfolder, for the
    keep-both case where a T-En patch sits beside the original dump.
    The rename option uses verified DAT names for single-file ROMs, retaining
    the physical extension. Multi-file members keep their reference names.
    `switch_extras` files a Switch update or DLC inside its game's folder
    when that game already has one (see switch_attach).
    `package_folders` files a game's base, update and DLC packages as one
    game folder named `game_title`,
    with `update/` and `dlc/` inside it, the layout RomM reads (see
    `package_routes`). `package_roles` carries roles chosen in review.
    `staged_scan`, when given, is called with each extracted file or set
    folder before it is published and raises `ValueError` to refuse it; it is
    skipped for loose files, whose bytes were already scanned as downloaded.
    `staged_check`, when given, is called with every staged ROM file or set
    folder, loose or extracted, just before it is published, and raises
    `ValueError` to refuse it. It judges what the bytes are, not whether they
    are safe, so it runs for loose files too. For a single file it may rewrite
    the staged bytes and return a new file name (same suffix) to publish them
    under, as a patched base is; otherwise it returns None.
    `staged_convert`, when given, is called with a staged set folder and the
    library path the set would take, after `staged_check` passes it, or with
    the staging folder of a single file and the path it would take without
    its suffix. It may return one regular file it wrote inside that folder (a
    CHD made from a cue/bin or an ISO). The import then publishes that file
    alone, named for the set or the file with the new file's suffix, beside
    where the set would have gone, once `staged_check` passes the file too.
    None publishes what was delivered.
    """
    if not download.exists():
        msg = (
            f"download path does not exist in this container: {download}. "
            "Mount the download client's completed directory at that exact "
            "path, or add a remote path mapping under Settings -> Media "
            "Management.")
        return [ImportResult(False, None, msg)]

    try:
        source = _source_for(download, platform, member_paths=member_paths)
        if isinstance(source, _PathSource):
            # A request-gated import must copy into private staging; a hardlink
            # would let another process mutate already-verified staged bytes.
            # A staged check reads the bytes it approves and may rewrite them
            # (a patched base), which must never reach the download's inode.
            source.prefer_hardlinks = prefer_hardlinks and requested_game is None and staged_check is None
        candidates = source.names()
        chosen_sets = source.rom_sets(platform)
    except (MissingArchiveTool, OSError, ValueError, zipfile.BadZipFile, RuntimeError, subprocess.SubprocessError) as exc:
        if "source" in locals():
            source.close()
        return [ImportResult(False, None, f"source inspection failed: {exc}")]
    except BaseException:
        # Preserve unexpected errors and cancellation, without leaking staged ZIPs.
        if "source" in locals():
            source.close()
        raise

    try:
        return _import_rom_from_source(
            source, candidates, chosen_sets, download, platform, library_root,
            overwrite=overwrite, dats=dats, require_verified=require_verified,
            layout=layout, translation=translation, rename=rename,
            platform_folders=platform_folders, prefer_hardlinks=prefer_hardlinks,
            selected_primaries=selected_primaries, bundle_routes=bundle_routes,
            requested_game=requested_game, catalog_platforms=catalog_platforms,
            hash_index=hash_index, duplicate_roots=duplicate_roots,
            switch_extras=switch_extras, package_folders=package_folders,
            game_title=game_title, package_roles=package_roles, disc_client=disc_client,
            staged_scan=staged_scan, staged_check=staged_check,
            staged_convert=staged_convert)
    finally:
        source.close()


def _came_from_archive(source: _Source, names) -> bool:
    """Whether any of these members was unpacked rather than copied as is.

    A loose file is published byte for byte, so the download scan has already
    judged exactly those bytes; only unpacked members need a second scan.
    """
    if type(source) is _PathSource:  # noqa: E721 - subclasses can unpack archives
        return False
    if isinstance(source, _DirectorySource):
        return any(source.members.get(name, (source,))[0] is not source for name in names)
    return True


def _import_rom_from_source(source, candidates, chosen_sets, download, platform,
                            library_root, *, overwrite=False, dats=None,
                            require_verified=False, layout="flat",
                            translation=False, rename=False,
                            platform_folders=None, prefer_hardlinks=False,
                            selected_primaries=None, bundle_routes=None,
                            requested_game=None, catalog_platforms=None,
                            hash_index=None, duplicate_roots=(),
                            switch_extras=False, package_folders=False, game_title="",
                            package_roles=None, disc_client=None, staged_scan=None,
                            staged_check=None, staged_convert=None):
    """Finish import while the validated source and its scratch ZIPs remain open."""
    if selected_primaries is not None:
        selected = set(selected_primaries)
        available = {group.primary for group in chosen_sets}
        if not selected or not selected <= available:
            return [ImportResult(False, None, "selected import members changed; review the bundle again")]
        chosen_sets = [group for group in chosen_sets if group.primary in selected]
    if not chosen_sets:
        return [ImportResult(
            False, None,
            f"no {platform.name} ROM among {len(candidates)} file(s)",
            # A file whose contents are not known does not blame the release.
            no_rom=bool(candidates) and not any(
                _unread_name(str(name), unpacked=_came_from_archive(source, (name,)))
                for name in candidates))]

    # Optional request-aware gate: deliberately NOT activated by scheduled
    # imports until app.py binds it to a durable queue/source identity. Manual
    # and legacy import callers retain their existing behavior by default.
    # A held/rejected result returns before any destination is created.
    assessment = None
    if requested_game is not None:
        if overwrite:
            return [ImportResult(False, None, "request identity REVIEW_REQUIRED: overwrites need separate review")]
        if any(group.is_multi_file for group in chosen_sets):
            return [ImportResult(False, None, "request identity REVIEW_REQUIRED: multi-file publication needs atomic staging")]
        from .request_evidence import evaluate_source_request

        assessment = evaluate_source_request(
            source, chosen_sets, dats, requested_game, platform.slug,
            catalog_platforms=catalog_platforms,
        )
        if assessment.decision.action != "import":
            decision = assessment.decision
            return [ImportResult(
                False, None, f"request identity {decision.code}: {decision.message}")]

    results: list[ImportResult] = []
    published_hashes = {}
    planned = []
    attached: dict[Path, Path] = {}
    scans: dict = {}
    folder_routes = None
    if package_folders and bundle_routes is None:
        folder_routes = package_routes(
            source, chosen_sets, platform,
            platform_dir(library_root, platform, layout=layout, translation=translation,
                         platform_folders=platform_folders),
            package_title(download, game_title), roles=package_roles)
    destinations = {}
    file_destinations = {}
    destination_parents = {}
    for chosen in chosen_sets:
        try:
            # Preserve the exact catalog/game selected by request assessment.
            # Legacy imports retain their historic first-match DAT behavior.
            verdict = (assessment.verification if assessment is not None
                       else verify_set(source, chosen.members, dats))
            if (assessment is None and verdict.status != VERIFIED and not chosen.is_multi_file
                    and isinstance(source, _PathSource)):
                from .compressatorium import DOLPHIN_CONTAINERS, DOLPHIN_PLATFORMS, verify_dolphin_image
                if (platform.slug in DOLPHIN_PLATFORMS
                        and Path(chosen.primary).suffix.lower() in DOLPHIN_CONTAINERS):
                    disc_path = source.path if source.path.is_file() else source.path / chosen.primary
                    verdict = verify_dolphin_image(disc_path, dats, disc_client) or verdict
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, subprocess.SubprocessError,
                EOFError, zlib.error) as exc:
            results.append(ImportResult(False, None, f"verification failed: {exc}",
                                        damaged=archive_damaged(exc)))
            continue
        if require_verified and verdict.status != VERIFIED:
            results.append(ImportResult(
                False, None,
                f"refused: {verdict.detail or verdict}",
                verification=verdict))
            continue

        if hash_index is not None and len(hash_index) and not chosen.is_multi_file:
            try:
                hashes = source.hash(chosen.primary, suffix="")
                reason = duplicate_reason(hash_index, (hashes or {}).get("sha1", ""),
                                          duplicate_roots or (library_root,),
                                          suffix=Path(chosen.primary).suffix, published=published_hashes)
            except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, subprocess.SubprocessError,
                    EOFError, zlib.error) as exc:
                results.append(ImportResult(False, None, f"duplicate check failed: {exc}", verification=verdict,
                                            damaged=archive_damaged(exc)))
                continue
            if reason:
                results.append(ImportResult(False, None, reason, verification=verdict))
                continue

        target_dir = platform_dir(library_root, platform,
                                  layout=layout, translation=translation,
                                  platform_folders=platform_folders)

        if chosen.is_multi_file:
            try:
                name = multi_file_set_name(chosen, download, platform, chosen_sets)
            except ValueError as exc:
                return [ImportResult(False, None, str(exc))]
            destination = target_dir / name
            if chosen.layout_root is not None and not is_real_directory_chain(target_dir, destination):
                return [ImportResult(False, None, "unsafe layout destination")]
        else:
            destination = target_dir / _import_name(chosen.primary, verdict, rename=rename)
            if bundle_routes is not None:
                relative = Path(bundle_routes.get(chosen.primary, ""))
                if (not str(relative) or str(relative) == "." or relative.is_absolute()
                        or ".." in relative.parts
                        or not (target_dir / relative).resolve().is_relative_to(target_dir.resolve())):
                    results.append(ImportResult(False, None, "invalid reviewed destination; review the bundle again"))
                    continue
                destination = target_dir / relative
            elif folder_routes is not None:
                # A reviewed import keeps the name the person confirmed; a DAT
                # rename would write somewhere the review never showed.
                name = (game_packages.real_name(Path(chosen.primary).name) if package_roles
                        else destination.name)
                destination = target_dir / folder_routes[chosen.primary] / name
                attached[destination] = target_dir
            # Libraries without RomM game folders still attach Switch extras
            # to a game folder that already exists.
            elif switch_extras and platform.slug in ATTACH_PLATFORMS:
                attach = switch_attach_dir(
                    Path(chosen.primary).name, target_dir,
                    package_facts.of_member(source, chosen.primary, platform.slug).title_id, scans)
                if attach is not None:
                    destination = attach / destination.name
                    attached[destination] = target_dir
            elif platform.archive_is_the_rom and Path(chosen.primary).suffix.lower() == ".chd":
                # MAME and RomM require arcade CHDs inside a folder named after their
                # set beside `<set>.zip` (e.g. `arcade/area51/area51.chd`).
                primary_path = Path(chosen.primary.replace("\\", "/"))
                set_folder = ""
                if len(primary_path.parts) >= 2 and primary_path.parent.name not in ("", ".", ".."):
                    set_folder = primary_path.parent.name
                else:
                    src_dir = download.parent if download.is_file() else download
                    cand = src_dir.name
                    if cand and cand not in (".", "..") and (
                        (src_dir / f"{cand}.zip").exists()
                        or (target_dir / f"{cand}.zip").exists()
                    ):
                        set_folder = cand
                if set_folder:
                    destination = target_dir / set_folder / destination.name
        destination_keys = {Path(str(destination).casefold())}
        if not chosen.is_multi_file and bundle_routes is not None:
            destination_keys.add(Path(str(destination.parent.resolve() / destination.name).casefold()))
        for key in destination_keys:
            if key in destinations:
                return [ImportResult(False, destination,
                                     f"selected ROMs map to the same destination: {destinations[key]} and {chosen.primary}; select one or give the sources distinct names")]
            conflict = destination_parents.get(key) if not chosen.is_multi_file else None
            for parent in key.parents:
                conflict = conflict or file_destinations.get(parent)
            if conflict is not None:
                return [ImportResult(False, destination,
                                     f"selected ROMs have conflicting destinations: {conflict} and {chosen.primary}; a file cannot also be a destination directory")]
        for key in destination_keys:
            destinations[key] = chosen.primary
            if not chosen.is_multi_file:
                file_destinations[key] = chosen.primary
            for parent in key.parents:
                destination_parents[parent] = chosen.primary
        planned.append((chosen, verdict, destination))

    is_multipart_set = len(chosen_sets) > 1 and is_multipart_game_names(
        [g.primary for g in chosen_sets]
    )
    if is_multipart_set and planned and results and any(not r.ok for r in results):
        refused = [r for r in results if not r.ok]
        summary = (
            f"refused: incomplete multi-part set ({len(planned)} of {len(chosen_sets)} "
            f"ready; {len(refused)} refused — nothing imported)"
        )
        return [*refused, ImportResult(False, None, summary)]

    newly_published_files: list[Path] = []
    newly_created_dirs: list[Path] = []
    for chosen, verdict, destination in planned:
        if isinstance(source, _PathSource):
            source.transfers = {}
        target_dir = destination.parent
        if not chosen.is_multi_file:
            if destination in attached and not is_real_directory_chain(attached[destination], target_dir):
                results.append(ImportResult(False, destination,
                                            "the game's folder changed into a link before import; nothing published"))
                continue
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                results.append(ImportResult(False, target_dir, f"destination preparation failed: {exc}"))
                continue
            name = destination.name
            if destination.exists() and (not overwrite or destination.stat().st_size == 0):
                results.append(ImportResult(False, destination, _existing_destination(destination)))
                continue
            try:
                with staging_dir(target_dir) as staging:
                    staged = Path(staging) / name
                    source.copy(chosen.primary, staged)
                    actual_size = staged.stat().st_size
                    if actual_size == 0:
                        raise ValueError("empty ROM payload")
                    if platform.slug in ("ps2", "ngc", "xbox") and actual_size < 8 * 1024 * 1024:
                        raise ValueError(f"too small to be a {platform.name} disc image ({actual_size // (1024*1024)}MB < 8MB)")
                    if assessment is not None:
                        from .request_evidence import evaluate_source_request

                        # Re-hash the copied bytes that will actually be
                        # published. The earlier source approval is invalid if
                        # another process changed the loose download meanwhile.
                        staged_evidence = evaluate_source_request(
                            _PathSource(staged), (chosen,), dats,
                            requested_game, platform.slug,
                            catalog_platforms=catalog_platforms,
                        )
                        if (staged_evidence.decision.action != "import"
                                or staged_evidence.verification != verdict):
                            raise ValueError("request identity changed during staging; nothing published")
                    imported_sha1 = ""
                    if hash_index is not None:
                        with staged.open("rb") as copied:
                            imported_sha1 = stream_sha1(copied)
                        reason = duplicate_reason(hash_index, imported_sha1,
                                                  duplicate_roots or (library_root,),
                                                  suffix=staged.suffix, published=published_hashes)
                        if reason:
                            results.append(ImportResult(False, destination, reason, verification=verdict))
                            continue
                    if staged_scan is not None and _came_from_archive(source, [chosen.primary]):
                        staged_scan(staged)
                    if staged_check is not None:
                        renamed = staged_check(staged)
                        if renamed:
                            # The check rewrote the staged bytes (a patched
                            # base): publish them under the release's own name.
                            moved = destination.with_name(str(renamed))
                            if (not is_safe_name(moved.name, target_dir) or moved.name != str(renamed)
                                    or moved.suffix.lower() != destination.suffix.lower()):
                                raise ValueError(f"unsafe destination name: {renamed!r}")
                            if moved.exists() and (not overwrite or moved.stat().st_size == 0):
                                results.append(ImportResult(False, moved, _existing_destination(moved)))
                                continue
                            destination = moved
                            # The DAT verdict described the clean base, not these bytes.
                            verdict = Match(UNKNOWN, detail="rewritten by the staged check")
                            if hash_index is not None:
                                with staged.open("rb") as copied:
                                    imported_sha1 = stream_sha1(copied)
                                reason = duplicate_reason(hash_index, imported_sha1,
                                                          duplicate_roots or (library_root,),
                                                          suffix=staged.suffix, published=published_hashes)
                                if reason:
                                    results.append(ImportResult(False, destination, reason, verification=verdict))
                                    continue
                    converted = (staged_convert(Path(staging), destination.with_suffix(""))
                                 if staged_convert is not None else None)
                    if converted is not None:
                        # A disc image that replaces a CHD is published as the
                        # CHD made from it, checked again, under the image's name.
                        # The delivered image's SHA-1 says nothing of the CHD's.
                        converted_sha1 = _converted_duplicate(Path(converted), hash_index, published_hashes,
                                                              duplicate_roots or (library_root,))
                        if isinstance(converted_sha1, ImportResult):
                            results.append(converted_sha1)
                            continue
                        final, published, replaced = _publish_converted_set(
                            Path(converted), Path(staging), destination.with_suffix(""), overwrite,
                            staged_check)
                        if not published:
                            results.append(ImportResult(False, final, _existing_destination(final)))
                            continue
                        if not replaced:
                            newly_published_files.append(final)
                        if converted_sha1:
                            from .hashes import Entry
                            published_hashes[converted_sha1] = Entry(converted_sha1, final.stem, platform.slug,
                                                                     path=str(final.absolute()))
                        log.info("imported %s as %s", chosen.primary, final)
                        results.append(ImportResult(
                            True, final, verification=Match(
                                UNKNOWN, detail="converted from the verified image by the staged conversion"),
                            sha1=converted_sha1, **_transfer_summary(source)))
                        continue
                    existed_before = destination.exists() or destination.is_symlink()
                    publish_staged(staged, destination, overwrite)
                    if not existed_before:
                        newly_published_files.append(destination)
            except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, subprocess.SubprocessError,
                    EOFError, zlib.error) as exc:
                results.append(ImportResult(False, destination, f"copy/extraction or publication failed: {exc}",
                                            damaged=archive_damaged(exc)))
                continue
            if imported_sha1:
                from .hashes import Entry
                published_hashes[imported_sha1] = Entry(imported_sha1, destination.stem,
                                                       platform.slug, path=str(destination.absolute()))
            log.info("imported %s -> %s", chosen.primary, destination)
            results.append(ImportResult(True, destination,
                                        verification=verdict, sha1=imported_sha1,
                                        **_transfer_summary(source)))
            continue

        if destination.exists() and any(destination.iterdir()) and not overwrite:
            results.append(ImportResult(False, destination, _existing_destination(destination)))
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        try:
            with staging_dir(target_dir) as staging:
                staged_dir = Path(staging)
                # Digital installers must retain their internal path layout,
                # including subdirectories with data/configuration files, and
                # so must console folder layouts (Xbox 360 GoD/XBLA/XEX),
                # relative to the set's own root. Other multi-file ROMs
                # retain their established flat layout.
                written: dict[str, str] = {}
                folded: dict[str, str] = {}
                folded_dirs: set[str] = set()
                for member in chosen.members:
                    relative = _set_member_path(member, chosen, platform)
                    path = Path(relative)
                    if (not is_safe_name(relative, staged_dir)
                            or path.is_absolute() or ".." in path.parts
                            or path.as_posix() == "."):
                        raise ValueError(f"unsafe set member: {member!r}")
                    # Normalize ./ and repeated separators BEFORE checking
                    # aliases, so different ZIP names cannot target one file.
                    # Keep the original member for source.copy() lookup.
                    normalized = path.as_posix()
                    key = normalized.casefold()
                    parents = {parent.as_posix().casefold() for parent in path.parents
                               if parent.as_posix() != "."}
                    if (key in folded or key in folded_dirs
                            or any(parent in folded for parent in parents)):
                        raise ValueError(
                            f"colliding set member paths: {folded.get(key, normalized)!r} and {member!r}")
                    folded[key] = member
                    folded_dirs.update(parents)
                    written[normalized] = member
                for name, member in written.items():
                    staged_member = staged_dir / name
                    staged_member.parent.mkdir(parents=True, exist_ok=True)
                    source.copy(member, staged_member)
                    if staged_member.stat().st_size == 0:
                        raise ValueError(f"empty set member: {member!r}")
                total_set_size = sum((staged_dir / name).stat().st_size for name in written)
                if platform.slug in ("ps2", "ngc", "xbox") and total_set_size < 8 * 1024 * 1024:
                    raise ValueError(f"too small to be a {platform.name} disc image ({total_set_size // (1024*1024)}MB < 8MB)")
                if staged_scan is not None and _came_from_archive(source, written.values()):
                    staged_scan(staged_dir)
                if staged_check is not None:
                    staged_check(staged_dir)
                converted = (staged_convert(staged_dir, destination)
                             if staged_convert is not None else None)
                if converted is not None:
                    converted_sha1 = _converted_duplicate(Path(converted), hash_index, published_hashes,
                                                          duplicate_roots or (library_root,))
                    if isinstance(converted_sha1, ImportResult):
                        results.append(converted_sha1)
                        continue
                    final, published, replaced = _publish_converted_set(
                        Path(converted), staged_dir, destination, overwrite, staged_check)
                    if not published:
                        results.append(ImportResult(False, final, _existing_destination(final)))
                        continue
                    if not replaced:
                        newly_published_files.append(final)
                    if converted_sha1:
                        from .hashes import Entry
                        published_hashes[converted_sha1] = Entry(converted_sha1, final.stem, platform.slug,
                                                                 path=str(final.absolute()))
                    log.info("imported %d files as %s", len(written), final)
                    results.append(ImportResult(
                        True, final, verification=Match(
                            UNKNOWN, detail="converted from the verified set by the staged conversion"),
                        sha1=converted_sha1, **_transfer_summary(source)))
                    continue
                dir_existed_before = destination.exists()
                destination.mkdir(parents=True, exist_ok=True)
                if not dir_existed_before:
                    newly_created_dirs.append(destination)
                dest_resolved = destination.resolve()
                resolved_targets: dict[Path, str] = {}
                resolved_ancestors: dict[Path, str] = {}
                for name in written:
                    final = destination / name
                    if not is_safe_name(name, destination):
                        raise ValueError(f"unsafe destination path: {name!r}")
                    # Detect existing file ancestors before publishing any member.
                    for parent in Path(name).parents:
                        if parent == Path("."):
                            continue
                        ancestor = destination / parent
                        if ancestor.exists() and not ancestor.is_dir():
                            raise ValueError(
                                f"destination ancestor is not a directory: {ancestor}")
                    if final.exists() and final.is_dir():
                        raise ValueError(f"destination requires a file but is a directory: {final}")
                    if final.exists() and final.stat().st_size == 0:
                        raise ValueError(f"existing zero-byte destination needs inspection: {final}")
                    # Symlinked directories may make separate member names
                    # resolve to the same file, or to a file and its child,
                    # or escape the destination directory altogether.
                    # Validate the full set before publishing any member.
                    target = final.resolve(strict=False)
                    if not target.is_relative_to(dest_resolved):
                        raise ValueError(f"unsafe destination path: {name!r}")
                    conflict = resolved_targets.get(target) or resolved_ancestors.get(target)
                    if conflict is None:
                        conflict = next((resolved_targets[parent] for parent in target.parents
                                         if parent in resolved_targets), None)
                    if conflict is not None:
                        raise ValueError(
                            f"colliding destination paths: {conflict!r} and {name!r}")
                    resolved_targets[target] = name
                    for parent in target.parents:
                        resolved_ancestors.setdefault(parent, name)
                for name in written:
                    final = destination / name
                    final.parent.mkdir(parents=True, exist_ok=True)
                    final_existed = final.exists() or final.is_symlink()
                    publish_staged(staged_dir / name, final, overwrite)
                    if not final_existed:
                        newly_published_files.append(final)
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, subprocess.SubprocessError,
                EOFError, zlib.error) as exc:
            results.append(ImportResult(False, destination, f"set copy/extraction or publication failed: {exc}; reconcile any completed members before retrying",
                                        damaged=archive_damaged(exc)))
            continue
        log.info("imported %d files -> %s", len(written), destination)
        results.append(ImportResult(True, destination, verification=verdict, **_transfer_summary(source)))

    if is_multipart_set and any(not r.ok for r in results) and (newly_published_files or newly_created_dirs):
        rolled_back = 0
        for pub in reversed(newly_published_files):
            try:
                if pub.exists() or pub.is_symlink():
                    pub.unlink()
                    rolled_back += 1
            except OSError:
                log.warning("could not roll back partial multi-part file %s", pub, exc_info=True)
        for created_dir in reversed(newly_created_dirs):
            try:
                if created_dir.is_dir() and not created_dir.is_symlink():
                    for sub in sorted(created_dir.rglob("*"), reverse=True):
                        if sub.is_dir() and not sub.is_symlink():
                            try:
                                sub.rmdir()
                            except OSError:
                                pass
                    try:
                        created_dir.rmdir()
                    except OSError:
                        pass
            except OSError:
                log.warning("could not clean up empty multi-part dir %s", created_dir, exc_info=True)
        refused = [r for r in results if not r.ok]
        summary = (
            f"refused: incomplete multi-part set (rolled back {rolled_back} published part(s))"
        )
        return [*refused, ImportResult(False, None, summary)]

    return results



def _transfer_summary(source):
    if not isinstance(source, _PathSource):
        return {"import_method": "extracted", "fallback_reason": "archive members require extraction"}
    transfers = list(source.transfers.values())
    methods = {method for method, _ in transfers}
    return {"import_method": next(iter(methods)) if len(methods) == 1 else "mixed",
            "fallback_reason": "; ".join(sorted({reason for _, reason in transfers if reason}))}


def _import_name(primary: str, verdict: Match, *, rename: bool) -> str:
    """Use a verified DAT name without changing the source format or disc refs."""
    original = game_packages.real_name(Path(primary.replace(chr(92), "/")).name)
    if not rename or verdict.status != VERIFIED or verdict.rom is None:
        return original
    canonical = str(verdict.rom.name or "")
    if (not canonical or re.search(r'[<>:"/\\|?*\x00-\x1f]', canonical)
            or canonical.endswith((" ", "."))):
        return original
    stem = Path(canonical).stem
    # Windows reserves device names even before multiple suffixes (NUL.tar.gz)
    # and recognizes superscript digits in COM/LPT device names as well.
    device = canonical.split(".", 1)[0].rstrip()
    if (not stem or stem in (".", "..")
            or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])", device)):
        return original
    # Hash normalization can equate .smc/.sfc dumps. A title change must not
    # relabel the physical format, so retain the source file extension.
    return stem + Path(original).suffix


def _set_member_path(member: str, chosen, platform) -> str:
    """Where `member` of a multi-file set lands inside the set's folder.

    Digital installers keep their full path, folder layouts keep the path
    below their `layout_root`, and everything else is flattened to its name.
    """
    normalised = member.replace("\\", "/")
    if platform.media == "digital":
        return normalised
    root = chosen.layout_root
    if root is None:
        return Path(normalised).name
    normalised = _layout_member_name(member)
    _validate_layout_path(normalised)
    root = _layout_member_name(root)
    if not root:
        return normalised
    prefix = root + "/"
    if not normalised.startswith(prefix):
        raise ValueError(f"set member outside its layout root: {member!r}")
    return normalised[len(prefix):]


_PROFILE_FOLDER = re.compile(r"[0-9a-f]{16}", re.IGNORECASE)
_TITLE_ID_FOLDER = re.compile(r"[0-9a-f]{8}", re.IGNORECASE)


def _validate_layout_path(value: str) -> None:
    """Require ordinary relative components before deriving a layout name.

    Validate the original components, not a path already collapsed by Path.
    Also refuse drive prefixes and Windows-trimmed dot/space aliases.
    """
    if any(not part or part.endswith((".", " ")) or ":" in part or "\x00" in part
           for part in value.replace("\\", "/").split("/")):
        raise ValueError("unsafe layout path")


def _layout_set_name(chosen, download: Path) -> str:
    """The folder name for a set published with its layout.

    The layout root's own name when it has one (`Halo 3/default.xex` becomes
    `Halo 3/`). Otherwise the download's, because a root at the top of the
    download -- or an Xbox profile folder such as `Content/0000000000000000`
    -- has nothing better than an ID or `default` to offer.
    """
    root = _layout_member_name(chosen.layout_root or "")
    if root:
        _validate_layout_path(root)
    name = root.rsplit("/", 1)[-1]
    if name and not _PROFILE_FOLDER.fullmatch(name):
        return name
    return _digital_set_name(download)


def _layout_set_tag(chosen) -> str:
    """What tells one layout set from a sibling with the same folder name.

    The TitleID for a content package; the package's own name for a lone
    package (two XBLA packages can share a folder); otherwise the root's
    path, which is unique within one download.
    """
    parts = _layout_member_name(chosen.primary).split("/")
    if tuple(chosen.members) == (chosen.primary,) and _XBOX360_CONTENT_ID.fullmatch(parts[-1]):
        return parts[-1].upper()
    if len(parts) >= 3 and _TITLE_ID_FOLDER.fullmatch(parts[-3]):
        return parts[-3].upper()
    return _layout_member_name(chosen.layout_root or "").replace("/", " - ") or _set_name(chosen.primary)


def multi_file_set_name(chosen, download: Path, platform, siblings=()) -> str:
    """The folder a multi-file set is published as, for import and preview.

    One function for both, so a preview always shows the folder the import
    will write. `siblings` are the other sets imported with this one: two
    layout sets that would share a name (two TitleIDs at the top of one
    download) each get their TitleID added instead of colliding.
    """
    if platform.media == "digital":
        return _digital_set_name(download)
    if chosen.layout_root is None:
        return _set_name(chosen.primary)
    name = _layout_set_name(chosen, download)
    if any(other is not chosen and other.layout_root is not None
           and _layout_set_name(other, download).casefold() == name.casefold()
           for other in siblings):
        name = f"{name} [{_layout_set_tag(chosen)}]"
    _validate_layout_path(name)
    if "/" in name or "\\" in name:
        raise ValueError("unsafe layout folder name")
    return name


def _set_name(primary: str) -> str:
    """The directory name a multi-file game gets.

    The primary's stem, because that is the name the sheet carries and the one
    a person recognises. `102 Dalmatians ….gdi` and its five `trackNN.bin`
    files become `102 Dalmatians …/`.
    """
    return Path(primary.replace("\\", "/")).stem


def map_remote_path(path, mappings):
    """Translate a download client's path into one this process can open.

    The client reports paths in ITS filesystem. When it runs in a different
    container the same file has a different path here -- or the volume is not
    mounted at all, which is a mount problem a mapping cannot paper over, and
    the caller finds that out because the translated path still does not exist.

    The longest matching prefix wins, so a specific mapping can override a
    broader one rather than depending on which was added first.
    """
    text = str(path)
    best = None
    for entry in mappings or []:
        remote = str(entry.get("remote", "")).rstrip("/\\")
        local = str(entry.get("local", "")).rstrip("/\\")
        if not remote or not local:
            continue
        if text == remote or text.startswith(remote + "/") or text.startswith(remote + "\\"):
            if best is None or len(remote) > len(best[0]):
                best = (remote, local)
    if best is None:
        return _checked(Path(text), text, mapped=False)
    remote, local = best
    rest = text[len(remote):].lstrip("/\\")
    if not rest:
        return _checked(Path(local), text, mapped=True)
    if not remote.startswith("/") and "\\" in rest:
        rel_parts = [p for p in rest.replace("\\", "/").split("/") if p]
        return _checked(Path(local).joinpath(*rel_parts), text, mapped=True)
    return _checked(Path(local) / rest, text, mapped=True)


def mapped_download_members(download: Path, row: dict, mappings) -> list[Path] | None:
    """Map only the reported files, rejecting redirected or missing members."""
    if "member_paths" not in row:
        return None
    members = sorted({map_remote_path(path, mappings) for path in row["member_paths"]})
    if not members or (download.is_file() and members != [download]):
        raise ValueError("Download payload does not match its reported members")
    root = download.resolve()
    for member in members:
        relative = member.relative_to(download)
        if (".." in relative.parts or member.is_symlink()
                or member.resolve() != root / relative or not member.is_file()):
            raise ValueError(f"Missing or unsafe download member: {member}")
    return members


def _checked(result: Path, reported: str, *, mapped: bool) -> Path:
    """Warn, once translation is done, if the result is not openable here.

    This is the only point that knows both paths, and the difference between
    them is the whole diagnosis. Without it the operator sees a download that
    completed and never imported, and nothing that names the container path
    ROMarr actually tried -- which is the one string that makes a wrong volume
    mount obvious.

    A warning rather than a raise: the caller reports the failure per download,
    and one unopenable path must not stop the others importing.
    """
    if not reported or result.exists():
        return result
    if mapped:
        log.warning(
            "download client reported %s, which a remote path mapping turns "
            "into %s -- and that does not exist here. Check the mapping's local "
            "side against what is really mounted.", reported, result)
    else:
        log.warning(
            "download client reported %s, which does not exist here and no "
            "remote path mapping covers it. Mount the client's completed "
            "directory at that exact path, or add a mapping under Settings -> "
            "Media Management.", reported)
    return result
