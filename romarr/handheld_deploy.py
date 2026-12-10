"""Push a projection to a handheld over SFTP with rclone.

The handheld (KNULLI, ROCKNIX, muOS, ArkOS and friends all run an SSH
server) is reached at its LAN address at home, or at a second address -- a
Tailscale name, say -- when away. Each address has its own port and an
optional ``--bwlimit`` so a push over a phone hotspot does not eat the plan.

Safety comes first because a ``sync`` deletes:

* ROMs are pushed with ``rclone sync --delete-after``, so nothing is removed
  until every copy has landed, and ``--max-delete`` stops a run that would
  remove more than the preset allows. BIOS files are pushed with ``copy``,
  which never deletes.
* Three layers of excludes protect what lives only on the device, matched in
  any case: system clutter (``.DS_Store`` and the like), the protected folder
  packs (``ports``, ``bios``, ``saves`` ...) as ``/<folder>/**`` on a ROM push
  to the device root, and the preset's own per-system patterns, with
  templates for the usual suspects (scraped media, gamelists, saves).
  ``--delete-excluded`` is never passed, so an excluded file is never
  deleted on the device either.
* A dry run lists exactly what a real run would copy and delete.

Secrets never touch a command line, where any local user could read them
from the process list: the SFTP password is obscured with ``rclone obscure``
fed on stdin, stored apart from the presets in a 0600 file, and handed to
rclone through ``RCLONE_SFTP_PASS``. The remote itself is rclone's
on-the-fly ``:sftp:`` backend configured through the environment, so
ROMarr's own rclone config and the operator's are both left alone.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable

from .handheld_profiles import ALWAYS_PROTECTED

SYSTEM_EXCLUDES = (".DS_Store", "._*", "Thumbs.db", "desktop.ini", "@eaDir/**",
                   "#recycle/**", ".stversions/**", "*.hs-tmp",
                   "/.handheld-manifest.json", "/.handheld-bios-manifest.json")

#: Ready-made per-system exclude sets an operator can tick.
EXCLUDE_TEMPLATES = {
    "media": ("**/images/**", "**/media/**", "**/videos/**", "**/manuals/**",
              "**/Imgs/**", "**/.media/**"),
    "gamelists": ("**/gamelist.xml", "**/gamelist.xml.old", "**/miyoogamelist.xml",
                  "**/*_cache*.db"),
    "saves": ("**/*.srm", "**/*.sav", "**/*.state*", "**/*.auto", "**/saves/**",
              "**/states/**"),
    "playlists": ("**/*.lpl",),
}

_HOST = re.compile(r"^[A-Za-z0-9.:_\-\[\]%]{1,253}$")
_USER = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
_BWLIMIT = re.compile(r"^(off|\d+(\.\d+)?[BKMGbkmg]?(:\d+(\.\d+)?[BKMGbkmg]?)?)$")
_SKIPPED = re.compile(r"Skipped (copy|delete|update modification time|make directory|remove directory)"
                      r" as --dry-run is set")
_TEXT_LINE = re.compile(r"^\S+ \S+ NOTICE: (.+?): Skipped (copy|delete) as --dry-run is set")


class DeployError(Exception):
    """An operator-fixable problem with a deploy preset."""


def rclone_binary() -> str:
    return shutil.which("rclone") or ""


def rclone_version() -> str:
    binary = rclone_binary()
    if not binary:
        return ""
    try:
        out = subprocess.run([binary, "version"], capture_output=True, text=True,  # noqa: S603
                             timeout=15, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    first = out.splitlines()[0] if out else ""
    return first.split()[-1] if first.startswith("rclone") else ""


def obscure(password: str) -> str:
    """rclone's reversible obscuring, done by rclone itself, password on stdin."""
    binary = rclone_binary()
    if not binary:
        raise DeployError("rclone is not installed, so the password cannot be stored")
    done = subprocess.run([binary, "obscure", "-"], input=password, capture_output=True,  # noqa: S603
                          text=True, timeout=15, check=False)
    if done.returncode != 0 or not done.stdout.strip():
        raise DeployError("rclone could not obscure the password")
    return done.stdout.strip()


class SecretStore:
    """Obscured SFTP passwords, one per deploy preset, in a 0600 file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def has(self, key: str) -> bool:
        return bool(self._load().get(key))

    def get(self, key: str) -> str:
        return str(self._load().get(key) or "")

    def set(self, key: str, obscured: str | None) -> None:
        with self._lock:
            data = self._load()
            if obscured:
                data[key] = obscured
            else:
                data.pop(key, None)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)

    def rename(self, old: str, new: str) -> None:
        if old != new and self.get(old):
            self.set(new, self.get(old))
            self.set(old, None)


def endpoint(preset: dict, which: str | None = None) -> dict:
    """The LAN or WAN address a run should use, checked."""
    which = which or preset.get("use") or "lan"
    found = (preset.get("endpoints") or {}).get(which) or {}
    host = str(found.get("host") or "").strip()
    if not host:
        raise DeployError(f"The {which.upper()} address is empty")
    if not _HOST.match(host) or host.startswith("-"):
        raise DeployError(f"{host!r} is not a host name or IP address")
    try:
        port = int(found.get("port") or 22)
    except (TypeError, ValueError):
        raise DeployError("The port must be a number") from None
    if not 0 < port < 65536:
        raise DeployError("The port must be between 1 and 65535")
    bwlimit = str(found.get("bwlimit") or "").strip()
    if bwlimit and not _BWLIMIT.match(bwlimit):
        raise DeployError(f"{bwlimit!r} is not an rclone bandwidth limit such as 2M or off")
    return {"name": which, "host": host, "port": port, "bwlimit": bwlimit}


def remote_path(preset: dict) -> str:
    path = str(preset.get("remote_path") or "").strip()
    if not path.startswith("/") or ".." in path.split("/") or "\n" in path:
        raise DeployError("The device folder must be an absolute path such as /userdata/roms")
    return path.rstrip("/") or "/"


def exclude_rules(preset: dict, protected: list[str], *, kind: str) -> list[str]:
    """Every ``--exclude`` pattern, in the order rclone should see them."""
    rules = list(SYSTEM_EXCLUDES)
    if kind == "rom":
        for pattern in [*ALWAYS_PROTECTED, *protected]:
            pattern = str(pattern).strip().strip("/")
            if pattern and "\n" not in pattern:
                rules.append(f"/{pattern}/**")
    for name in preset.get("templates") or []:
        rules.extend(EXCLUDE_TEMPLATES.get(str(name), ()))
    for system, patterns in (preset.get("excludes") or {}).items():
        system = str(system).strip().strip("/")
        for pattern in patterns or []:
            pattern = str(pattern).strip()
            if not pattern or "\n" in pattern or ".." in pattern.split("/"):
                continue
            rules.append(f"/{system}/{pattern.lstrip('/')}" if system else pattern)
    seen, out = set(), []
    for rule in rules:
        if rule not in seen:
            seen.add(rule)
            out.append(rule)
    return out


def _env(preset: dict, point: dict, password: str) -> dict:
    user = str(preset.get("user") or "").strip()
    if not _USER.match(user):
        raise DeployError("Set the SSH user name (letters, digits, dot, dash, underscore)")
    env = {k: v for k, v in os.environ.items() if not k.startswith("RCLONE_")}
    env.update({"RCLONE_SFTP_HOST": point["host"], "RCLONE_SFTP_PORT": str(point["port"]),
                "RCLONE_SFTP_USER": user, "RCLONE_CONFIG": os.devnull,
                # handhelds rarely run a shell rclone can hash with
                "RCLONE_SFTP_DISABLE_HASHCHECK": "true"})
    if password:
        env["RCLONE_SFTP_PASS"] = password
    if preset.get("known_hosts_file"):
        env["RCLONE_SFTP_KNOWN_HOSTS_FILE"] = str(preset["known_hosts_file"])
    return env


def build_command(preset: dict, *, source: Path, kind: str, protected: list[str],
                  dry_run: bool, filter_file: Path, which: str | None = None) -> tuple[list[str], dict]:
    """(argv, endpoint) for a deploy; argv carries no secret."""
    binary = rclone_binary()
    if not binary:
        raise DeployError("rclone is not installed")
    point = endpoint(preset, which)
    dest = ":sftp:" + remote_path(preset)
    verb = "sync" if kind == "rom" else "copy"
    argv = [binary, verb, str(source), dest, "--filter-from", str(filter_file),
            "--ignore-case", "--use-json-log", "-v", "--stats", "2s",
            "--stats-log-level", "NOTICE", "--transfers", "2", "--checkers", "4"]
    if kind == "rom":
        argv.append("--delete-after")
        try:
            max_delete = int(preset.get("max_delete", 200))
        except (TypeError, ValueError):
            max_delete = 200
        if max_delete >= 0:
            argv += ["--max-delete", str(max_delete)]
    if point["bwlimit"]:
        argv += ["--bwlimit", point["bwlimit"]]
    if dry_run:
        argv.append("--dry-run")
    return argv, point


def write_filter(rules: list[str]) -> Path:
    fd, name = tempfile.mkstemp(prefix="romarr-handheld-", suffix=".filter")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(f"- {rule}" for rule in rules) + "\n")
    return Path(name)


def parse_line(line: str) -> dict | None:
    """One rclone log line, as JSON or text, reduced to what the UI shows."""
    line = line.strip()
    if not line:
        return None
    try:
        data = json.loads(line)
    except ValueError:
        match = _TEXT_LINE.match(line)
        if match:
            return {"skipped": match.group(2), "object": match.group(1)}
        return {"text": line[:500]}
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("stats"), dict):
        stats = data["stats"]
        return {"stats": {k: stats.get(k) for k in ("bytes", "totalBytes", "transfers",
                                                    "totalTransfers", "deletes", "errors",
                                                    "speed", "eta")}}
    message = str(data.get("msg") or "")
    match = _SKIPPED.search(message)
    if match and data.get("object"):
        verb = match.group(1)
        if verb in ("copy", "delete"):
            return {"skipped": verb, "object": str(data["object"])}
        return None
    level = str(data.get("level") or "")
    if level in ("error", "critical"):
        return {"error": (str(data.get("object") or "") + ": " + message).strip(": ")[:500]}
    return None


def run(preset: dict, *, source: Path, kind: str, protected: list[str], password: str,
        dry_run: bool, which: str | None = None, cancel: threading.Event | None = None,
        progress: Callable[[dict], None] | None = None) -> dict:
    """Run one deploy (or its dry run) and summarise what rclone did."""
    source = Path(source)
    if not source.is_dir():
        raise DeployError(f"{source} does not exist yet; build the projection first")
    filter_file = write_filter(exclude_rules(preset, protected, kind=kind))
    try:
        argv, point = build_command(preset, source=source, kind=kind, protected=protected,
                                    dry_run=dry_run, filter_file=filter_file, which=which)
        env = _env(preset, point, password)
        copies, deletes, errors, other = [], [], [], []
        stats: dict = {}
        proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,  # noqa: S603
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, errors="replace")
        assert proc.stdout is not None
        for raw in proc.stdout:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                break
            event = parse_line(raw)
            if not event:
                continue
            if "stats" in event:
                stats = event["stats"]
                if progress:
                    progress(stats)
            elif event.get("skipped") == "copy":
                copies.append(event["object"])
            elif event.get("skipped") == "delete":
                deletes.append(event["object"])
            elif "error" in event:
                errors.append(event["error"])
            elif "text" in event and len(other) < 50:
                other.append(event["text"])
        try:
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
    finally:
        filter_file.unlink(missing_ok=True)
    cancelled = bool(cancel is not None and cancel.is_set())
    result = {"ok": code == 0 and not cancelled, "exit_code": code, "dry_run": dry_run,
              "endpoint": point["name"], "host": point["host"], "verb": argv[1],
              "stats": stats, "errors": errors[:200], "log": other[:50], "cancelled": cancelled}
    if dry_run:
        result.update({"would_copy": len(copies), "would_delete": len(deletes),
                       "copy_list": copies[:500], "delete_list": deletes[:500]})
        if deletes:
            result["warning"] = (f"A real run would delete {len(deletes)} file(s) on the device "
                                 "that are not in the projection.")
    if any("max-delete" in e.lower() or "max delete" in e.lower() for e in errors):
        result["warning"] = ("rclone stopped: the run would delete more files than this preset's "
                             "max-delete allows. Check the dry run, then raise the limit if it is right.")
    return result


def test(preset: dict, *, password: str, which: str | None = None) -> dict:
    """List the device folder, then make and remove a sentinel folder in it."""
    binary = rclone_binary()
    if not binary:
        raise DeployError("rclone is not installed")
    point = endpoint(preset, which)
    base = ":sftp:" + remote_path(preset)
    env = _env(preset, point, password)
    sentinel = f"{base.rstrip('/')}/.romarr-handheld-test-{secrets.token_hex(4)}"
    steps = []
    for label, argv in (("list", [binary, "lsf", "--max-depth", "1", base]),
                        ("write", [binary, "mkdir", sentinel]),
                        ("clean up", [binary, "rmdir", sentinel])):
        done = subprocess.run(argv + ["--contimeout", "10s", "--timeout", "20s"],  # noqa: S603
                              env=env, capture_output=True, text=True, timeout=60,
                              check=False, stdin=subprocess.DEVNULL)
        ok = done.returncode == 0
        detail = ""
        if label == "list" and ok:
            detail = f"{len([x for x in done.stdout.splitlines() if x.strip()])} entries"
        elif not ok:
            tail = (done.stderr or done.stdout).strip().splitlines()
            detail = tail[-1][:300] if tail else f"exit {done.returncode}"
        steps.append({"step": label, "ok": ok, "detail": detail})
        if not ok:
            break
    return {"ok": all(s["ok"] for s in steps) and len(steps) == 3, "endpoint": point["name"],
            "host": point["host"], "steps": steps}
