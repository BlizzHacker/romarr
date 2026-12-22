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

TLS to a database server is set with the client's own options in the URL's
query string (#752):

- PostgreSQL takes libpq's ``sslmode`` (``disable``, ``allow``, ``prefer``,
  ``require``, ``verify-ca``, ``verify-full``) with ``sslrootcert``,
  ``sslcert`` and ``sslkey``, e.g.
  ``postgresql://u:p@db/romarr?sslmode=verify-full&sslrootcert=/certs/ca.pem``.
- MySQL/MariaDB take the mysql client's ``ssl-mode`` (``DISABLED``,
  ``PREFERRED``, ``REQUIRED``, ``VERIFY_CA``, ``VERIFY_IDENTITY``) with
  ``ssl-ca``, ``ssl-cert`` and ``ssl-key``. ``REQUIRED`` and stricter refuse a
  connection the server did not encrypt.

Without options the drivers' defaults apply: TLS when the server offers it,
unverified. Unknown options are refused so a typo cannot silently weaken TLS.

One ROMarr writes to a database at a time. Each keeps the whole document in
memory, so two of them would each overwrite what the other saved. The one that
claimed it last owns the database: it signs a second row, ``owner``, and every
write checks that signature in its own transaction. An earlier instance is
refused from then on, and says so. There is no lease to expire, so a restart
after a crash is never locked out, and versions that do not know the row
ignore it.

The URL can carry a password. It is never logged; `describe` shows the kind,
host and database name only.
"""

from __future__ import annotations

import importlib
import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from .store import StateUnreadable

log = logging.getLogger(__name__)

ENV_VAR = "ROMARR_DATABASE_URL"
TABLE = "romarr_state"
ROW_ID = "state"
OWNER_ID = "owner"
MYSQL_DEADLOCK = 1213
#: PostgreSQL's deadlock_detected and serialization_failure.
PG_TRY_AGAIN = ("40P01", "40001")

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


class DatabaseTakenOver(Exception):
    """A ROMarr that started later owns this database; nothing was written."""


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
    # Validated TLS options from the query string, as (name, value) pairs with
    # canonical names: sslmode/sslrootcert/sslcert/sslkey for PostgreSQL,
    # ssl_mode/ssl_ca/ssl_cert/ssl_key for MySQL/MariaDB.
    options: tuple = ()

    def option(self, name: str, default: str = "") -> str:
        return dict(self.options).get(name, default)

    def __repr__(self) -> str:  # never print the password
        return f"DatabaseURL({describe(self)!r})"


_PG_SSLMODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")
_MYSQL_SSL_MODES = ("DISABLED", "PREFERRED", "REQUIRED", "VERIFY_CA", "VERIFY_IDENTITY")
_OPTION_NAMES = {
    "postgresql": {"sslmode": "sslmode", "sslrootcert": "sslrootcert",
                   "sslcert": "sslcert", "sslkey": "sslkey"},
    "mysql": {"ssl-mode": "ssl_mode", "ssl_mode": "ssl_mode", "ssl-ca": "ssl_ca",
              "ssl_ca": "ssl_ca", "ssl-cert": "ssl_cert", "ssl_cert": "ssl_cert",
              "ssl-key": "ssl_key", "ssl_key": "ssl_key"},
}


def _parse_options(kind: str, query: str) -> tuple:
    """Validate a URL's TLS options; refuse anything unknown or misspelt."""
    allowed = _OPTION_NAMES[kind]
    seen: dict[str, str] = {}
    for raw_name, value in parse_qsl(query, keep_blank_values=True, strict_parsing=False):
        name = allowed.get(raw_name.strip().lower())
        if name is None:
            known = ", ".join(sorted(k for k in allowed if "_" not in k))
            raise ValueError(f"unsupported database URL option {raw_name!r}: use {known}")
        value = value.strip()
        if name in seen:
            raise ValueError(f"database URL option {raw_name!r} is given twice")
        if name == "sslmode":
            value = value.lower()
            if value not in _PG_SSLMODES:
                raise ValueError(f"sslmode must be one of {', '.join(_PG_SSLMODES)}")
        elif name == "ssl_mode":
            value = value.upper().replace("-", "_")
            if value not in _MYSQL_SSL_MODES:
                raise ValueError(f"ssl-mode must be one of {', '.join(_MYSQL_SSL_MODES)}")
        elif not value:
            raise ValueError(f"database URL option {raw_name!r} needs a file path")
        seen[name] = value
    if kind == "mysql" and {"ssl_ca", "ssl_cert", "ssl_key"} & set(seen):
        # As in the mysql client: a CA file alone means VERIFY_CA.
        mode = seen.setdefault("ssl_mode", "VERIFY_CA" if "ssl_ca" in seen else "REQUIRED")
        if mode in ("DISABLED", "PREFERRED"):
            raise ValueError("ssl-ca, ssl-cert and ssl-key need ssl-mode=REQUIRED or stricter")
    return tuple(sorted(seen.items()))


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
        # The whole remainder is the path, as before: SQLite takes no TLS
        # options, and a literal '?' in a file name keeps working.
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
                       password=unquote(parts.password or ""), name=name,
                       options=_parse_options(kind, parts.query))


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


def _mysql_tls_kwargs(url: DatabaseURL, module_name: str) -> dict:
    """Driver arguments for a MySQL/MariaDB URL's ssl-mode and files."""
    mode = url.option("ssl_mode", "PREFERRED")
    ca, cert, key = url.option("ssl_ca"), url.option("ssl_cert"), url.option("ssl_key")
    if mode == "DISABLED":
        return {"ssl_disabled": True} if module_name == "pymysql" else {"ssl_mode": "DISABLED"}
    if mode == "PREFERRED":
        return {}
    if module_name != "pymysql":
        # mysqlclient implements the mysql client's ssl_mode itself.
        files = {k: v for k, v in (("ca", ca), ("cert", cert), ("key", key)) if v}
        out = {"ssl_mode": mode}
        if files:
            out["ssl"] = files
        return out
    if mode == "VERIFY_IDENTITY":
        # Python's default context: certificate and host name both checked.
        # (PyMySQL's own dict would drop the host-name check without a CA file.)
        import ssl as _ssl

        ctx = _ssl.create_default_context(cafile=ca or None)
        if cert:
            ctx.load_cert_chain(cert, keyfile=key or None)
        return {"ssl": ctx}
    # REQUIRED (encrypt) and VERIFY_CA (encrypt and check the certificate
    # chain) map onto PyMySQL's own options, which also make it refuse a
    # server that offers no TLS.
    options: dict = {"verify_mode": mode == "VERIFY_CA", "check_hostname": False}
    for name, value in (("ca", ca), ("cert", cert), ("key", key)):
        if value:
            options[name] = value
    return {"ssl": options}


def _require_mysql_tls(con, url: DatabaseURL) -> None:
    """Refuse a MySQL/MariaDB session that is not encrypted."""
    cipher = ""
    try:
        cur = con.cursor()
        cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
        row = cur.fetchone()
        cipher = str(row[1] if row and len(row) > 1 else "").strip()
    except Exception:  # noqa: BLE001 - treat an unreadable status as unencrypted
        cipher = ""
    if not cipher:
        try:
            con.close()
        finally:
            raise DatabaseUnavailable(
                f"{describe(url)} did not encrypt the connection, but the URL "
                f"asks for ssl-mode={url.option('ssl_mode')}") from None


class Transaction:
    """A cursor that takes the same SQL for every kind of database.

    Statements are written with ``?`` for values and ``"name"`` for names.
    """

    def __init__(self, cursor, kind: str):
        self.cursor = cursor
        self.kind = kind
        #: Whether anything but a read has been sent, so may have taken effect.
        self.wrote = False

    def _sql(self, sql: str, *, values: bool) -> str:
        if self.kind == "mysql":
            sql = sql.replace('"', "`")
        if self.kind != "sqlite" and values:
            sql = sql.replace("%", "%%").replace("?", "%s")
        return sql

    def execute(self, sql: str, values=()) -> int:
        """Run one statement that changes something; the number of rows it changed."""
        self.wrote = True
        self._run(sql, values)
        return self.cursor.rowcount

    def many(self, sql: str, rows) -> None:
        """Run one statement for each row of values."""
        rows = list(rows)
        if rows:
            self.wrote = True
            self.cursor.executemany(self._sql(sql, values=True), rows)

    def rows(self, sql: str, values=()) -> list:
        """Everything a SELECT returns."""
        self._run(sql, values)
        return list(self.cursor.fetchall())

    def one(self, sql: str, values=()):
        """The first row of a SELECT, or None."""
        # All of it: SQLite keeps its read lock while rows are left.
        return next(iter(self.rows(sql, values)), None)

    def document(self, name: str, *, lock: bool = False) -> tuple[str, float] | None:
        """A row of `romarr_state`: its text, and when it was written.

        `lock` holds the row until the transaction ends. SQLite needs no such
        thing: it lets only one transaction write at a time.
        """
        hold = " FOR UPDATE" if lock and self.kind != "sqlite" else ""
        row = self.one(f'SELECT "body", "updated_at" FROM "{TABLE}" WHERE "id" = ?{hold}', (name,))
        return (str(row[0]), float(row[1])) if row else None

    def put_document(self, name: str, text: str) -> None:
        """Insert or replace a row of `romarr_state`."""
        update = ('ON DUPLICATE KEY UPDATE "body" = VALUES("body"), "updated_at" = VALUES("updated_at")'
                  if self.kind == "mysql" else
                  'ON CONFLICT ("id") DO UPDATE SET "body" = excluded."body", '
                  '"updated_at" = excluded."updated_at"')
        self.execute(f'INSERT INTO "{TABLE}" ("id", "body", "updated_at") VALUES (?, ?, ?) {update}',
                     (name, text, time.time()))

    def _run(self, sql: str, values) -> None:
        if values:
            self.cursor.execute(self._sql(sql, values=True), tuple(values))
        else:
            self.cursor.execute(self._sql(sql, values=False))


def _from_driver(err: BaseException) -> bool:
    """Whether a database driver raised this, rather than the code using it."""
    return type(err).__module__.partition(".")[0] in (
        "psycopg", "psycopg2", "pymysql", "MySQLdb", "sqlite3")


def _asks_to_try_again(err: Exception) -> bool:
    """A deadlock or a serialization failure: the server undid it all itself."""
    if type(err).__module__.partition(".")[0] in ("pymysql", "MySQLdb"):
        return err.args[:1] == (MYSQL_DEADLOCK,)
    return (getattr(err, "sqlstate", None) or getattr(err, "pgcode", None)) in PG_TRY_AGAIN


class StateDatabase:
    """The database `ROMARR_DATABASE_URL` names, and who may write to it.

    `read` and `write` keep the state as one JSON document. `query` and `run`
    are for the tables (see `state_tables.py`); they reuse connections.
    """

    #: Connections in use at once, how many are kept open between uses, and
    #: for how many seconds. A firewall may forget an idle connection without
    #: telling either end, commonly after minutes.
    MAX_CONNECTIONS = 8
    IDLE_CONNECTIONS = 3
    IDLE_SECONDS = 30

    def __init__(self, url: DatabaseURL, *, connect=None):
        self.url = url
        self._lock = threading.Lock()
        self._idle: list[tuple[Any, float]] = []
        self._slots = threading.BoundedSemaphore(self.MAX_CONNECTIONS)
        self._connect_override = connect
        self._param = "?" if url.kind == "sqlite" else "%s"
        # What this instance signs the owner row with, once it has claimed.
        self._signature = ""
        self._claimed = False
        # Files that stand for tables are being written for the last time.
        # What changes from now on writes them again (`MovedFile.changed`).
        self.stopping = False
        self._ensure_table()

    # -- connection ---------------------------------------------------------

    def _connect(self):
        if self._connect_override is not None:
            return self._connect_override()
        url = self.url
        if url.kind == "sqlite":
            Path(url.path).parent.mkdir(parents=True, exist_ok=True)
            # Reused by whichever thread needs one next, never by two at once.
            return sqlite3.connect(url.path, timeout=30, check_same_thread=False)
        module_name, module = _driver(url.kind)
        try:
            if url.kind == "postgresql":
                kwargs = {"host": url.host, "dbname": url.name, "user": url.user or None,
                          "password": url.password or None, "connect_timeout": 10,
                          "client_encoding": "utf8",
                          # Give up on a server that stopped answering, rather
                          # than wait for hours with the state locked.
                          "keepalives_idle": 20, "keepalives_interval": 5, "keepalives_count": 3,
                          "tcp_user_timeout": 30_000}
                if url.port:
                    kwargs["port"] = url.port
                # libpq keywords, passed as given: libpq itself enforces them.
                kwargs.update(dict(url.options))
                return module.connect(**{k: v for k, v in kwargs.items() if v is not None})
            kwargs = {"host": url.host, "user": url.user, "password": url.password,
                      "database" if module_name == "pymysql" else "db": url.name,
                      "connect_timeout": 10, "charset": "utf8mb4",
                      # Longer than the server lets one wait for a lock (50 s).
                      "read_timeout": 60, "write_timeout": 60}
            if url.port:
                kwargs["port"] = url.port
            kwargs.update(_mysql_tls_kwargs(url, module_name))
            con = module.connect(**kwargs)
        except DatabaseUnavailable:
            raise
        except Exception as err:  # noqa: BLE001 - driver errors have no common base
            # The driver's message can echo the DSN; keep only its class name.
            raise DatabaseUnavailable(
                f"could not connect to {describe(url)}: {type(err).__name__}") from None
        if url.option("ssl_mode", "PREFERRED") not in ("PREFERRED", "DISABLED"):
            # PyMySQL goes on in plaintext when the server offers no TLS, so a
            # required mode is checked on the live session, not trusted.
            _require_mysql_tls(con, url)
        return con

    def _ensure_table(self) -> None:
        body_type = "LONGTEXT" if self.url.kind == "mysql" else "TEXT"
        sql = (f"CREATE TABLE IF NOT EXISTS {TABLE} ("
               f"id VARCHAR(32) PRIMARY KEY, body {body_type} NOT NULL, "
               f"updated_at DOUBLE PRECISION NOT NULL)")
        if self.url.kind == "sqlite":
            sql = sql.replace("DOUBLE PRECISION", "REAL")
        try:
            self._transaction(lambda cur: cur.execute(sql))
        except DatabaseUnavailable:
            raise
        except Exception:  # noqa: BLE001 - drivers share no base class
            # On PostgreSQL two of these at once can collide in spite of IF
            # NOT EXISTS. By now the other one has made the table.
            self._transaction(lambda cur: cur.execute(sql))

    # -- the document -------------------------------------------------------

    def read(self) -> str | None:
        """The stored JSON text, or None when nothing has been saved yet."""
        with self._lock:
            con = self._connect()
            try:
                return self._get(con.cursor(), ROW_ID)
            finally:
                con.close()

    def _get(self, cur, row_id: str, *, lock: bool = False, share: bool = False) -> str | None:
        """One row's text. `lock` holds the row until the transaction ends.

        `share` only keeps others from changing it, so writers that check the
        same row do not wait for each other.
        """
        hold = ""
        if self.url.kind != "sqlite":
            if lock:
                hold = " FOR UPDATE"
            elif share:
                hold = " LOCK IN SHARE MODE" if self.url.kind == "mysql" else " FOR SHARE"
        cur.execute(f"SELECT body FROM {TABLE} WHERE id = {self._param}{hold}", (row_id,))
        rows = cur.fetchall()
        if not rows:
            return None
        body = rows[0][0]
        if isinstance(body, (bytes, bytearray, memoryview)):
            body = bytes(body).decode("utf-8")
        return str(body)

    def _put(self, cur, row_id: str, text: str) -> None:
        """Insert or replace one row."""
        p = self._param
        if self.url.kind == "mysql":
            sql = (f"INSERT INTO {TABLE} (id, body, updated_at) VALUES ({p}, {p}, {p}) "
                   "ON DUPLICATE KEY UPDATE body = VALUES(body), updated_at = VALUES(updated_at)")
        else:
            sql = (f"INSERT INTO {TABLE} (id, body, updated_at) VALUES ({p}, {p}, {p}) "
                   "ON CONFLICT (id) DO UPDATE SET body = excluded.body, "
                   "updated_at = excluded.updated_at")
        cur.execute(sql, (row_id, text, time.time()))

    CLAIM_ATTEMPTS = 6

    #: The database this process has claimed and is still starting on; one
    #: process runs one ROMarr.
    _starting: StateDatabase | None = None

    @classmethod
    def start_finished(cls) -> None:
        """ROMarr is about to serve: it no longer gives the database back."""
        cls._end_start("settle", StateDatabase._settle)

    @classmethod
    def start_failed(cls) -> None:
        """Give the database back when ROMarr claimed it and then could not start.

        Otherwise an update that fails to start would leave the version still
        running unable to save. Does nothing once the start has finished.
        """
        cls._end_start("give back", StateDatabase._withdraw)

    @classmethod
    def _end_start(cls, what: str, change) -> None:
        database, cls._starting = cls._starting, None
        if database is None:
            return
        try:
            database._transaction(lambda cur: change(database, cur))
        except Exception as err:  # noqa: BLE001 - it must not hide or cause a start-up error
            log.warning("could not %s %s: %s", what, describe(database.url), type(err).__name__)

    # The owner row lists the signatures of the instances that claimed the
    # database, oldest first; the last one owns it. An instance that fails to
    # start takes out its own, wherever it is, so whichever is left last owns
    # the database again, however many starts overlapped.

    def _signers(self, cur) -> list[str]:
        """The owner row's signatures, holding the row until the transaction ends."""
        return (self._get(cur, OWNER_ID, lock=True) or "").split()

    def _settle(self, cur) -> None:
        """Forget the instances this one replaced: it is running now."""
        signers = self._signers(cur)
        if self._signature in signers:
            self._put(cur, OWNER_ID, " ".join(signers[signers.index(self._signature):]))

    def _withdraw(self, cur) -> None:
        """Take this instance's signature out. Its own later writes are refused."""
        self._put(cur, OWNER_ID, " ".join(s for s in self._signers(cur) if s != self._signature))

    def _add_owner_row(self, cur) -> None:
        """Add an unsigned owner row unless there is one.

        Two first claims then wait for each other on it. With no row to hold,
        each would miss the other's signature.
        """
        p = self._param
        insert, otherwise = (("INSERT IGNORE", "") if self.url.kind == "mysql"
                             else ("INSERT", " ON CONFLICT (id) DO NOTHING"))
        cur.execute(f"{insert} INTO {TABLE} (id, body, updated_at) "
                    f"VALUES ({p}, {p}, {p}){otherwise}", (OWNER_ID, "", time.time()))

    def claim(self, seed: str | None = None) -> str | None:
        """Become the instance that may write here; return the stored document.

        A write under way in the previous owner finishes first, so what comes
        back is the last thing it saved. `seed` is stored, in the same
        transaction, only where nothing has been saved yet. Claiming again
        only reads, so a later claim by another instance stands.
        """
        # Known before the commit, not after it: when the connection drops
        # while committing, the claim may stand and must still be given back.
        self._signature = self._signature or uuid.uuid4().hex
        StateDatabase._starting = self

        def take(cur):
            self._add_owner_row(cur)
            signers = self._signers(cur)
            # Gone from the list after a claim that stood: a later instance
            # has started and forgotten this one. It stays the owner.
            if self._signature not in signers and not self._claimed:
                signers.append(self._signature)
                self._put(cur, OWNER_ID, " ".join(signers))
            text = self._get(cur, ROW_ID)
            if text is None and seed is not None:
                self._put(cur, ROW_ID, seed)
                return seed
            return text

        attempt = 0
        while True:
            attempt += 1
            try:
                text = self._transaction(take)
                self._claimed = True
                return text
            except Exception as err:
                # Two claims adding the row at once can block each other on
                # MariaDB. The server ends one and asks for it to be run again.
                deadlock = self.url.kind == "mysql" and err.args[:1] == (MYSQL_DEADLOCK,)
                if not deadlock or attempt == self.CLAIM_ATTEMPTS:
                    raise
                time.sleep(0.05 * attempt)

    def owned(self) -> bool:
        """Whether this instance is still the one that may write."""
        with self._lock:
            con = self._connect()
            try:
                signers = (self._get(con.cursor(), OWNER_ID) or "").split()
            finally:
                con.close()
        return signers[-1:] == [self._signature]

    def write(self, text: str) -> None:
        """Replace the stored document in one transaction.

        Raises DatabaseTakenOver, changing nothing, once another ROMarr has
        claimed the database this one had claimed.
        """
        def replace(cur):
            if self._signature and self._signers(cur)[-1:] != [self._signature]:
                raise DatabaseTakenOver(describe(self.url))
            self._put(cur, ROW_ID, text)

        self._transaction(replace)

    # -- tables --------------------------------------------------------------

    def query(self, work):
        """Run `work(transaction)`, which only reads, and return what it returns."""
        return self._with_connection(work, end="rollback")

    def run(self, work):
        """Run `work(transaction)` in one transaction, as the database's owner.

        Raises DatabaseTakenOver, changing nothing, once another ROMarr has
        claimed the database. `work` may be called again when the server asks
        for that, so it must not change anything but the database.
        """
        def as_owner(tx):
            signers = (self._get(tx.cursor, OWNER_ID, share=True) or "").split()
            if signers[-1:] != [self._signature]:
                raise DatabaseTakenOver(describe(self.url))
            return work(tx)

        # SQLite has no row locks: take the write lock up front.
        begin = "BEGIN IMMEDIATE" if self.url.kind == "sqlite" else ""
        for attempt in range(1, self.CLAIM_ATTEMPTS + 1):
            try:
                return self._with_connection(as_owner, begin=begin, end="commit")
            except Exception as err:
                if attempt == self.CLAIM_ATTEMPTS or not _asks_to_try_again(err):
                    raise
                time.sleep(0.05 * attempt)

    def _with_connection(self, work, *, begin: str = "", end: str):
        """Run `work` in one transaction on an idle connection, or a new one.

        An idle connection may have died since it was last used (a restarted
        server). If nothing was written yet, that shows on the first
        statement, and the work is run again on a new connection.
        """
        with self._slots:
            with self._lock:
                con, since = self._idle.pop() if self._idle else (None, 0.0)
            if con is not None and time.monotonic() - since > self.IDLE_SECONDS:
                self._discard(con)
                self.close()                    # the others are as old or older
                con = None
            reused = con is not None
            while True:
                if con is None:
                    con = self._connect()
                tx = None
                try:
                    tx = Transaction(con.cursor(), self.url.kind)
                    if begin:
                        tx.cursor.execute(begin)
                    result = work(tx)
                    getattr(con, end)()
                except BaseException as err:
                    self._discard(con)
                    if (reused and self.url.kind != "sqlite" and _from_driver(err)
                            and not (tx and tx.wrote)):
                        self.close()        # the others are as old
                        con, reused = None, False
                        continue
                    raise
                with self._lock:
                    if len(self._idle) < self.IDLE_CONNECTIONS:
                        self._idle.append((con, time.monotonic()))
                        con = None
                if con is not None:
                    self._discard(con)
                return result

    @staticmethod
    def _discard(con) -> None:
        """Close a connection, whatever state it is in; that undoes what is unfinished.

        No ROLLBACK first: on a dead connection the driver would wait for the answer.
        """
        with suppress(Exception):
            con.close()

    def holds_any_text(self) -> bool:
        """Whether text columns take every character.

        A PostgreSQL database created with an encoding such as LATIN1 does
        not. (SQL_ASCII stores the UTF-8 it is sent.)
        """
        if self.url.kind != "postgresql":
            return True
        return self.query(lambda tx: tx.one("SHOW server_encoding"))[0] in ("UTF8", "SQL_ASCII")

    def largest_value(self) -> int | None:
        """The most bytes one statement may carry, or None when there is no such limit."""
        if self.url.kind != "mysql":
            return None
        return int(self.query(lambda tx: tx.one("SELECT @@max_allowed_packet"))[0])

    def close(self) -> None:
        """Close the idle connections; the next use opens a new one."""
        with self._lock:
            idle, self._idle = self._idle, []
        for con, _ in idle:
            self._discard(con)

    def _transaction(self, work):
        """Run `work(cursor)` in one transaction and return what it returns."""
        with self._lock:
            con = self._connect()
            try:
                cur = con.cursor()
                if self.url.kind == "sqlite":
                    # SQLite has no row locks: take the write lock up front, so
                    # nothing changes between a check and the write after it.
                    cur.execute("BEGIN IMMEDIATE")
                result = work(cur)
                con.commit()
                return result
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
