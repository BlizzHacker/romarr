"""Unpack FitGirl and DODI repacks into a game folder before import. Off by default.

A FitGirl or DODI repack is a Windows installer: `setup.exe` plus the data
files it reads. ROMarr has always imported that set whole, because the only
program that knows how to turn it into a game is the installer itself. With
`unpack_pc_repacks` on, a finished PC (`win`) repack is unpacked into a game
folder first, and that folder is what reaches the library.

The installer is never run. Nothing in a download is ever executed on the
host. The work is done by two established open-source readers that parse the
files as data:

  * innoextract (Daniel Scharrer, zlib licence, https://constexpr.org/innoextract/)
    reads the Inno Setup installer and writes the files it would install;
  * libarchive's `bsdtar` (BSD licence), which ROMarr already uses for 7z and
    RAR, reads data files that are plain 7z, ZIP or RAR archives.

Each tool runs restricted: a minimal environment, no input, a wall-clock
timeout, CPU and file-size limits on POSIX, and inside a bubblewrap sandbox
with no network and a read-only view of everything but its own work folder
when `bwrap` is installed and allowed to run. What comes out is checked before
anything trusts it: no links, nothing outside the work folder, at least one
file. Then it is scanned by the malware scanners enabled in Settings, and an
unpack only runs at all when at least one of them is.

What it cannot do, and says so: most current FitGirl and DODI data files are
FreeArc archives packed with compressors that exist only as Windows code
shipped inside the installer. Reading those means running that code, which
ROMarr will not do. For such a repack, as for any unpack that cannot finish,
the download is imported exactly as before, as the installer set, and History
says why it was not unpacked.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("romarr.repack_unpack")

#: The setting that turns the unpacker on. Off unless the operator opts in.
SETTING = "unpack_pc_repacks"

#: The repack groups this unpacker is for, matched as whole words.
REPACKERS = ("fitgirl", "dodi")
_REPACKER = re.compile(r"(?<![a-z0-9])(fitgirl|dodi)(?![a-z0-9])", re.IGNORECASE)

#: The ROM Hub plugin whose rows are FitGirl and DODI releases.
REPACKS_INDEXER = "hub:repacks"

#: Prefix of the private folder an unpack writes into. It starts like an
#: import's own staging folder so Health reports one left behind by a crash.
STAGING_PREFIX = ".romarr-import-unpack-"

#: Inno Setup marks its setup data with this text, uncompressed, and its
#: loader with `rDlPtS`. Either one in the executable makes it an Inno installer.
_INNO_MARKERS = (b"Inno Setup Setup Data (", b"rDlPtS")
_INNO_SCAN_LIMIT = 64 * 1024 * 1024
_CHUNK = 1024 * 1024

#: Data files are recognised by their first bytes, never by their name.
_MAGIC = (
    (b"idska32\x1a", "inno-slice"),
    (b"idska16\x1a", "inno-slice"),
    (b"ArC\x01", "freearc"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"Rar!\x1a\x07", "rar"),
    (b"PK\x03\x04", "zip"),
)
#: Data that innoextract or bsdtar can read.
READABLE = frozenset({"inno-slice", "7z", "rar", "zip"})
#: Names repackers give their data files.
_DATA_SUFFIXES = (".bin", ".doi", ".arc", ".7z", ".zip", ".rar")
#: Folders of support installers that sit beside the game's own setup.
_REDIST_DIRS = frozenset({"_commonredist", "redist", "redists", "redistributables",
                          "vcredist", "directx", "_redist"})

#: Hard limits for one tool run.
TIMEOUT_SECONDS = 6 * 60 * 60
MAX_FILE_BYTES = 256 * 1024 ** 3
MAX_MEMORY_BYTES = 8 * 1024 ** 3
#: Free space wanted beside the library before an unpack starts, as a
#: multiple of the repack's size: unpacked games are usually larger.
SPACE_FACTOR = 2


class UnpackSkipped(Exception):
    """The repack was not unpacked. The message says why, in plain words.

    Never fatal: the caller imports the download as it always has.
    """


@dataclass(frozen=True)
class DataFile:
    """One data file of a repack and the format its first bytes show."""

    path: Path
    kind: str


@dataclass(frozen=True)
class Plan:
    """What an unpack would read: the installer and its data files."""

    installer: Path
    data: tuple[DataFile, ...]

    @property
    def unreadable(self) -> tuple[DataFile, ...]:
        """Data files in a format no tool here can read."""
        return tuple(d for d in self.data if d.kind not in READABLE)

    @property
    def archives(self) -> tuple[DataFile, ...]:
        """Data files that are standard archives, for bsdtar."""
        return tuple(d for d in self.data if d.kind in ("7z", "rar", "zip"))

    def size(self) -> int:
        """Bytes the unpack reads, for the free-space check."""
        total = 0
        for path in (self.installer, *(d.path for d in self.data)):
            try:
                total += path.stat().st_size
            except OSError:
                pass
        return total


def repacker(*texts: str, indexer: str = "") -> str | None:
    """`fitgirl` or `dodi` when any text names that repacker, else None.

    A row from the Repacks plugin counts even when its title was cut short.
    """
    for text in texts:
        found = _REPACKER.search(str(text or ""))
        if found:
            return found.group(1).lower()
    if str(indexer or "").strip().lower() == REPACKS_INDEXER:
        return "repacks"
    return None


def is_inno_installer(path: Path) -> bool:
    """Whether an executable carries Inno Setup's markers. Read only, never run."""
    try:
        with open(path, "rb") as handle:
            tail = b""
            read = 0
            while read < _INNO_SCAN_LIMIT:
                chunk = handle.read(_CHUNK)
                if not chunk:
                    return False
                window = tail + chunk
                if any(marker in window for marker in _INNO_MARKERS):
                    return True
                tail = window[-32:]
                read += len(chunk)
    except OSError:
        return False
    return False


def classify(path: Path) -> str:
    """The format a data file's first bytes show, or `unknown`."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
    except OSError:
        return "unknown"
    for magic, kind in _MAGIC:
        if head.startswith(magic):
            return kind
    return "unknown"


def _files(download: Path, depth: int = 2) -> list[Path]:
    """Regular files up to `depth` folders down, links left out."""
    out: list[Path] = []
    pending = [(download, 0)]
    while pending:
        folder, level = pending.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if level + 1 <= depth:
                    pending.append((Path(entry.path), level + 1))
            elif entry.is_file(follow_symlinks=False):
                out.append(Path(entry.path))
    return out


def find_installer(download: Path) -> Path | None:
    """The repack's own `setup.exe`: shallowest first, support installers last."""
    if not download.is_dir():
        return None
    candidates = []
    for path in _files(download):
        name = path.name.casefold()
        if not name.endswith(".exe"):
            continue
        if not re.fullmatch(r"setup(?:[-_ ]?[0-9]+|x(?:86|64))?\.exe", name):
            continue
        parents = path.relative_to(download).parts[:-1]
        redist = any(part.casefold() in _REDIST_DIRS for part in parents)
        candidates.append((redist, name != "setup.exe", len(parents), str(path).casefold(), path))
    return min(candidates)[-1] if candidates else None


def plan(download: Path) -> Plan:
    """Work out what to read, or raise `UnpackSkipped` saying why not."""
    installer = find_installer(download)
    if installer is None:
        raise UnpackSkipped("no setup.exe in the download")
    if not is_inno_installer(installer):
        raise UnpackSkipped(f"{installer.name} is not an Inno Setup installer")
    data = []
    for path in _files(installer.parent, depth=1):
        if path == installer:
            continue
        name = path.name.casefold()
        if not (name.endswith(_DATA_SUFFIXES) or re.search(r"\.[0-9]{3}$", name)):
            continue
        data.append(DataFile(path, classify(path)))
    return Plan(installer, tuple(sorted(data, key=lambda d: str(d.path))))


def innoextract_path() -> str | None:
    """The installed innoextract, or None."""
    return shutil.which("innoextract")


def bsdtar() -> str | None:
    """ROMarr's libarchive `bsdtar`, or None."""
    from .library import bsdtar_path
    return bsdtar_path()


@lru_cache(maxsize=1)
def _bwrap() -> str | None:
    """bubblewrap, when it is installed and allowed to make a sandbox here.

    Containers often forbid the namespaces it needs; then it is not used and
    the other limits still apply.
    """
    path = shutil.which("bwrap") if sys.platform.startswith("linux") else None
    if not path:
        return None
    try:
        probe = subprocess.run(
            [path, "--unshare-all", "--die-with-parent", "--ro-bind", "/", "/",
             "--dev", "/dev", "--proc", "/proc", "--", "true"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return path if probe.returncode == 0 else None


#: Runs in a fresh interpreter between ROMarr and the tool: sets the limits
#: and then becomes the tool. Doing this in a `preexec_fn` is unsafe in a
#: threaded process, which ROMarr is.
_TRAMPOLINE = (
    "import os,resource,sys\n"
    "cpu,size,mem=(int(v) for v in sys.argv[1:4])\n"
    "for lim,val in ((resource.RLIMIT_CPU,cpu),(resource.RLIMIT_FSIZE,size),"
    "(resource.RLIMIT_CORE,0)):\n"
    "    resource.setrlimit(lim,(val,val))\n"
    "try:\n"
    "    resource.setrlimit(resource.RLIMIT_AS,(mem,mem))\n"
    "except (ValueError,OSError):\n"
    "    pass\n"
    "os.execvp(sys.argv[4],sys.argv[4:])\n"
)


def restricted_command(cmd: list[str], workdir: Path, *, timeout: int = TIMEOUT_SECONDS) -> list[str]:
    """`cmd` wrapped in the sandbox and limits this host supports."""
    out = list(cmd)
    if os.name == "posix":
        out = [sys.executable, "-I", "-c", _TRAMPOLINE,
               str(int(timeout)), str(MAX_FILE_BYTES), str(MAX_MEMORY_BYTES), *out]
    sandbox = _bwrap()
    if sandbox:
        work = str(workdir.resolve())
        out = [sandbox, "--unshare-all", "--die-with-parent", "--new-session",
               "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
               "--bind", work, work, "--chdir", work, "--", *out]
    return out


def run_restricted(cmd: list[str], workdir: Path, *, timeout: int = TIMEOUT_SECONDS) -> str:
    """Run one extraction tool restricted. Returns its output; raises `UnpackSkipped`."""
    env = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "HOME": str(workdir), "TMPDIR": str(workdir), "TMP": str(workdir),
           "TEMP": str(workdir)}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(restricted_command(cmd, workdir, timeout=timeout),
                                cwd=str(workdir), env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors="replace",
                                timeout=timeout, check=False, **kwargs)
    except subprocess.TimeoutExpired as err:
        raise UnpackSkipped(f"{Path(cmd[0]).name} did not finish within "
                            f"{timeout // 60} minutes") from err
    except OSError as err:
        raise UnpackSkipped(f"{Path(cmd[0]).name} could not start: {err}") from err
    output = (result.stdout + result.stderr).strip()
    if result.returncode != 0:
        lines = [line for line in output.splitlines()
                 if line.strip() and not line.startswith("Done with")]
        last = lines[-1] if lines else f"exit code {result.returncode}"
        raise UnpackSkipped(f"{Path(cmd[0]).name} failed: {last[:300]}")
    return output


def check_tree(root: Path) -> tuple[int, int]:
    """Files and bytes under `root`, after refusing anything unsafe in it.

    A link of any kind, or a path that resolves outside `root`, means the
    output cannot be trusted and nothing of it is used.
    """
    base = root.resolve()
    files = size = 0
    for current, dirs, names in os.walk(root, followlinks=False):
        for name in [*dirs, *names]:
            path = Path(current) / name
            if path.is_symlink():
                raise UnpackSkipped(f"the unpacked files hold a link ({name}), so none were used")
            if not path.resolve().is_relative_to(base):
                raise UnpackSkipped(f"an unpacked path left its folder ({name}), so none were used")
        for name in names:
            path = Path(current) / name
            if path.is_file():
                files += 1
                size += path.stat().st_size
    return files, size


def staging_key(*parts: str) -> str:
    """A stable folder name for one download's unpack.

    Stable so a re-run lands in the same place and an import preview keeps the
    same paths between sweeps.
    """
    digest = hashlib.sha256("\0".join(parts).encode("utf-8", "replace")).hexdigest()
    return STAGING_PREFIX + digest[:16]


def _safe_name(name: str) -> str:
    """The download's name as a single, safe folder name."""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name).strip(" .")
    return cleaned or "game"


def unpack(download: Path, staging_root: Path, *, key: str, name: str | None = None) -> Path:
    """Unpack the repack in `download` and return its game folder.

    Writes only under `staging_root/key`, which the caller removes when the
    import is done. On any problem that folder is removed and `UnpackSkipped`
    says why, so the caller can import the download as before.
    """
    repack = plan(download)
    unreadable = repack.unreadable
    if unreadable:
        kinds = sorted({d.kind for d in unreadable})
        label = " and ".join("FreeArc" if k == "freearc" else "an unknown format" for k in kinds)
        raise UnpackSkipped(
            f"{len(unreadable)} data file(s) such as {unreadable[0].path.name} are {label}, "
            "which only the repack's own Windows installer can read")
    tool = innoextract_path()
    if tool is None:
        raise UnpackSkipped("innoextract is not installed on this host")
    if repack.archives and bsdtar() is None:
        raise UnpackSkipped("bsdtar is not installed, so the repack's archives cannot be read")
    if len([d for d in repack.archives if d.kind == "rar"]) > 1:
        raise UnpackSkipped("the repack's data is a split RAR set, which is not unpacked here")
    staging_root.mkdir(parents=True, exist_ok=True)
    need = repack.size() * SPACE_FACTOR
    free = shutil.disk_usage(staging_root).free
    if free < need:
        raise UnpackSkipped(f"needs about {need // 1024 ** 3} GB free beside the library, "
                            f"{free // 1024 ** 3} GB is")
    work = staging_root / key
    shutil.rmtree(work, ignore_errors=True)
    try:
        work.mkdir(parents=True)
        inno_out = work / "innoextract"
        inno_out.mkdir()
        run_restricted([tool, "--extract", "--silent", "--exclude-temp", "--progress=0",
                        "--color=0", "--collisions=rename", "--timestamps=none",
                        "--output-dir", str(inno_out), str(repack.installer)], work)
        check_tree(inno_out)
        game = work / _safe_name(name or download.name)
        app = inno_out / "app"
        if app.is_dir():
            app.rename(game)
        else:
            game.mkdir()
        for archive in repack.archives:
            run_restricted([bsdtar(), "-x", "--no-same-owner", "--no-same-permissions",
                            "-f", str(archive.path), "-C", str(game)], work)
            check_tree(game)
        shutil.rmtree(inno_out, ignore_errors=True)
        files, _ = check_tree(game)
        if not files:
            raise UnpackSkipped("the installer holds no game files of its own")
        return game
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
