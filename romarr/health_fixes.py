"""One-click repairs offered by the Health page.

The rule for what may be a button is deliberately narrow:

* **Safe** fixes only repeat something the operator could already do by hand
  and that changes nothing they would miss: test a connection again, run a
  scheduled task now, take a backup, clear an update lock that is *provably*
  stale. They run on one click.
* **Destructive** fixes (today: releasing an update lock that a failed update
  left on purpose) need two things before they do anything: an explicit
  `confirm`, and a backup of the settings file that is less than a day old.
  Neither is implied by the other.

Every fix answers `{"ok": bool, "message": str}` and may add keys. A refusal is
an ordinary answer, never an exception, because the page shows the message.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import selfupdate, update_safety
from .support_bundle import scrub_text
from .store import StateUnreadable

log = logging.getLogger(__name__)

#: An update lock with nothing in it, older than this, was never handed to a
#: worker: the process that took it died between creating the directory and
#: writing the claim. Younger than this it may simply be starting.
STALE_LOCK_SECONDS = 600
#: A backup older than this does not count as "existing" for a destructive fix.
BACKUP_MAX_AGE_SECONDS = 24 * 3600
BACKUPS_KEPT = 10

#: Fix kinds that need `confirm` and a fresh backup.
DESTRUCTIVE = frozenset({"release-update-lock"})


def refusal(message: str, **extra) -> dict:
    return {"ok": False, "message": message, **extra}


# --- backups ----------------------------------------------------------------

def backup_dir(service) -> Path:
    """Where Health backups live: beside the settings file, owner-only."""
    return service.store.path.parent / "backups"


def latest_backup(service, *, raise_on_error: bool = False) -> Path | None:
    """Find the newest backup; optionally distinguish read errors from absence."""
    try:
        # glob() can suppress filesystem errors, which would make an unreadable
        # directory look empty. Only a missing directory is known absence.
        try:
            entries = list(backup_dir(service).iterdir())
        except FileNotFoundError:
            return None
        files = sorted((p for p in entries if p.match("romarr-*.json.bak")),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        if raise_on_error:
            raise
        return None
    return files[0] if files else None


def backup_age_seconds(service, *, raise_on_error: bool = False) -> float | None:
    """Return the backup age, failing closed by default for destructive fixes."""
    newest = latest_backup(service, raise_on_error=raise_on_error)
    if newest is None:
        return None
    try:
        return max(0.0, time.time() - newest.stat().st_mtime)
    except OSError:
        if raise_on_error:
            raise
        return None


def create_backup(service, _arg: str = "") -> dict:
    """Save the current state without including any separate encryption key."""
    source = Path(service.store.path)
    encrypted = getattr(service.store, "state_crypto", None) is not None
    # In a database, `romarr.json` is only what was there before the move.
    in_database = not encrypted and getattr(service.store, "database", None) is not None
    try:
        snapshot = (service.store.encrypted_snapshot() if encrypted else
                    service.store.document_text() if in_database else None)
    except (OSError, StateUnreadable):
        return refusal("The encrypted state could not be read or authenticated; no backup was made.")
    if not (snapshot or source.is_file()) or (encrypted and not snapshot):
        return refusal("There is no persisted state yet, so there is nothing to back up.")
    target_dir = backup_dir(service)
    tmp = None
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(target_dir, 0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = target_dir / f"romarr-{stamp}.json.bak"
        if snapshot:
            fd, tmp = tempfile.mkstemp(dir=target_dir, prefix=".backup-")
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(snapshot)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, target)
            tmp = None
        else:
            shutil.copy2(source, target)
        os.utime(target, None)
        os.chmod(target, 0o600)
        old = sorted(target_dir.glob("romarr-*.json.bak"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in old[BACKUPS_KEPT:]:
            stale.unlink(missing_ok=True)
    except OSError as exc:
        return refusal(f"The backup could not be written ({exc.__class__.__name__}). "
                       "Check that the data folder is writable.")
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    note = (" This encrypted snapshot requires the original key, which is not included."
            if encrypted else "")
    return {"ok": True, "message": f"Backup saved as {target.name} in the data folder.{note}",
            "backup": target.name, "encrypted": encrypted,
            "contains_encryption_key": False}


# --- the update lock --------------------------------------------------------

def update_lock_dir(service, env=None) -> Path | None:
    """The self-update lock directory for this install, or None when this
    install is not updated through git (containers, Android, bare copies).
    `env` is the already-detected install, to avoid detecting it twice."""
    env = env or selfupdate.detect()
    if env.kind != "git" or not env.repo:
        return None
    try:
        gitdir = update_safety._cmd("git", "rev-parse", "--absolute-git-dir",
                                    cwd=Path(env.repo))
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(gitdir) / update_safety.LOCK_NAME


def unit_active(run_id: str) -> bool | None:
    """Whether the update worker for `run_id` is still running under systemd;
    None when that cannot be determined."""
    try:
        done = subprocess.run(
            ["systemctl", "is-active", "romarr-selfupdate-" + run_id[:16]],
            capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() in ("active", "activating", "reloading")


def inspect_update_lock(lock: Path | None, *, now: float | None = None,
                        active=None) -> dict:
    """What state the update lock is in.

    `absent`    nothing to do.
    `reserving` created moments ago, empty: an update is starting.
    `stale`     empty and older than STALE_LOCK_SECONDS: no worker was ever
                handed it, so removing it cannot interrupt anything.
    `running`   a worker holds it and systemd says it is alive.
    `recovery`  a worker claimed it and systemd says it is gone. The updater
                leaves the lock in place after a failure on purpose, so
                someone looks at the log before another update starts.
    `unknown`   a worker claimed the lock and systemd could not be asked. Never
                treated as gone: it is left alone.
    """
    active = active or unit_active
    if lock is None:
        return {"state": "absent"}
    try:
        info = lock.lstat()
    except FileNotFoundError:
        return {"state": "absent"}
    except OSError:
        return {"state": "recovery", "reason": "the lock cannot be read"}
    if not lock.is_dir():
        return {"state": "recovery", "reason": "the lock is not a directory"}
    age = (time.time() if now is None else now) - info.st_mtime
    try:
        names = {p.name for p in lock.iterdir()}
    except OSError:
        return {"state": "recovery", "reason": "the lock cannot be listed"}
    if not names:
        state = "stale" if age >= STALE_LOCK_SECONDS else "reserving"
        return {"state": state, "age_seconds": int(age)}
    run_id = ""
    try:
        run_id = (lock / "run_id").read_text(encoding="ascii").strip()
    except OSError:
        pass
    if not run_id:
        return {"state": "recovery", "age_seconds": int(age),
                "reason": "the lock holds files but no worker was ever recorded"}
    alive = active(run_id)
    if alive:
        return {"state": "running", "age_seconds": int(age)}
    if alive is None:
        return {"state": "unknown", "age_seconds": int(age),
                "reason": "the service manager could not be asked about the worker"}
    return {"state": "recovery", "age_seconds": int(age),
            "reason": "an update worker claimed the lock and is no longer running"}


def _clear_stale_lock(service, _arg: str = "") -> dict:
    lock = update_lock_dir(service)
    state = inspect_update_lock(lock)
    if state["state"] == "absent":
        return {"ok": True, "message": "There is no update lock to clear."}
    if state["state"] != "stale":
        return refusal(
            f"The update lock is not provably stale ({state['state']}); "
            "it was left alone.", state=state["state"])
    try:
        lock.rmdir()
    except OSError as exc:
        return refusal(f"The empty lock could not be removed ({exc.__class__.__name__}).")
    return {"ok": True, "message": "Cleared a stale update lock. Updates can run again."}


_release_guard = threading.Lock()


def _identity(path) -> tuple | None:
    """Which directory this is (device and inode) and which worker it names."""
    try:
        info = Path(path).lstat()
        run_id = (Path(path) / "run_id").read_text(encoding="ascii").strip() \
            if (Path(path) / "run_id").exists() else ""
    except OSError:
        return None
    return (info.st_dev, info.st_ino, run_id)


def _release_update_lock(service, _arg: str = "") -> dict:
    """Release a failed update's lock without racing a new updater.

    The directory is first renamed away, which is atomic: from that instant a
    new update can reserve a fresh lock under the old name, and nothing here
    can touch it. The renamed copy is then checked again, and put back if it
    turned out not to be a dead worker's.
    """
    if not _release_guard.acquire(blocking=False):
        return refusal("Another release is already in progress.")
    try:
        lock = update_lock_dir(service)
        inspected = _identity(lock)
        state = inspect_update_lock(lock)
        if state["state"] != "recovery":
            return refusal(f"Nothing to release: the update lock is {state['state']}.",
                           state=state["state"])
        claimed = lock.with_name(f"{lock.name}.releasing-{uuid.uuid4().hex[:8]}")
        try:
            os.rename(lock, claimed)
        except OSError as exc:
            return refusal(f"The lock could not be claimed ({exc.__class__.__name__}); "
                           "it may have just been released or restarted.")
        again = inspect_update_lock(claimed)
        if _identity(claimed) != inspected:
            # Not the directory that was inspected: someone else's claim took
            # the name between the check and the rename.
            again = {"state": "changed"}
        if again["state"] != "recovery":
            try:
                os.rename(claimed, lock)
            except OSError:
                log.warning("update lock %s could not be put back", claimed.name)
            return refusal("The lock changed while it was being released, so it "
                           "was left alone.", state=again["state"])
        try:
            shutil.rmtree(claimed)
        except OSError as exc:
            return refusal(f"The lock could not be removed ({exc.__class__.__name__}); "
                           "remove it by hand after reading the update log.")
        return {"ok": True,
                "message": "Released the update lock. Read the update log before "
                           "updating again; the checkout may need attention."}
    finally:
        _release_guard.release()


# --- re-tests and retries ---------------------------------------------------

def _answer(result: dict, okay: str) -> dict:
    ok = bool(result.get("ok"))
    text = str(result.get("message") or (okay if ok else "The test failed."))
    return {"ok": ok, "message": scrub_text(text)}


def _retest_client(service, arg: str) -> dict:
    cfg = service.store.get_item("download_clients", arg)
    if not cfg:
        return refusal("That download client is no longer configured.")
    return _answer(service.test_client(cfg), "Connected.")


def _retest_library(service, arg: str) -> dict:
    for cfg, _backend in getattr(service, "game_libraries", []) or []:
        mine = str(cfg.get("id") or "")
        if mine == arg or (arg == "default" and cfg.get("is_default")):
            return _answer(service.test_library(cfg), "Connected.")
    return refusal("That library is no longer configured.")


def prowlarr_config(service) -> dict | None:
    cfg = getattr(service.prowlarr, "_config", None)
    url = str(service.store.settings.get("_prowlarr_url")
              or getattr(cfg, "base_url", "") or "")
    key = str(getattr(cfg, "api_key", "") or "")
    return {"type": "prowlarr", "url": url, "api_key": key} if url and key else None


def _retest_indexer(service, arg: str) -> dict:
    cfg = (prowlarr_config(service) if arg == "prowlarr"
           else service.store.get_item("indexers", arg))
    if not cfg:
        return refusal("That search source is no longer configured.")
    return _answer(service.test_indexer(cfg), "Connected.")


def _retest_metadata(service, arg: str) -> dict:
    from .metadata import PROVIDERS
    cfg = service.store.get_item("metadata_providers", arg)
    spec = PROVIDERS.get(str((cfg or {}).get("type") or "").lower())
    if not cfg or spec is None:
        return refusal("That metadata provider is no longer configured.")
    try:
        info = (spec["lookup"](cfg, "Chrono Trigger", {"platform": "snes"})
                if spec.get("context") else spec["lookup"](cfg, "Chrono Trigger"))
    except Exception as exc:  # noqa: BLE001 - the answer is the exception class
        return refusal(f"The lookup failed ({exc.__class__.__name__}).")
    if getattr(info, "found", False):
        return {"ok": True, "message": "The provider answered; the key works."}
    return refusal("The provider answered but found nothing; check the key.")


def _retry_task(service, arg: str) -> dict:
    """Run a task the way the Tasks page's Run button does.

    That path (`run_command`) gives `UpdateCheck` manual semantics, so a
    retry here can never install an update by itself. Tasks it does not know
    fall back to the scheduler's own run.
    """
    if arg == "Decompress":
        # The Tasks page only ever previews this one; a real extraction is
        # started by an API call that names its directory.
        result = service.decompress_batch("", delete_originals=False, dry_run=True)
    else:
        result = service.run_command(arg)
    if str(result.get("error", "")).startswith("unknown command"):
        described = service.scheduler.run_now(arg)
        if described is None:
            return refusal("That task does not exist.")
        if described.get("last_error"):
            return refusal(scrub_text(described["last_error"]))
        return {"ok": True, "message": scrub_text(described.get("last_result") or "Done.")}
    if result.get("error") or result.get("ok") is False:
        return refusal(scrub_text(str(result.get("error") or result.get("message")
                                      or "The task did not run.")))
    return {"ok": True, "message": scrub_text(str(result.get("message") or "Done."))}


HANDLERS = {
    "retest-client": _retest_client,
    "retest-library": _retest_library,
    "retest-indexer": _retest_indexer,
    "retest-metadata": _retest_metadata,
    "retry-task": _retry_task,
    "create-backup": create_backup,
    "clear-update-lock": _clear_stale_lock,
    "release-update-lock": _release_update_lock,
}


def apply_fix(service, fix_id: str, *, confirm: bool = False) -> dict:
    """Run one fix by id (`kind` or `kind:argument`)."""
    kind, _, arg = str(fix_id or "").partition(":")
    handler = HANDLERS.get(kind)
    if handler is None:
        return refusal("That fix is not one ROMarr offers.")
    if kind in DESTRUCTIVE:
        if not confirm:
            return refusal("This repair changes things that cannot be put back "
                           "automatically. Confirm it to continue.",
                           needs_confirmation=True)
        age = backup_age_seconds(service)
        if age is None or age > BACKUP_MAX_AGE_SECONDS:
            return refusal("Make a backup first (less than a day old). Use "
                           "\"Back up settings\" on this page, then confirm again.",
                           needs_backup=True)
    try:
        return handler(service, arg)
    except Exception as exc:  # noqa: BLE001 - a fix must answer, not crash the page
        log.warning("health fix %s failed: %s", kind, exc.__class__.__name__)
        return refusal(f"The fix failed ({exc.__class__.__name__}).")
