"""Keep ROMarr's state in a SQL database instead of romarr.json.

ROMarr's whole state (settings, history, Wanted and the queue) is one JSON
document. Most installs keep it in `romarr.json` next to the config, and that
stays the default. Some people would rather it lived in the database server
they already back up and replicate, the way RomM and Gaseous use MariaDB or
Postgres. Setting `ROMARR_DATABASE_URL` does that:

- ``sqlite:////config/romarr.db`` uses Python's built-in SQLite (four
  slashes for an absolute path, three for one relative to the working folder).
- ``postgresql://user:pass@host:5432/romarr`` needs ``psycopg`` (v3) or
  ``psycopg2`` installed.
- ``mysql://user:pass@host:3306/romarr`` or ``mariadb://...`` needs
  ``pymysql`` (or ``mysqlclient``) installed.

The document is stored whole, in one row of one table, so the Store keeps its
load / mutate / save shape and every write is still all-or-nothing: the row
is replaced inside one transaction. The database drivers are optional extras,
never runtime requirements, and a URL whose driver is missing stops start-up
with the fix rather than quietly falling back to a file nobody expects.

The URL can carry a password. It is never logged; `describe` shows the kind,
host and database name only.
"""

from __future__ import annotations

import importlib
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .store import StateUnreadable

ENV_VAR = "ROMARR_DATABASE_URL"
TABLE = "romarr_state"
ROW_ID = "state"

_KINDS = {
    "sqlite": "sqlite",
    "postgres": "postgresql",
    "postgresql": "postgresql",
    "mysql": "mysql",
    "mariadb": "mysql",
}


class DatabaseUnavailable(StateUnreadable):
    """The configured database cannot be used; start-up must stop.

    A StateUnreadable, so the entry point prints the fix and exits 1 instead
    of starting from defaults over the stored credentials.
    """


@dataclass(frozen=True)
class DatabaseURL:
    """A parsed ROMARR_DATABASE_URL, with the password kept out of repr."""

    kind: str
    host: str = ""
    port: int | None = None
    user: str = ""
    password: str = ""
    name: str = ""
    path: str = ""

    def __repr__(self) -> str:  # never print the password
        return f"DatabaseURL({describe(self)!r})"


def parse_url(raw: str) -> DatabaseURL:
    """Parse a database URL into its parts, refusing kinds ROMarr cannot use."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("database URL is empty")
    parts = urlsplit(text)
    scheme = parts.scheme.lower().split("+", 1)[0]
    kind = _KINDS.get(scheme)
    if kind is None:
        raise ValueError(
            f"unsupported database type {scheme!r}: use sqlite://, "
            "postgresql:// or mysql:// (mariadb:// also works)")
    if kind == "sqlite":
        # SQLAlchemy's convention: sqlite:///relative.db and
        # sqlite:////absolute/path.db (four slashes for an absolute path).
        path = unquote(text.split("://", 1)[1])
        if path.startswith("/"):
            path = path[1:]
        if not path or path == ":memory:":
            raise ValueError("sqlite:// needs a file path, e.g. sqlite:////config/romarr.db")
        return DatabaseURL(kind=kind, path=path)
    if not parts.hostname:
        raise ValueError(f"{scheme}:// needs a host, e.g. {scheme}://user:pass@host/romarr")
    name = unquote(parts.path.lstrip("/"))
    if not name:
        raise ValueError(f"{scheme}:// needs a database name after the host")
    try:
        port = parts.port
    except ValueError as err:
        raise ValueError(f"database port is not a number: {err}") from None
    return DatabaseURL(kind=kind, host=parts.hostname, port=port,
                       user=unquote(parts.username or ""),
                       password=unquote(parts.password or ""), name=name)


def describe(url: DatabaseURL | None) -> str:
    """A credential-free one-liner for logs and the Status page."""
    if url is None:
        return "romarr.json file"
    if url.kind == "sqlite":
        return f"SQLite ({Path(url.path).name})"
    label = "PostgreSQL" if url.kind == "postgresql" else "MySQL/MariaDB"
    port = f":{url.port}" if url.port else ""
    return f"{label} ({url.host}{port}/{url.name})"


def _driver(kind: str):
    """Import the first installed driver for a server kind, or explain the fix."""
    names = {"postgresql": ("psycopg", "psycopg2"),
             "mysql": ("pymysql", "MySQLdb")}[kind]
    for module in names:
        try:
            return module, importlib.import_module(module)
        except ImportError:
            continue
    hint = "psycopg[binary]" if kind == "postgresql" else "pymysql"
    raise DatabaseUnavailable(
        f"{describe_kind(kind)} needs a Python driver: run `pip install {hint}` "
        f"(or add it to the image), or unset {ENV_VAR} to keep using romarr.json")


def describe_kind(kind: str) -> str:
    return {"postgresql": "PostgreSQL", "mysql": "MySQL/MariaDB"}.get(kind, "SQLite")


class StateDatabase:
    """One JSON document, stored and replaced as a single database row."""

    def __init__(self, url: DatabaseURL, *, connect=None):
        self.url = url
        self._lock = threading.Lock()
        self._connect_override = connect
        self._param = "?" if url.kind == "sqlite" else "%s"
        self._ensure_table()

    # -- connection ---------------------------------------------------------

    def _connect(self):
        if self._connect_override is not None:
            return self._connect_override()
        url = self.url
        if url.kind == "sqlite":
            Path(url.path).parent.mkdir(parents=True, exist_ok=True)
            return sqlite3.connect(url.path, timeout=30)
        module_name, module = _driver(url.kind)
        try:
            if url.kind == "postgresql":
                kwargs = {"host": url.host, "dbname": url.name, "user": url.user or None,
                          "password": url.password or None, "connect_timeout": 10}
                if url.port:
                    kwargs["port"] = url.port
                return module.connect(**{k: v for k, v in kwargs.items() if v is not None})
            kwargs = {"host": url.host, "user": url.user, "password": url.password,
                      "database" if module_name == "pymysql" else "db": url.name,
                      "connect_timeout": 10, "charset": "utf8mb4"}
            if url.port:
                kwargs["port"] = url.port
            return module.connect(**kwargs)
        except Exception as err:  # noqa: BLE001 - driver errors have no common base
            # The driver's message can echo the DSN; keep only its class name.
            raise DatabaseUnavailable(
                f"could not connect to {describe(url)}: {type(err).__name__}") from None

    def _ensure_table(self) -> None:
        body_type = "LONGTEXT" if self.url.kind == "mysql" else "TEXT"
        sql = (f"CREATE TABLE IF NOT EXISTS {TABLE} ("
               f"id VARCHAR(32) PRIMARY KEY, body {body_type} NOT NULL, "
               f"updated_at DOUBLE PRECISION NOT NULL)")
        if self.url.kind == "sqlite":
            sql = sql.replace("DOUBLE PRECISION", "REAL")
        con = self._connect()
        try:
            cur = con.cursor()
            cur.execute(sql)
            con.commit()
        finally:
            con.close()

    # -- the document -------------------------------------------------------

    def read(self) -> str | None:
        """The stored JSON text, or None when nothing has been saved yet."""
        p = self._param
        with self._lock:
            con = self._connect()
            try:
                cur = con.cursor()
                cur.execute(f"SELECT body FROM {TABLE} WHERE id = {p}", (ROW_ID,))
                row = cur.fetchone()
            finally:
                con.close()
        if row is None:
            return None
        body = row[0]
        if isinstance(body, (bytes, bytearray, memoryview)):
            body = bytes(body).decode("utf-8")
        return str(body)

    def write(self, text: str) -> None:
        """Replace the stored document in one transaction."""
        p = self._param
        if self.url.kind == "mysql":
            sql = (f"INSERT INTO {TABLE} (id, body, updated_at) VALUES ({p}, {p}, {p}) "
                   "ON DUPLICATE KEY UPDATE body = VALUES(body), updated_at = VALUES(updated_at)")
        else:
            sql = (f"INSERT INTO {TABLE} (id, body, updated_at) VALUES ({p}, {p}, {p}) "
                   "ON CONFLICT (id) DO UPDATE SET body = excluded.body, "
                   "updated_at = excluded.updated_at")
        with self._lock:
            con = self._connect()
            try:
                cur = con.cursor()
                cur.execute(sql, (ROW_ID, text, time.time()))
                con.commit()
            except Exception:
                try:
                    con.rollback()
                except Exception:  # noqa: BLE001 - the original error matters more
                    pass
                raise
            finally:
                con.close()


def from_env(environ=None) -> StateDatabase | None:
    """The database ROMARR_DATABASE_URL names, or None to keep romarr.json."""
    raw = (environ if environ is not None else os.environ).get(ENV_VAR, "").strip()
    if not raw:
        return None
    try:
        url = parse_url(raw)
    except ValueError as err:
        raise DatabaseUnavailable(f"{ENV_VAR} is not usable: {err}") from None
    try:
        return StateDatabase(url)
    except DatabaseUnavailable:
        raise
    except Exception as err:  # noqa: BLE001 - name the class only, never the DSN
        raise DatabaseUnavailable(
            f"could not open {describe(url)}: {type(err).__name__}") from None
