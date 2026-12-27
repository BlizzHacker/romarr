"""Confirm and install an exact official build on a standard Proxmox LXC."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import NamedTuple
from urllib.request import ProxyHandler, build_opener

from . import release_controls, selfupdate, update_safety

# Windows has neither flag. The LXC updater itself only runs on Linux, but the
# status page reads its receipt on every system, and a missing flag there was an
# AttributeError instead of "no update recorded".
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)

ROOT = Path("/opt/romarr")
SERVICE = "romarr.service"
UNIT = "romarr-lxc-update.service"
REMOTE = "https://github.com/BlizzHacker/romarr.git"
STATE = ".romarr-lxc-updates"
LOCK = ".romarr-lxc-update.lock"
IMPORT_LOCK = ".romarr-lxc-import.lock"
RECOVERY = ".romarr-lxc-recovery"
RESULT = ".romarr-lxc-last-result"


class NoChannelBuild(ValueError):
    """No official build is published for the requested channel."""


class ServiceOwnershipError(ValueError):
    """The request came from an instance outside the installed LXC service."""


class WorkerError(RuntimeError):
    """A fixed diagnostic that can be shown in the worker journal."""


class ActivationRefused(WorkerError):
    """Activation stopped before modifying the installed build."""


class ActivationRestored(WorkerError):
    """The previous build passed the health checks after rollback."""


class Target(NamedTuple):
    """The user-facing channel, published tag (if any), and exact source commit."""
    channel: str
    tag: str
    revision: str

    @property
    def ref(self):
        return "refs/heads/main" if self.channel == "nightly" else "refs/tags/" + self.tag

    @property
    def label(self):
        return self.tag or "Nightly " + self.revision


def _valid(target):
    if target.channel not in release_controls.CHANNELS:
        return False
    if not release_controls.SHA.fullmatch(target.revision):
        return False
    if target.channel == "nightly":
        return not target.tag
    return (target.tag.startswith("v")
            and release_controls.stage(target.tag) == target.channel)


def find_target(channel):
    return find_target_details(channel)[0]


def find_target_details(channel, *, checked_tag=None):
    """Resolve an official release of exactly the requested stage or main's tip."""
    if channel not in release_controls.CHANNELS:
        raise ValueError("Choose a supported release channel.")
    date_value = ""
    if channel == "nightly":
        tag, ref = "", "main"
    else:
        if checked_tag is None:
            rows = release_controls.releases(channel)
            release = next((row for row in rows if row["stage"] == channel), None)
            if not release:
                raise NoChannelBuild("No official release was found for that channel.")
            tag = release["tag"]
            date_value = release.get("published")
        else:
            tag = checked_tag
            if not tag.startswith("v") or release_controls.stage(tag) != channel:
                raise ValueError("The checked release is not in the requested stage.")
            release = release_controls._get("/releases/tags/" + tag)
            if (not isinstance(release, dict) or release.get("tag_name") != tag
                    or release.get("draft") is not False
                    or (channel == "stable" and release.get("prerelease") is not False)):
                raise NoChannelBuild("The checked release is no longer available.")
            date_value = release.get("published_at")
        if not release_controls.VERSION.fullmatch(tag) or not tag.startswith("v"):
            raise ValueError("GitHub returned an invalid release tag.")
        ref = "refs/tags/" + tag
    metadata = release_controls._get("/commits/" + ref)
    target = Target(channel, tag, str(metadata.get("sha", "")) if isinstance(metadata, dict) else "")
    if not _valid(target):
        raise ValueError("Could not verify the exact official build.")
    if channel == "nightly":
        commit = metadata.get("commit")
        committer = commit.get("committer") if isinstance(commit, dict) else None
        date_value = committer.get("date") if isinstance(committer, dict) else None
    try:
        if isinstance(date_value, str) and "T" in date_value:
            stamp = datetime.fromisoformat(date_value.removesuffix("Z") + "+00:00"
                                           if date_value.endswith("Z") else date_value)
            build_date = stamp.astimezone(timezone.utc).isoformat(timespec="seconds") if stamp.tzinfo else ""
        else:
            build_date = date.fromisoformat(date_value).isoformat() if isinstance(date_value, str) else ""
    except (ValueError, OverflowError):
        build_date = ""
    return target, build_date


def _run(*args, cwd=ROOT, timeout=30):
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "PIP_CONFIG_FILE": "/dev/null",
           "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    return subprocess.run(args, cwd=cwd, env=env, check=True, text=True,
                          capture_output=True, timeout=timeout).stdout.strip()


def _standard_layout(store_path):
    """Identify the root-owned systemd install and its state path."""
    return (sys.platform.startswith("linux") and os.geteuid() == 0
            and os.environ.get("ROMARR_INSTALL_METHOD") == "lxc"
            and Path(__file__).resolve().parent.parent == ROOT
            and Path(store_path).resolve() == ROOT / "romarr.json"
            and not (ROOT / "romarr.json").is_symlink())


def supported(store_path):
    """Identify the installer layout and its fixed systemd worker prerequisites."""
    return (_standard_layout(store_path)
            and all(shutil.which(tool) for tool in ("git", "systemctl", "systemd-run",
                                                     "systemd-detect-virt")))


@contextmanager
def _import_slot(*, exclusive):
    """Share active adopt slots or claim exclusive access before stopping ROMarr."""
    import fcntl

    try:
        fd = os.open(ROOT / IMPORT_LOCK, os.O_CREAT | os.O_RDWR | _NOFOLLOW | _NONBLOCK, 0o600)
    except OSError:
        yield False
        return
    with os.fdopen(fd) as slot:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(slot, mode | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            try:
                yield True
            finally:
                # Closing this descriptor alone leaves the lock held if a
                # child process inherited the same open file description.
                fcntl.flock(slot, fcntl.LOCK_UN)


@contextmanager
def manual_import_slot(store_path):
    """Prevent manual adoption from overlapping a standard LXC service stop."""
    if not _standard_layout(store_path):
        yield True
        return
    with _import_slot(exclusive=False) as admitted:
        yield admitted


def reserved():
    """Read the fixed worker unit and fail closed if its status is unavailable."""
    try:
        if os.path.lexists(ROOT / RECOVERY):
            return True
        import fcntl

        try:
            fd = os.open(ROOT / LOCK, _NOFOLLOW | _NONBLOCK | os.O_RDONLY)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(fd) as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
        row = _run("systemctl", "list-units", "--all", "--plain", "--no-legend", UNIT)
        if not row:
            return False
        fields = row.split()
        if len(fields) >= 4 and fields[0] == UNIT and "\n" not in row:
            if fields[2] in ("inactive", "failed"):
                return False
            if fields[2] in ("active", "activating", "deactivating", "reloading"):
                return True
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def last_result():
    """Read the operator message and attempt ID from one worker receipt."""
    try:
        with os.fdopen(os.open(ROOT / RESULT, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)) as handle:
            raw = handle.read(64)
        state, _, attempt_id = raw.partition(" ")
        if not re.fullmatch(r"[a-f0-9]{32}", attempt_id):
            attempt_id = ""
        if state == "failed" and os.path.lexists(ROOT / RECOVERY):
            return "ROMarr couldn’t recover after the update failed. Check the system log for details.", attempt_id
        return {
            "pending": "An LXC update was requested. Check worker status before retrying.",
            "failed": "The installation stopped. Check the system log for details.",
            "restored": "ROMarr has been restored to the previous build.",
        }.get(state, ""), attempt_id
    except (OSError, UnicodeError):
        return "", ""


def _result(state, attempt_id):
    from tempfile import NamedTemporaryFile

    with NamedTemporaryFile(mode="w", dir=ROOT, delete=False, encoding="ascii") as handle:
        handle.write(f"{state} {attempt_id}")
        path = Path(handle.name)
    path.replace(ROOT / RESULT)


def launch(target, *, attempt_id):
    """Start a detached, restricted worker with a fixed command and exact argv."""
    if not _valid(target) or not re.fullmatch(r"[a-f0-9]{32}", attempt_id):
        raise ValueError("Invalid checked LXC build.")
    if _run("systemd-detect-virt", "--container") != "lxc":
        raise ValueError("The process is not running in the expected LXC.")
    if _run("systemctl", "show", SERVICE, "--property=MainPID", "--value") != str(os.getpid()):
        raise ServiceOwnershipError("This ROMarr instance can’t install updates. No update was started.")
    from urllib.parse import urlsplit

    health = update_safety._health_url()
    if urlsplit(health).hostname not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("LXC updates require a loopback ROMarr health endpoint.")
    _result("pending", attempt_id)
    # The package is stopped and restarted by systemd, never by the web process.
    try:
        _run("systemd-run", "--collect", "--unit=" + UNIT, "--property=Type=exec",
             "--property=NoNewPrivileges=yes", "--property=PrivateTmp=yes",
             "--property=ProtectSystem=strict", "--property=ProtectHome=yes",
             "--property=ReadWritePaths=" + str(ROOT), "--property=RuntimeMaxSec=25min",
             "--working-directory=" + str(ROOT), str(ROOT / ".venv/bin/python"),
             "-m", "romarr.lxc_update", target.channel, target.tag, target.revision,
             str(os.getpid()), health, attempt_id)
    except subprocess.CalledProcessError:
        _result("failed", attempt_id)
        raise


def _same_unit(pid):
    return _run("systemctl", "show", SERVICE, "--property=MainPID", "--value") == str(pid)


def _health(url):
    """Require the service PID and two fresh local health replies."""
    opener = build_opener(ProxyHandler({}))
    previous = None
    for _ in range(20):
        try:
            pid = _run("systemctl", "show", SERVICE, "--property=MainPID", "--value")
            if pid.isdecimal() and int(pid) > 0:
                with opener.open(url, timeout=2) as response:
                    ok = (response.status == 200 and response.geturl() == url
                          and json.loads(response.read(1024)) == {"ok": True})
                ok = ok and _same_unit(pid)
                if ok and pid == previous:
                    return
                previous = pid if ok else None
            else:
                previous = None
        except (OSError, ValueError, subprocess.SubprocessError):
            previous = None
        time.sleep(2)
    raise WorkerError("ROMarr health did not stabilize.")


_ROM_HUB_PIN_RE = re.compile(
    r"rom-hub @ (https://github\.com/BlizzHacker/rom-hub/archive/[0-9a-f]{40}\.tar\.gz"
    r"(?:#sha256=[0-9a-f]{64})?)"
)


def _rom_hub_pin(source: Path) -> str | None:
    """Read the pinned ROM Hub archive requirement from locks/alpine-runtime.in or Dockerfile."""
    for rel in ("locks/alpine-runtime.in", "Dockerfile"):
        candidate = source / rel
        if not candidate.is_file():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            match = _ROM_HUB_PIN_RE.search(stripped)
            if match:
                return "rom-hub @ " + match[1]
    return None


def _prepare(txn, target):
    """Fetch the official ref, verify the receipt revision, and stage code and dependencies."""
    source = txn / "source"
    _run("git", "init", str(source))
    _run("git", "fetch", "--no-tags", "--depth=1", REMOTE, target.ref,
         cwd=source, timeout=120)
    if _run("git", "rev-parse", "--verify", "FETCH_HEAD^{commit}", cwd=source) != target.revision:
        raise WorkerError("The official ref moved since the check. Check again.")
    required = ("romarr", "requirements.txt", "Dockerfile")
    optional = ("locks/alpine-runtime.in",)
    tree = _run("git", "ls-tree", "-r", target.revision, "--", *required, *optional, cwd=source)
    if not tree or any(not line.startswith(("100644 blob ", "100755 blob "))
                       for line in tree.splitlines()):
        raise WorkerError("The selected build contains unsupported file types.")
    tree_paths = {line.split("\t", 1)[1] for line in tree.splitlines() if "\t" in line}
    checkout_paths = (*required, *(path for path in optional if path in tree_paths))
    _run("git", "checkout", target.revision, "--", *checkout_paths, cwd=source)
    package = source / "romarr"
    if not (package / "auth.py").is_file():
        raise WorkerError("The selected build does not include ROMarr authentication.")
    committed_at = _run("git", "show", "-s", "--format=%cI", target.revision, cwd=source)
    version = target.tag.removeprefix("v") or "0.0.0+unknown"
    (package / "_version.py").write_text(f"__version__ = {json.dumps(version)}\n", encoding="ascii")
    (package / "_build_info.py").write_text(
        f"romarr_build_kind = {'release' if target.tag else 'development'!r}\n"
        f"romarr_source_ref = {target.ref!r}\n"
        f"romarr_source_repository = {release_controls.REPO!r}\n"
        f"romarr_source_revision = {target.revision!r}\n"
        f"romarr_source_committed_at = {committed_at!r}\n", encoding="ascii")
    venv = txn / "venv"
    _run(sys.executable, "-m", "venv", str(venv), timeout=90)
    pip = [str(venv / "bin/python"), "-m", "pip", "--isolated", "install",
           "-r", str(source / "requirements.txt")]
    if sys.version_info >= (3, 12):
        rom_hub_pin = _rom_hub_pin(source)
        if not rom_hub_pin:
            raise WorkerError("The selected build has no supported ROM Hub pin.")
        pip.append(rom_hub_pin)
    _run(*pip, timeout=720)
    _run(str(venv / "bin/python"), "-c", "import romarr.app", cwd=source, timeout=60)
    return source


def _check_queue(data):
    if data.is_symlink():
        raise WorkerError("The ROMarr state path is unsafe.")
    try:
        state = json.loads(data.read_bytes())
    except (OSError, ValueError) as exc:
        raise WorkerError("Could not read romarr.json before switching builds.") from exc
    queue = state.get("queue") if isinstance(state, dict) else None
    if not isinstance(queue, list) or any(
            not isinstance(row, dict) or row.get("state") in selfupdate.BUSY_STATES
            for row in queue):
        raise WorkerError("Downloads or imports are active, or queue state is unavailable.")


def _activate(txn, source, pid, health):
    """Swap only managed app files and restore the old files and data on failure."""
    data = ROOT / "romarr.json"
    try:
        if not _same_unit(pid):
            raise WorkerError("ROMarr changed while this build was being staged.")
        _check_queue(data)
    except WorkerError as exc:
        raise ActivationRefused(str(exc)) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise ActivationRefused("Could not verify the running ROMarr service.") from exc
    backup = txn / "previous"
    backup.mkdir(mode=0o700)
    moved = []
    installed = []
    recovery = ROOT / RECOVERY
    with recovery.open("x", encoding="utf-8") as claim:
        claim.write(str(txn) + "\n")
        claim.flush()
        os.fsync(claim.fileno())
    try:
        _run("systemctl", "stop", SERVICE, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        # A timed-out client can leave a stop job pending in systemd.
        print("The initial stop failed. Restoring the original service.", file=sys.stderr)
        _run("systemctl", "start", "--job-mode=replace", SERVICE, timeout=60)
        _health(health)
        recovery.unlink()
        raise ActivationRefused("Could not stop ROMarr. The original build is running.") from exc
    try:
        _check_queue(data)
        shutil.copy2(data, backup / data.name)
        for name in ("romarr", "requirements.txt", "Dockerfile", ".venv"):
            old = ROOT / name
            old.rename(backup / name)
            moved.append(name)
            if name == ".venv":
                old.symlink_to(txn / "venv", target_is_directory=True)
            else:
                (source / name).rename(old)
            installed.append(name)
        _run("systemctl", "start", SERVICE, timeout=60)
        _health(health)
    except BaseException as exc:
        # Do not overwrite code under a service that could not be stopped.
        _run("systemctl", "stop", SERVICE, timeout=60)
        snapshot = backup / data.name
        if snapshot.is_file() and (
                data.is_symlink() or not data.is_file() or data.read_bytes() != snapshot.read_bytes()):
            print("Automatic rollback stopped because ROMarr state changed. Both state copies were retained.",
                  file=sys.stderr)
            raise WorkerError("romarr.json changed during startup. Manual recovery required.")
        for name in reversed(installed):
            (ROOT / name).rename(txn / ("failed-" + name))
        for name in reversed(moved):
            (backup / name).rename(ROOT / name)
        if (backup / data.name).is_file():
            (backup / data.name).replace(data)
        _run("systemctl", "start", SERVICE, timeout=60)
        _health(health)
        recovery.unlink()
        if isinstance(exc, Exception):
            raise ActivationRestored("The previous build was restored.") from exc
        raise
    recovery.unlink()


def run_worker(target, pid, health, attempt_id):
    """Install exactly the checked build under the shared LXC updater lock."""
    import fcntl
    import tempfile
    from urllib.parse import urlsplit

    endpoint = urlsplit(health)
    if (not _valid(target) or os.geteuid() != 0
            or _run("systemd-detect-virt", "--container") != "lxc"
            or endpoint.hostname not in ("127.0.0.1", "::1", "localhost")):
        raise WorkerError("Invalid LXC worker identity, target, or health endpoint.")
    with os.fdopen(os.open(ROOT / LOCK, os.O_CREAT | _NOFOLLOW | os.O_RDWR, 0o600), "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(ROOT / RECOVERY):
            raise WorkerError("An interrupted LXC update needs recovery.")
        base = ROOT / STATE
        base.mkdir(mode=0o700, exist_ok=True)
        if base.is_symlink() or base.stat().st_uid != 0 or base.stat().st_mode & 0o077:
            raise WorkerError("The LXC update staging directory is unsafe.")
        txn = Path(tempfile.mkdtemp(dir=base))
        print("Preparing the checked build.", flush=True)
        try:
            source = _prepare(txn, target)
        except BaseException:
            shutil.rmtree(txn)
            raise
        print("Switching the installed build.", flush=True)
        try:
            with _import_slot(exclusive=True) as admitted:
                if not admitted:
                    raise ActivationRefused("Manual imports are active or their status is unavailable. Try again when they finish.")
                _activate(txn, source, pid, health)
        except ActivationRefused:
            shutil.rmtree(txn)
            raise
        try:
            _result("applied", attempt_id)
        except OSError:
            print("ROMarr is healthy, but the completion receipt could not be saved.", file=sys.stderr)
        print(f"ROMarr is healthy on {target.label}. Previous build retained in {txn / 'previous'}.")


if __name__ == "__main__":
    try:
        channel, tag, revision, pid, health, attempt_id = sys.argv[1:]
        if not re.fullmatch(r"[a-f0-9]{32}", attempt_id):
            raise ValueError("Invalid LXC update attempt.")
    except ValueError:
        raise SystemExit("Invalid LXC update worker arguments.") from None
    try:
        run_worker(Target(channel, tag, revision), int(pid), health, attempt_id)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        _result("restored" if isinstance(exc, ActivationRestored) else "failed", attempt_id)
        if isinstance(exc, ActivationRestored) and exc.__cause__ is not None:
            exc = exc.__cause__
        if isinstance(exc, WorkerError):
            reason = str(exc)
        elif isinstance(exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
            executable = Path(exc.cmd[0]).name
            result = f"exit status {exc.returncode}" if isinstance(exc, subprocess.CalledProcessError) else "timed out"
            reason = f"{executable} ({result})."
        else:
            reason = type(exc).__name__
        print(f"LXC update stopped: {reason}", file=sys.stderr)
        raise SystemExit(1)
