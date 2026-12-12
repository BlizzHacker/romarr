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

import filecmp
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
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
#: Free space left alone beyond an unpack's own budget.
SPACE_RESERVE = 1024 ** 3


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


def _only_members(paths: list[Path], members) -> list[Path]:
    """`paths` limited to the files the download client reported, when it did.

    A multi-file torrent's content folder can hold files the torrent never
    delivered (Transmission reports `member_paths` for exactly that reason),
    so an unrelated `setup.exe` beside the repack must not be the one read.
    """
    if members is None:
        return paths
    wanted = {Path(m) for m in members}
    return [p for p in paths if p in wanted]


def find_installer(download: Path, members=None) -> Path | None:
    """The repack's own `setup.exe`, shallowest first.

    A `setup.exe` under a support folder such as `_CommonRedist` installs
    DirectX or a runtime, not the game, so it is never the one read. With
    `members`, only a reported file can be the installer.
    """
    if not download.is_dir():
        return None
    candidates = []
    for path in _only_members(_files(download), members):
        name = path.name.casefold()
        if not name.endswith(".exe"):
            continue
        if not re.fullmatch(r"setup(?:[-_ ]?[0-9]+|x(?:86|64))?\.exe", name):
            continue
        parents = path.relative_to(download).parts[:-1]
        if any(part.casefold() in _REDIST_DIRS for part in parents):
            continue
        candidates.append((name != "setup.exe", len(parents), str(path).casefold(), path))
    return min(candidates)[-1] if candidates else None


def plan(download: Path, members=None) -> Plan:
    """Work out what to read, or raise `UnpackSkipped` saying why not.

    With `members` (the files the download client reported), only those are
    the installer or its data files.
    """
    installer = find_installer(download, members)
    if installer is None:
        raise UnpackSkipped("no setup.exe in the download")
    if not is_inno_installer(installer):
        raise UnpackSkipped(f"{installer.name} is not an Inno Setup installer")
    data = []
    for path in _only_members(_files(installer.parent, depth=1), members):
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


#: How often a running tool's free-space floor is checked, in seconds.
SPACE_POLL_SECONDS = 2


def run_restricted(cmd: list[str], workdir: Path, *, timeout: int = TIMEOUT_SECONDS,
                   floor: int = 0) -> str:
    """Run one extraction tool restricted. Returns its output; raises `UnpackSkipped`.

    With `floor`, the tool is stopped as soon as free space where it writes
    drops below that many bytes, so an archive that expands past its
    estimate cannot fill the library's disk.
    """
    env = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "HOME": str(workdir), "TMPDIR": str(workdir), "TMP": str(workdir),
           "TEMP": str(workdir)}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    tool = Path(cmd[0]).name
    try:
        proc = subprocess.Popen(restricted_command(cmd, workdir, timeout=timeout),
                                cwd=str(workdir), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", **kwargs)
    except OSError as err:
        raise UnpackSkipped(f"{tool} could not start: {err}") from err
    deadline = time.monotonic() + timeout
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise UnpackSkipped(f"{tool} did not finish within {timeout // 60} minutes")
            try:
                stdout, stderr = proc.communicate(timeout=min(SPACE_POLL_SECONDS, left))
                break
            except subprocess.TimeoutExpired:
                pass
            if floor and shutil.disk_usage(workdir).free < floor:
                raise UnpackSkipped(f"{tool} was stopped because the disk beside the "
                                    "library was running out of room")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    output = (stdout + stderr).strip()
    if proc.returncode != 0:
        lines = [line for line in output.splitlines()
                 if line.strip() and not line.startswith("Done with")]
        last = lines[-1] if lines else f"exit code {proc.returncode}"
        raise UnpackSkipped(f"{tool} failed: {last[:300]}")
    return output


def check_tree(root: Path) -> tuple[int, int]:
    """Files and bytes under `root`, after refusing anything unsafe in it.

    A symbolic link, a file with more than one hard link, or a path that
    resolves outside `root` means the output cannot be trusted and nothing of
    it is used. A hard link is refused because the import links unpacked
    files into the library: one that shares an inode with a file elsewhere
    would put that file there.
    """
    base = root.resolve()
    files = size = 0
    def unreadable(err: OSError) -> None:
        raise UnpackSkipped(f"part of the unpacked files could not be read ({err.strerror}), "
                            "so none were used") from err

    for current, dirs, names in os.walk(root, onerror=unreadable, followlinks=False):
        for name in [*dirs, *names]:
            path = Path(current) / name
            if path.is_symlink():
                raise UnpackSkipped(f"the unpacked files hold a link ({name}), so none were used")
            if not path.resolve().is_relative_to(base):
                raise UnpackSkipped(f"an unpacked path left its folder ({name}), so none were used")
        for name in names:
            path = Path(current) / name
            if path.is_file():
                info = path.stat()
                if info.st_nlink > 1:
                    raise UnpackSkipped(f"the unpacked files hold a hard link ({name}), "
                                        "so none were used")
                files += 1
                size += info.st_size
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


def _isolate(installer: Path, members, into: Path) -> Path:
    """A copy of the installer's folder holding only reported files, as links.

    innoextract finds an installer's data slices (`setup-1.bin` and so on) by
    name beside it, so given the download's own `setup.exe` it would also read
    a slice the download client never reported. Pointing it at this folder
    limits it to the files the client delivered.
    """
    into.mkdir()
    wanted = {Path(m) for m in members}
    for path in _files(installer.parent, depth=0):
        if path not in wanted and path != installer:
            continue
        link = into / path.name
        try:
            link.symlink_to(path)
        except OSError:
            try:
                os.link(path, link)
            except OSError as err:
                raise UnpackSkipped("the download's reported files could not be set "
                                    f"apart from the rest: {err}") from err
    return into / installer.name


def _first_empty(root: Path) -> Path | None:
    """The first empty file under `root`, or None."""
    for current, _dirs, names in os.walk(root, followlinks=False):
        for name in sorted(names):
            path = Path(current) / name
            if path.is_file() and path.stat().st_size == 0:
                return path
    return None


def _merge(src: Path, dest: Path) -> None:
    """Move the tree `src` into `dest`, refusing to replace anything there.

    Two of a repack's archives can each hold a file at the same path. The
    same bytes twice is harmless; different bytes means there is no telling
    which belongs in the game, so nothing is used.
    """
    for current, _dirs, names in os.walk(src, followlinks=False):
        rel = Path(current).relative_to(src)
        target = dest / rel
        if target.exists() and not target.is_dir():
            raise UnpackSkipped(f"two parts of the repack disagree about {rel}, so none were used")
        target.mkdir(exist_ok=True)
        for name in names:
            source, there = Path(current) / name, target / name
            if there.exists() or there.is_symlink():
                if there.is_file() and filecmp.cmp(source, there, shallow=False):
                    continue
                raise UnpackSkipped(f"two parts of the repack hold different copies of "
                                    f"{rel / name}, so none were used")
            source.rename(there)
    shutil.rmtree(src)


def unpack(download: Path, staging_root: Path, *, key: str, name: str | None = None,
           members=None) -> Path:
    """Unpack the repack in `download` and return its game folder.

    Writes only under `staging_root/key`, which the caller removes when the
    import is done. On any problem that folder is removed and `UnpackSkipped`
    says why, so the caller can import the download as before.
    """
    repack = plan(download, members)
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
    if free < need + SPACE_RESERVE:
        raise UnpackSkipped(f"needs about {need // 1024 ** 3} GB free beside the library, "
                            f"{free // 1024 ** 3} GB is")
    work = staging_root / key
    shutil.rmtree(work, ignore_errors=True)
    try:
        work.mkdir(parents=True)
        inno_out = work / "innoextract"
        inno_out.mkdir()
        installer = repack.installer
        if members is not None:
            installer = _isolate(repack.installer, members, work / "input")
        floor = free - need   # the unpack may use `need` bytes and no more
        run_restricted([tool, "--extract", "--silent", "--exclude-temp", "--progress=0",
                        "--color=0", "--collisions=rename", "--timestamps=none",
                        "--output-dir", str(inno_out), str(installer)], work, floor=floor)
        shutil.rmtree(work / "input", ignore_errors=True)
        check_tree(inno_out)
        # Under a fixed parent, so no download name can collide with the
        # folders the tools write into.
        (work / "game").mkdir()
        game = work / "game" / _safe_name(name or download.name)
        app = inno_out / "app"
        if app.is_dir():
            app.rename(game)
        else:
            game.mkdir()
        for index, archive in enumerate(repack.archives):
            out = work / f"archive-{index}"
            out.mkdir()
            run_restricted([bsdtar(), "-x", "--no-same-owner", "--no-same-permissions",
                            "-f", str(archive.path), "-C", str(out)], work, floor=floor)
            check_tree(out)
            _merge(out, game)
        shutil.rmtree(inno_out, ignore_errors=True)
        files, _ = check_tree(game)
        if not files:
            raise UnpackSkipped("the installer holds no game files of its own")
        if files == 1:
            # The importer files a lone file loose in the platform folder,
            # not as a game folder.
            raise UnpackSkipped("the installer holds a single file, not a game folder")
        empty = _first_empty(game)
        if empty is not None:
            # The importer refuses an empty file in a set.
            raise UnpackSkipped(f"the unpacked game holds an empty file "
                                f"({empty.relative_to(game)}), which the import does not accept")
        return game
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


@dataclass
class UnpackJob:
    """One repack unpack running, or finished, off the import sweep."""

    key: str
    owner: tuple
    stage: Path | None = None   # the folder the job writes, removed when it is done with
    state: str = "running"      # running | done | skipped
    folder: Path | None = None
    reason: str = ""


class UnpackJobs:
    """Repack unpacks on their own bounded worker threads.

    An unpack can take hours (each tool run is capped at six), so it never
    runs inside the import sweep, which holds the collection lock and would
    stall every other import and scheduled job. The sweep starts a job and
    moves on; a later sweep collects the result.

    A job is owned by one download: its staging key (from the download's path,
    release and client id) names it, and its `owner` records the queue row it
    was started for. Only a sweep that finds the same key and owner consumes
    it, and a running job's folder is never handed out or removed.
    """

    def __init__(self, workers: int = 1):
        self._lock = threading.Lock()
        self._jobs: dict[str, UnpackJob] = {}
        self._slots = threading.BoundedSemaphore(max(1, int(workers)))

    def get(self, key: str, owner: tuple) -> UnpackJob | None:
        """The job for `key` started for `owner`, or None."""
        with self._lock:
            job = self._jobs.get(key)
            return job if job is not None and job.owner == owner else None

    def busy(self, key: str) -> bool:
        """Whether a job for `key` is still running, whoever owns it."""
        with self._lock:
            job = self._jobs.get(key)
            return job is not None and job.state == "running"

    def stages(self) -> set[str]:
        """Every folder a job still owns, running or waiting to be collected."""
        with self._lock:
            return {str(job.stage) for job in self._jobs.values() if job.stage is not None}

    def reap(self, seen) -> list[Path]:
        """Drop finished jobs no download asked for this sweep; return their stages.

        A job's download was removed, confirmed as the installer set in Queue,
        or unpacking was turned off: nothing will collect its output, so its
        stage is freed. A running job is left alone and reaped once it ends.
        """
        out = []
        with self._lock:
            for key in [k for k, j in self._jobs.items()
                        if k not in seen and j.state != "running"]:
                job = self._jobs.pop(key)
                if job.stage is not None:
                    out.append(job.stage)
        return out

    def start(self, key: str, owner: tuple, work, *, stage: Path | None = None) -> UnpackJob | None:
        """Start `work()` for `key`, or None when every worker is busy.

        `work` returns the unpacked game folder or raises `UnpackSkipped` or
        `OSError`; either becomes the job's `skipped` reason. `stage` is the
        folder the job writes; the caller removes that folder, and no other,
        when it is done with the job.
        """
        with self._lock:
            existing = self._jobs.get(key)
            if existing is not None:
                return existing if existing.owner == owner else None
            if not self._slots.acquire(blocking=False):
                return None
            job = self._jobs[key] = UnpackJob(key, owner, stage)

        def run() -> None:
            state, folder, reason = "skipped", None, ""
            try:
                folder = work()
                state = "done"
            except UnpackSkipped as err:
                reason = str(err)
            except OSError as err:
                reason = f"the unpacked files could not be written: {err}"
            except Exception as err:  # a job must always finish
                log.exception("unpacking %s failed", key)
                reason = f"unpacking failed: {err}"
            finally:
                with self._lock:
                    job.state, job.folder, job.reason = state, folder, reason
                self._slots.release()

        try:
            threading.Thread(target=run, name=f"repack-unpack-{key[-8:]}", daemon=True).start()
        except RuntimeError as err:
            # No thread, so `run` never releases the slot: do it here, and
            # let the caller import the installer set instead.
            with self._lock:
                job.state, job.reason = "skipped", f"the unpacker could not start: {err}"
            self._slots.release()
        return job

    def finish(self, key: str, owner: tuple) -> UnpackJob | None:
        """Take a finished job for `key` and `owner` out of the table."""
        with self._lock:
            job = self._jobs.get(key)
            if job is None or job.owner != owner or job.state == "running":
                return None
            return self._jobs.pop(key)
