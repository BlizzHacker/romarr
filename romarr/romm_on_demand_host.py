"""Local-only ROMarr capability wrapping the trusted native host adapter."""
from __future__ import annotations

import os
import re
import secrets
import ssl
import stat
import sys
import threading
from urllib.parse import urlsplit

from . import romm_on_demand as demand

CONFIG_FIELDS = ("LIBRARY_ID", "SERVER", "USERNAME", "PASSWORD_FILE", "NATIVE_LIBRARY", "NATIVE_SHA256")


def direct_local_requested(env) -> bool:
    """Require explicit opt-in on a supported dedicated Linux backend."""
    return (sys.platform == "linux" and env.get("ROMARR_ON_DEMAND_ENABLED") == "1"
            and env.get("ROMARR_ON_DEMAND_DIRECT_LOCAL") == "1")


def config(env):
    if not direct_local_requested(env):
        return None
    result = {key: str(env.get("ROMARR_ON_DEMAND_" + key) or "") for key in CONFIG_FIELDS}
    if not all(result.values()):
        return None
    try:
        result["SERVER"] = demand._origin(result["SERVER"])
    except (ValueError, demand.OnDemandError):
        return None
    if not os.path.isabs(result["PASSWORD_FILE"]):
        return None
    return result


def read_password(path):
    """Read an owner-only local secret, never a browser or plugin value."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise demand.OnDemandError("RomM secret must be an owner-only regular file")
        value = source.read(1025)
        if not 0 < len(value) <= 1024:
            raise demand.OnDemandError("Invalid RomM secret length")
        return value.decode("utf-8").rstrip("\r\n")


def browser_allowed(*, connection, server, peer, headers, interactive_admin, mutation=False):
    """Require negotiated TLS and the exact IPv4 loopback browser endpoint."""
    if (not isinstance(connection, ssl.SSLSocket) or not connection.version()
            or not interactive_admin or server[0] != "127.0.0.1" or peer != "127.0.0.1"):
        return False
    host = f"127.0.0.1:{server[1]}"
    if headers.get_all("Host", []) != [host]:
        return False
    forwarded = ("forwarded", "x-forwarded-", "x-real-ip", "via", "remote-user",
                 "remote-groups", "remote-email", "remote-name", "x-auth-", "x-authentik-",
                 "x-authelia-", "authorization", "x-api-key", "cf-access-")
    if any(key.lower().startswith(forwarded) for key in headers):
        return False
    if headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
        return False
    if mutation:
        return headers.get_all("Origin", []) == [f"https://{host}"]
    return True


def select_game(settings, libraries, library_cache, game_id, library_id):
    if library_id != settings["LIBRARY_ID"] or not re.fullmatch(r"[1-9][0-9]{0,19}", game_id):
        return None
    profiles = [cfg for cfg, _ in libraries
                if str(cfg.get("id") or cfg.get("romarr_id") or "") == library_id
                and str(cfg.get("type") or "").lower() == "romm"]
    if len(profiles) != 1:
        return None
    try:
        origin = demand._origin(str(profiles[0].get("url") or ""))
    except (ValueError, demand.OnDemandError):
        return None
    # Origin comparison includes scheme, hostname and effective port.
    def key(value):
        parsed = urlsplit(value)
        return parsed.scheme, parsed.hostname, parsed.port or 443
    if key(origin) != key(settings["SERVER"]):
        return None
    matched = [row for row in library_cache
               if row.library_id == library_id and str(row.id) == game_id and row.origin == "local"]
    return matched[0] if len(matched) == 1 else None


class Launch:
    """One desktop job, visible only to its creating session and selected game."""
    def __init__(self):
        self._lock = threading.Lock()
        self._state = "idle"
        self._owner = ()
        self._job = ""

    def status(self, owner, job=""):
        with self._lock:
            if self._owner != owner or (job and self._job != job):
                return None if job else {"state": "idle"}
            return {"state": self._state, "job_id": self._job}

    def submit(self, owner, work):
        with self._lock:
            if self._state == "active":
                return None
            self._state = "active"
            self._owner = owner
            self._job = job = secrets.token_urlsafe(24)

        def run():
            try:
                state = "finished" if work() == 0 else "failed"
            except Exception:  # noqa: BLE001 - opaque result; never include credentials/paths
                state = "failed"
            with self._lock:
                self._state = state

        try:
            threading.Thread(target=run, daemon=True, name="romm-on-demand-launch").start()
        except RuntimeError:
            with self._lock:
                self._state = "failed"
            return None
        return job
