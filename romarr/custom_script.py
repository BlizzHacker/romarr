"""Host-provisioned, narrowly scoped notification hooks for Linux."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import threading
import time

from .platforms import by_slug

log = logging.getLogger(__name__)

KIND = "custom-script"
LABEL = "Custom Script (host-managed)"
EVENTS = frozenset({"grab", "import", "failure"})
TEST_EVENT = "test"
MAX_SCRIPT_BYTES = 2 * 1024 * 1024
TIMEOUT = 5
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class ReviewedScriptError(ValueError):
    """A locally provisioned script did not pass a safety check."""


def from_env(env, data_path: Path, *, auth_enabled: bool):
    """Load a pinned filename from the adjacent scripts directory, never web settings."""
    if env.get("ROMARR_CUSTOM_SCRIPT_ENABLED") != "1":
        return None, "Disabled; enable it from the host environment."
    if not auth_enabled:
        return None, "Local scripts require ROMarr authentication."
    if not sys.platform.startswith("linux") or os.open not in os.supports_dir_fd or not hasattr(os, "waitid"):
        return None, "Local scripts are supported only on Linux."
    if os.geteuid() == 0:
        return None, "Local scripts require an unprivileged ROMarr service account."
    name = str(env.get("ROMARR_CUSTOM_SCRIPT_NAME") or "")
    checksum = str(env.get("ROMARR_CUSTOM_SCRIPT_SHA256") or "")
    topics = str(env.get("ROMARR_CUSTOM_SCRIPT_EVENTS") or "grab,import,failure")
    events = frozenset(topic.strip() for topic in topics.split(",") if topic.strip())
    if not _NAME.fullmatch(name) or not _DIGEST.fullmatch(checksum):
        return None, "Set a local script basename and its lowercase SHA-256."
    if not events or not events <= EVENTS:
        return None, "Choose grab, import, or failure in the host event list."
    return ScriptRunner(Path(data_path).resolve().parent / "scripts", name, checksum, events), ""


def _meta(st):
    """Detect file changes while obtaining the digest."""
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class ScriptRunner:
    """One opt-in local executable, with one active process and no backlog."""

    def __init__(self, root: Path, name: str, checksum: str, events=EVENTS):
        if not _NAME.fullmatch(name) or not _DIGEST.fullmatch(checksum):
            raise ReviewedScriptError("The local filename or SHA-256 is invalid.")
        self.root, self.name, self.checksum = root, name, checksum
        self.events = frozenset(events)
        self._reserved = threading.Lock()
        self._stuck: subprocess.Popen | None = None

    def _reviewed_fd(self) -> int:
        """Open, inspect and hash the exact inode that will be executed."""
        try:
            folder = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise ReviewedScriptError("The fixed scripts directory is missing or unsafe.") from None
        fd = None
        try:
            root_stat = os.fstat(folder)
            if root_stat.st_uid not in (0, os.geteuid()) or root_stat.st_mode & 0o022:
                raise ReviewedScriptError("The scripts directory must be operator-owned and not group/world writable.")
            fd = os.open(self.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                    or before.st_uid not in (0, os.geteuid())
                    or before.st_mode & (0o222 | stat.S_ISUID | stat.S_ISGID)
                    or not before.st_mode & 0o111
                    or not 0 < before.st_size <= MAX_SCRIPT_BYTES):
                raise ReviewedScriptError("The script must be a small, read-only regular executable without links or set-ID bits.")
            if os.fstatvfs(fd).f_flag & getattr(os, "ST_NOEXEC", 8):
                raise ReviewedScriptError("The script filesystem is mounted noexec.")
            digest = hashlib.sha256()
            remaining = MAX_SCRIPT_BYTES
            while data := os.read(fd, min(65536, remaining + 1)):
                digest.update(data)
                remaining -= len(data)
                if remaining < 0:
                    raise ReviewedScriptError("The script exceeded the byte limit.")
            if (_meta(before) != _meta(os.fstat(fd))
                    or not hmac.compare_digest(digest.hexdigest(), self.checksum)):
                raise ReviewedScriptError("The script does not match the locally approved SHA-256.")
            os.lseek(fd, 0, os.SEEK_SET)
            reviewed, fd = fd, None
            return reviewed
        except OSError:
            raise ReviewedScriptError("The locally configured script is unavailable.") from None
        finally:
            if fd is not None:
                os.close(fd)
            os.close(folder)

    @staticmethod
    def _environment(event: str, platform: str) -> dict[str, str]:
        """No inherited environment, URLs, IDs, filenames, titles or message bodies."""
        found = by_slug(platform) if isinstance(platform, str) and len(platform) <= 64 else None
        return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                "ROMARR_EVENT_TYPE": event, "ROMARR_PLATFORM": found.slug if found else ""}

    @staticmethod
    def _kill_group(proc) -> None:
        """Stop the process session without running a shell."""
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def _execute(self, event: str, platform: str) -> tuple[bool, str]:
        """Execute the checked inode, discard output, and supervise its process group."""
        fd = self._reviewed_fd()
        try:
            # Explicitly use the opened inode. Renaming an approved path
            # after verification cannot change what the child executes.
            proc = subprocess.Popen(
                [f"/proc/self/fd/{fd}"], cwd="/", env=self._environment(event, platform),
                shell=False, close_fds=True, pass_fds=(fd,), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        finally:
            os.close(fd)
        deadline = time.monotonic() + TIMEOUT
        exited = False
        try:
            while (left := deadline - time.monotonic()) > 0:
                # Keep an exited leader unreaped until after group cleanup.
                # Its PID then cannot be reused by an unrelated process group.
                if os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                    exited = True
                    break
                time.sleep(min(0.025, left))
        finally:
            self._kill_group(proc)
            try:
                code = proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                # Kernel I/O can delay even SIGKILL; refuse another start
                # until the original process has actually left.
                self._stuck = proc
                code = None
        if not exited or code is None:
            log.warning("Custom Script timed out (%s)", event)
            return False, "The script exceeded its time limit."
        log.info("Custom Script finished (%s), exit code %d", event, code)
        return (code == 0, f"The script exited with code {code}.")

    def submit(self, event: str, platform: str = "", *, test: bool = False):
        """Queue one vetted event, or await the bounded local-administrator test."""
        if event not in self.events and not (test and event == TEST_EVENT):
            return None
        if test and event != TEST_EVENT:
            return None
        if not self._reserved.acquire(blocking=False):
            return False, "The local script is busy; no new process was started."
        if self._stuck is not None and self._stuck.poll() is None:
            self._reserved.release()
            return False, "A timed-out local process has not exited."
        self._stuck = None
        done = threading.Event()
        result = []

        def worker():
            try:
                result.append(self._execute(event, platform))
            except ReviewedScriptError as err:
                log.warning("Custom Script refused (%s): %s", event, err)
                result.append((False, str(err)))
            except Exception as err:  # noqa: BLE001 - optional notifications never break the app
                log.warning("Custom Script failed (%s): %s", event, type(err).__name__)
                result.append((False, "The local script could not run."))
            finally:
                self._reserved.release()
                done.set()

        try:
            threading.Thread(target=worker, name="romarr-custom-script", daemon=True).start()
        except RuntimeError:
            self._reserved.release()
            return False, "The local script worker could not start."
        if not test:
            return True, "Queued one local script notification."
        if done.wait(timeout=TIMEOUT + 1.5):
            return result[0]
        return False, "Timed out waiting for the local script worker."
