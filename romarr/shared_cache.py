"""An optional Redis (or Valkey, KeyDB, Dragonfly) cache shared across restarts.

ROMarr's lookups to metadata services are cached in memory, so a restart, or a
second ROMarr pointed at the same library, asks IGDB and the rest again from
scratch. With a Redis address in Settings > General, those answers are kept in
Redis instead and survive restarts and are shared between instances.

The Redis protocol (RESP) is small, so this speaks it over a plain socket
rather than adding a client library: GET, SET with an expiry, DEL, PING and
AUTH are all ROMarr needs. Everything is best effort. If Redis is down, slow or
misconfigured, each call quietly falls back to the in-memory cache and the
Status page says why; a cache must never be the reason a page fails.
"""

from __future__ import annotations

import json
import socket
import ssl
import threading
import time
from collections import OrderedDict
from urllib.parse import unquote, urlsplit

PREFIX = "romarr:"
MEMORY_LIMIT = 2000
CONNECT_TIMEOUT = 2.0
IO_TIMEOUT = 2.0
#: After a failure, wait this long before trying Redis again.
RETRY_AFTER = 30.0


class RedisError(RuntimeError):
    """Redis refused a command or could not be reached."""


def parse_redis_url(raw: str) -> dict:
    """host, port, db, tls and username from redis:// or rediss:// URLs."""
    text = str(raw or "").strip()
    parts = urlsplit(text)
    if parts.scheme not in ("redis", "rediss") or not parts.hostname:
        raise ValueError("Redis address must look like redis://host:6379/0")
    try:
        port = parts.port or 6379
    except ValueError:
        raise ValueError("Redis port must be a number") from None
    db_text = parts.path.lstrip("/") or "0"
    if not db_text.isdigit():
        raise ValueError("Redis database must be a number, e.g. redis://host:6379/0")
    return {"host": parts.hostname, "port": port, "db": int(db_text),
            "tls": parts.scheme == "rediss",
            "username": unquote(parts.username or ""),
            # A password in the URL works, but Settings has its own field so
            # the address can be shown without it.
            "password": unquote(parts.password or "")}


def encode_command(*args) -> bytes:
    """One RESP array of bulk strings."""
    out = [b"*%d\r\n" % len(args)]
    for arg in args:
        data = arg if isinstance(arg, bytes) else str(arg).encode("utf-8")
        out.append(b"$%d\r\n%s\r\n" % (len(data), data))
    return b"".join(out)


class _Reader:
    """Reads RESP replies from a socket file."""

    def __init__(self, fh):
        self._fh = fh

    def _line(self) -> bytes:
        line = self._fh.readline(65536)
        if not line.endswith(b"\r\n"):
            raise RedisError("connection closed")
        return line[:-2]

    def reply(self):
        line = self._line()
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode("utf-8", "replace")
        if kind == b"-":
            raise RedisError(rest.decode("utf-8", "replace"))
        if kind == b":":
            return int(rest)
        if kind == b"$":
            size = int(rest)
            if size < 0:
                return None
            if size > 64 * 1024 * 1024:
                raise RedisError("reply too large")
            data = self._fh.read(size + 2)
            if len(data) != size + 2:
                raise RedisError("connection closed")
            return data[:-2]
        if kind == b"*":
            count = int(rest)
            return None if count < 0 else [self.reply() for _ in range(count)]
        raise RedisError("unexpected reply from Redis")


class RedisClient:
    """A tiny, thread-safe RESP client with one connection."""

    def __init__(self, url: str, password: str = "", *, connect=socket.create_connection):
        self.config = parse_redis_url(url)
        if password:
            self.config["password"] = password
        self._connect_fn = connect
        self._lock = threading.Lock()
        self._sock = None
        self._reader = None

    def _open(self) -> None:
        cfg = self.config
        sock = self._connect_fn((cfg["host"], cfg["port"]), timeout=CONNECT_TIMEOUT)
        if cfg["tls"]:
            context = ssl.create_default_context()
            # TLS 1.2 or newer only; older versions are broken.
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            sock = context.wrap_socket(sock, server_hostname=cfg["host"])
        sock.settimeout(IO_TIMEOUT)
        self._sock = sock
        self._reader = _Reader(sock.makefile("rb"))
        if cfg["password"]:
            auth = (("AUTH", cfg["username"], cfg["password"]) if cfg["username"]
                    else ("AUTH", cfg["password"]))
            self._send(*auth)
        if cfg["db"]:
            self._send("SELECT", cfg["db"])

    def _send(self, *args):
        self._sock.sendall(encode_command(*args))
        return self._reader.reply()

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._reader = None

    def command(self, *args):
        """Run one command, reconnecting once if a kept connection had died."""
        with self._lock:
            failure = RedisError("could not reach Redis")
            for _ in (1, 2):
                fresh = self._sock is None
                try:
                    if fresh:
                        self._open()
                    return self._send(*args)
                except RedisError as err:
                    if fresh or str(err) != "connection closed":
                        # A refusal (wrong password, unknown command) or a
                        # brand-new connection failing: do not retry.
                        self._close_locked() if fresh else None
                        raise
                    failure = err
                    self._close_locked()
                except (OSError, ValueError) as err:
                    self._close_locked()
                    failure = RedisError(f"could not reach Redis: {type(err).__name__}")
                    if fresh:
                        break
            raise failure


class SharedCache:
    """JSON values with an expiry, in Redis when configured, else in memory."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._memory: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._client: RedisClient | None = None
        self._signature = ("", "")
        self._down_until = 0.0
        self.last_error = ""

    # -- configuration -------------------------------------------------------

    def configure(self, url: str, password: str = "") -> None:
        """Point at a Redis server, or at nothing (memory only) for an empty url."""
        url = str(url or "").strip()
        signature = (url, str(password or ""))
        with self._lock:
            if signature == self._signature:
                return
            if self._client is not None:
                self._client.close()
            self._client = None
            self._signature = signature
            self._down_until = 0.0
            self.last_error = ""
            if url:
                try:
                    self._client = RedisClient(url, password)
                except ValueError as err:
                    self.last_error = str(err)

    @property
    def backend(self) -> str:
        return "redis" if self._client is not None else "memory"

    def status(self) -> dict:
        """What the Status page shows: which store, and whether it answers."""
        if self._client is None:
            return {"backend": "memory", "ok": not self.last_error,
                    "error": self.last_error, "entries": len(self._memory)}
        try:
            pong = self._client.command("PING")
            ok, error = pong in ("PONG", b"PONG"), ""
            self._down_until = 0.0
        except RedisError as err:
            ok, error = False, str(err)
        cfg = self._client.config
        return {"backend": "redis", "ok": ok, "error": error,
                "address": f"{cfg['host']}:{cfg['port']}/{cfg['db']}",
                "tls": cfg["tls"]}

    # -- values --------------------------------------------------------------

    def _redis(self) -> RedisClient | None:
        if self._client is None or self._clock() < self._down_until:
            return None
        return self._client

    def _failed(self, err: Exception) -> None:
        self.last_error = str(err)
        self._down_until = self._clock() + RETRY_AFTER

    def get(self, key: str):
        """The cached value, or None when absent or expired."""
        client = self._redis()
        if client is not None:
            try:
                raw = client.command("GET", PREFIX + key)
                self.last_error = ""
                if raw is None:
                    return None
                return json.loads(raw)
            except (RedisError, ValueError) as err:
                self._failed(err)
        with self._lock:
            hit = self._memory.get(key)
            if hit is None:
                return None
            expires, text = hit
            if expires <= self._clock():
                self._memory.pop(key, None)
                return None
            self._memory.move_to_end(key)
        return json.loads(text)

    def set(self, key: str, value, ttl_seconds: float) -> None:
        """Store a JSON-serialisable value for ttl_seconds."""
        text = json.dumps(value, separators=(",", ":"))
        ttl = max(1, int(ttl_seconds))
        client = self._redis()
        if client is not None:
            try:
                client.command("SET", PREFIX + key, text, "EX", ttl)
                self.last_error = ""
                return
            except RedisError as err:
                self._failed(err)
        with self._lock:
            self._memory[key] = (self._clock() + ttl, text)
            self._memory.move_to_end(key)
            while len(self._memory) > MEMORY_LIMIT:
                self._memory.popitem(last=False)

    def delete(self, key: str) -> None:
        client = self._redis()
        if client is not None:
            try:
                client.command("DEL", PREFIX + key)
            except RedisError as err:
                self._failed(err)
        with self._lock:
            self._memory.pop(key, None)


_SHARED = SharedCache()


def shared() -> SharedCache:
    """The process-wide cache every lookup uses."""
    return _SHARED
