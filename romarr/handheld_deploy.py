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
  any case: system clutter (``.DS_Store`` and the like), mandatory built-in
  folders (including saves and states) at any depth and operator-protected
  root packs on a ROM push, and the preset's own per-system patterns, with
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
from .handheld_projection import BIOS_MANIFEST, BUILT_MARKER, ROM_MANIFEST, STAGE_DIR

SYSTEM_EXCLUDES = (".DS_Store", "._*", "Thumbs.db", "desktop.ini", "@eaDir/**",
                   "#recycle/**", ".stversions/**", "*.hs-tmp", f"/{STAGE_DIR}/**",
                   f"/{ROM_MANIFEST}", f"/{BIOS_MANIFEST}", f"/{BUILT_MARKER}")
#: Seconds rclone gets to stop after a cancel before it is killed.
STOP_GRACE = 10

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
_KEYTYPE = re.compile(r"^(ssh-(ed25519|rsa|dss)|ecdsa-sha2-nistp(256|384|521)|"
                      r"sk-(ssh-ed25519|ecdsa-sha2-nistp256)@openssh\.com)$")
_B64 = re.compile(r"^[A-Za-z0-9+/]{16,}={0,2}$")
_TEXT_LINE = re.compile(r"^\S+ \S+ NOTICE: (.+?): Skipped (copy|delete) as --dry-run is set")


class DeployError(Exception):
    """An operator-fixable problem with a deploy preset."""


class SecretsUnreadable(DeployError):
    """The secret store exists but cannot be read; nothing is written over it."""


def rclone_binary() -> str:
    """The rclone to run: ``$ROMARR_RCLONE`` when it names a program, then PATH.

    The same order Cloud Storage uses, so one install serves both.
    """
    configured = os.environ.get("ROMARR_RCLONE", "")
    if configured and os.path.isfile(configured) and os.access(configured, os.X_OK):
        return configured
    return shutil.which("rclone") or ""


def max_delete(preset: dict) -> int:
    """The preset's ``--max-delete`` cap: a whole number, 0 or more."""
    raw = preset.get("max_delete", 200)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    raise DeployError("max-delete must be a whole number, 0 or more")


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
        """The stored secrets; a missing file is an empty store.

        Any other failure raises ``SecretsUnreadable``: saving one password
        over a file that could not be read would wipe every other one.
        """
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise SecretsUnreadable(f"{self.path} cannot be read ({exc.strerror or exc}); "
                                    "fix its permissions, then try again") from None
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:  # bad UTF-8 (UnicodeDecodeError) or bad JSON
            data = None
        if not isinstance(data, dict):
            raise SecretsUnreadable(f"{self.path} is damaged; move it aside to start over "
                                    "(saved passwords will need entering again)")
        return data

    def problem(self) -> str:
        try:
            self._load()
        except SecretsUnreadable as exc:
            return str(exc)
        return ""

    def has(self, key: str) -> bool:
        try:
            return bool(self._load().get(key))
        except SecretsUnreadable:
            return False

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
            # mkstemp makes the file 0600 already; the chmod below only
            # repeats that where the platform has it (os.fchmod is POSIX-only
            # before Python 3.13).
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".secrets-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    if hasattr(os, "fchmod"):
                        os.fchmod(handle.fileno(), 0o600)
                    json.dump(data, handle)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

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
        # Match the local projection: built-ins apply at every depth, whereas
        # operator-defined packs apply to the destination root only.
        for pattern in ALWAYS_PROTECTED:
            rules.extend((f"/{pattern}/**", f"**/{pattern}/**"))
        for pattern in protected:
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
    return env


def host_keys(preset: dict, point: dict) -> str:
    """The known_hosts lines that pin this endpoint's SSH server key.

    A password is only ever sent to a server whose key matches, so a
    look-alike on the network cannot collect it. The preset holds one or more
    ``ssh-keyscan``-style lines (``host key-type base64-key``); a line for the
    host itself (or ``[host]:port``) is required for the endpoint in use.
    """
    text = str(((preset.get("endpoints") or {}).get(point["name"]) or {}).get("host_key")
               or preset.get("known_hosts") or "").strip()
    if not text:
        raise DeployError(f"Add the handheld's SSH host key for the {point['name'].upper()} "
                          "address (run ssh-keyscan on it, or copy its line from known_hosts)")
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3 or not _KEYTYPE.match(parts[1]) or not _B64.match(parts[2]):
            raise DeployError("Each host key line must look like: host ssh-ed25519 AAAA...")
        lines.append(" ".join(parts[:3]))
    if not lines:
        raise DeployError("The SSH host key is empty")
    host = point["host"]
    names = {host, f"[{host}]:{point['port']}"}
    if not any(names & set(line.split()[0].split(",")) or line.split()[0].startswith("|1|")
               for line in lines):
        raise DeployError(f"None of the host key lines is for {host}; "
                          f"add one that starts with {host}")
    return "\n".join(lines) + "\n"


def _trust_file(preset: dict, point: dict) -> Path:
    """A private known_hosts file for one rclone run; the caller removes it."""
    content = host_keys(preset, point)
    fd, name = tempfile.mkstemp(prefix="romarr-handheld-", suffix=".known_hosts")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    return Path(name)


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
        argv += ["--delete-after", "--max-delete", str(max_delete(preset))]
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


def _stop(proc: subprocess.Popen) -> int:
    """Ask rclone to stop, kill it if it does not, and reap it."""
    if proc.poll() is None:
        proc.terminate()
        try:
            return proc.wait(timeout=STOP_GRACE)
        except subprocess.TimeoutExpired:
            proc.kill()
    return proc.wait()


def run(preset: dict, *, source: Path, kind: str, protected: list[str], password: str,
        dry_run: bool, which: str | None = None, cancel: threading.Event | None = None,
        progress: Callable[[dict], None] | None = None) -> dict:
    """Run one deploy (or its dry run) and summarise what rclone did.

    rclone is always stopped and reaped before this returns, whether the run
    ends, is cancelled (watched apart from its log, so a quiet rclone still
    stops) or something here raises.
    """
    source = Path(source)
    if not source.is_dir():
        raise DeployError(f"{source} does not exist yet; build the projection first")
    if kind == "rom" and not dry_run and not (source / BUILT_MARKER).is_file():
        # A push mirrors the folder and deletes what is not in it, so it
        # needs a projection that finished: not one that failed or was stopped.
        raise DeployError(f"{source.name} has no complete build: the last apply failed, was "
                          "stopped or has not run. Apply the projection again, then push.")
    point = endpoint(preset, which)
    filter_file = write_filter(exclude_rules(preset, protected, kind=kind))
    trust = None
    proc = None
    try:
        argv, point = build_command(preset, source=source, kind=kind, protected=protected,
                                    dry_run=dry_run, filter_file=filter_file, which=which)
        env = _env(preset, point, password)
        trust = _trust_file(preset, point)
        env["RCLONE_SFTP_KNOWN_HOSTS_FILE"] = str(trust)
        copies, deletes, errors, other = [], [], [], []
        stats: dict = {}
        proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE,  # noqa: S603
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, errors="replace")
        assert proc.stdout is not None
        done = threading.Event()
        if cancel is not None:
            running = proc

            def watch():
                # Stops rclone on cancel without relying on its output: if it
                # ignores SIGTERM and keeps stdout open, it is killed after
                # STOP_GRACE, which also ends the read loop below.
                while not done.is_set():
                    if cancel.wait(0.5):
                        _stop(running)
                        return

            threading.Thread(target=watch, name="handheld-deploy-cancel", daemon=True).start()
        try:
            for raw in proc.stdout:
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
        finally:
            done.set()
        try:
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            code = _stop(proc)
    finally:
        if proc is not None and proc.poll() is None:
            _stop(proc)
        filter_file.unlink(missing_ok=True)
        if trust is not None:
            trust.unlink(missing_ok=True)
    cancelled = bool(cancel is not None and cancel.is_set())
    result = {"ok": code == 0 and not cancelled, "exit_code": code, "dry_run": dry_run,
              "endpoint": point["name"], "host": point["host"], "verb": argv[1],
              "stats": stats, "errors": errors[:200], "error_count": len(errors),
              "log": other[:50], "cancelled": cancelled}
    if dry_run:
        result.update({"would_copy": len(copies), "would_delete": len(deletes),
                       "copy_list": copies[:500], "delete_list": deletes[:500],
                       "lists_cut": len(copies) > 500 or len(deletes) > 500})
        if deletes:
            result["warning"] = (f"A real run would delete {len(deletes)} file(s) on the device "
                                 "that are not in the projection.")
    if any("max-delete" in e.lower() or "max delete" in e.lower() for e in errors):
        result["warning"] = ("rclone stopped at this preset's max-delete limit. It may already "
                             "have deleted up to that many files: the limit caps a run, it does "
                             "not check first. Look at a dry run, then raise the limit if it is right.")
    return result


def test(preset: dict, *, password: str, which: str | None = None) -> dict:
    """List the device folder, then make and remove a sentinel folder in it."""
    binary = rclone_binary()
    if not binary:
        raise DeployError("rclone is not installed")
    point = endpoint(preset, which)
    base = ":sftp:" + remote_path(preset)
    env = _env(preset, point, password)
    trust = _trust_file(preset, point)
    env["RCLONE_SFTP_KNOWN_HOSTS_FILE"] = str(trust)
    sentinel = f"{base.rstrip('/')}/.romarr-handheld-test-{secrets.token_hex(4)}"
    steps = []
    try:
        for label, argv in (("list", [binary, "lsf", "--max-depth", "1", base]),
                            ("write", [binary, "mkdir", sentinel]),
                            ("clean up", [binary, "rmdir", sentinel])):
            try:
                done = subprocess.run(argv + ["--contimeout", "10s", "--timeout", "20s"],  # noqa: S603
                                      env=env, capture_output=True, text=True, timeout=60,
                                      check=False, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                steps.append({"step": label, "ok": False, "detail": "timed out after 60s"})
                break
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
    finally:
        trust.unlink(missing_ok=True)
    return {"ok": all(s["ok"] for s in steps) and len(steps) == 3, "endpoint": point["name"],
            "host": point["host"], "steps": steps}
