"""#752 against real servers: TLS to MariaDB and PostgreSQL fails before login.

`tests/test_state_db_tls.py` checks which driver arguments each URL option
becomes. These tests point `romarr.state_db` at real servers and real drivers
(PyMySQL and psycopg, as the images ship them) and check what a user relies on:

- a verifying mode refuses a server whose certificate the given CA did not
  sign, or whose certificate names another host, and a required mode refuses a
  server that offers no TLS at all;
- the refusal happens during the TLS step, before the driver sends the user
  name and password: every refusal is tried with a wrong password and must
  come back as a TLS error, never as an authentication failure, and for
  MariaDB the server's own `Access_denied_errors` counter must not move;
- the strict modes do connect, encrypted, when the CA and host name are right.

They need the six throwaway servers `scripts/ci/db-tls-servers.sh` starts
(`.github/workflows/database-tls.yml`), so they are skipped unless
ROMARR_TEST_DB_TLS_DIR and the ports below are set.
"""
from __future__ import annotations

import json
import os
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import quote

import pytest

try:  # the drivers the images ship; the servers' job installs both
    import pymysql
except ImportError:  # pragma: no cover - only without the driver
    pymysql = None
try:
    import psycopg
except ImportError:  # pragma: no cover - only without the driver
    psycopg = None

from romarr.state_db import (
    DatabaseTakenOver,
    DatabaseUnavailable,
    StateDatabase,
    parse_url,
)

_PORTS = ("MARIADB_TLS_PORT", "MARIADB_WRONGHOST_PORT", "MARIADB_PLAIN_PORT",
          "POSTGRES_TLS_PORT", "POSTGRES_WRONGHOST_PORT", "POSTGRES_PLAIN_PORT")
_ENV = {name: os.environ.get(f"ROMARR_TEST_{name}", "") for name in
        ("DB_TLS_DIR", "DB_NAME", "DB_USER", "DB_PASSWORD", *_PORTS)}

pytestmark = pytest.mark.skipif(
    not all(_ENV.values()),
    reason="needs the throwaway TLS database servers (ROMARR_TEST_DB_TLS_DIR and ports); "
           "see .github/workflows/database-tls.yml")

HOST = "localhost"  # the name the good server certificate is issued for
WRONG_PASSWORD = "not-the-password"


def _cert(name: str) -> str:
    """Path of one generated PEM file (ca.pem, untrusted-ca.pem)."""
    path = Path(_ENV["DB_TLS_DIR"]) / name
    assert path.is_file(), path
    return str(path)


def _port(name: str) -> int:
    """The published port of one test server."""
    return int(_ENV[name])


def _url(scheme: str, port: int, query: str, *, password: str | None = None) -> str:
    """A database URL for a test server; the default password is the right one.

    User, password and database name are percent-encoded (``safe=""``), so a
    local run with a password holding ``#``, ``/``, ``?`` or ``%`` still tests
    TLS rather than URL parsing.
    """
    secret = quote(_ENV["DB_PASSWORD"] if password is None else password, safe="")
    user, name = quote(_ENV["DB_USER"], safe=""), quote(_ENV["DB_NAME"], safe="")
    return f"{scheme}://{user}:{secret}@{HOST}:{port}/{name}?{query}"


def _refused(url: str) -> BaseException:
    """Open a StateDatabase that must fail; return the driver error behind it.

    state_db keeps the driver's message out of its own (it can echo the DSN),
    but the driver exception stays chained as the DatabaseUnavailable's context.
    """
    with pytest.raises(DatabaseUnavailable) as caught:
        StateDatabase(parse_url(url))
    driver_error = caught.value.__context__
    assert driver_error is not None
    return driver_error


def _round_trip(url: str) -> None:
    """A strict URL that is right must work end to end."""
    db = StateDatabase(parse_url(url))
    db.write('{"tls": true}')
    assert db.read() == '{"tls": true}'


def _one_writer(url: str) -> None:
    """Several instances on one database: the last to claim it owns it, whole and alone."""
    def leave(database):
        StateDatabase._starting = database
        StateDatabase.start_failed()

    first, second = StateDatabase(parse_url(url)), StateDatabase(parse_url(url))
    first.claim()
    first.write('{"by": "first"}')
    assert second.claim() == '{"by": "first"}'
    with pytest.raises(DatabaseTakenOver):
        first.write('{"by": "first, late"}')
    second.write('{"by": "second"}')
    assert first.read() == '{"by": "second"}'
    leave(second)
    with pytest.raises(DatabaseTakenOver):
        second.write('{"by": "second, late"}')
    first.write('{"by": "first again"}')
    assert second.read() == '{"by": "first again"}'

    # Several first claims at once, on a database nobody has signed: none of
    # the signatures may be lost, so when the others leave the rest still owns it.
    failures = []

    def claim_first(database):
        try:
            database.claim()
        except Exception as err:  # noqa: BLE001 - reported by the assertion below
            failures.append(err)

    for _ in range(10):
        con = first._connect()
        con.cursor().execute("DELETE FROM romarr_state WHERE id = 'owner'")
        con.commit()
        con.close()
        starting = [StateDatabase(parse_url(url)) for _ in range(4)]
        threads = [threading.Thread(target=claim_first, args=(db,)) for db in starting]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not failures, repr(failures)
        for database in starting[1:]:
            leave(database)
        assert starting[0].owned()
    first = starting[0]

    # Writers racing a claim: whatever the new owner was shown is what stays.
    stop = threading.Event()

    def keep_writing():
        count = 0
        while not stop.is_set():
            count += 1
            try:
                first.write(json.dumps({"n": count}))
            except DatabaseTakenOver:
                return

    writer = threading.Thread(target=keep_writing)
    writer.start()
    try:
        time.sleep(0.2)
        third = StateDatabase(parse_url(url))
        shown = third.claim()
        writer.join(10)
        assert not writer.is_alive()
        assert third.read() == shown
    finally:
        stop.set()


# -- MariaDB (PyMySQL) ---------------------------------------------------------

@pytest.fixture(scope="module")
def mysql_driver():
    """PyMySQL; with the servers running, a missing driver is a failure, not a skip."""
    if pymysql is None:
        pytest.fail("the database TLS servers are up but PyMySQL is not installed")
    return pymysql


def _access_denied(port: int) -> int:
    """MariaDB's count of failed logins, read over a separate good connection."""
    con = pymysql.connect(host=HOST, port=port, user=_ENV["DB_USER"], password=_ENV["DB_PASSWORD"],
                          database=_ENV["DB_NAME"], ssl_disabled=True, connect_timeout=10)
    try:
        cur = con.cursor()
        cur.execute("SHOW GLOBAL STATUS LIKE 'Access_denied_errors'")
        return int(cur.fetchone()[1])
    finally:
        con.close()


def _mysql_tls_failure(port: int, query: str) -> BaseException:
    """Connect with a wrong password; require a TLS failure and no login attempt."""
    before = _access_denied(port)
    error = _refused(_url("mariadb", port, query, password=WRONG_PASSWORD))
    assert isinstance(error, pymysql.err.OperationalError), repr(error)
    assert error.args[0] != 1045, f"the server checked the password: {error!r}"
    assert _access_denied(port) == before, "credentials reached the server"
    return error


def _assert_certificate_refused(error: BaseException, reason: str) -> None:
    """PyMySQL wraps the TLS handshake's own error as CR_CONN_HOST_ERROR (2003)."""
    assert error.args[0] == 2003, repr(error)
    original = getattr(error, "original_exception", None)
    assert isinstance(original, ssl.SSLCertVerificationError), repr(original)
    assert reason in str(original), str(original)


def test_mariadb_wrong_password_is_counted_when_tls_is_fine(mysql_driver):
    """The control: a login that does reach the server is seen and counted."""
    port = _port("MARIADB_TLS_PORT")
    before = _access_denied(port)
    error = _refused(_url("mariadb", port, f"ssl-mode=VERIFY_IDENTITY&ssl-ca={_cert('ca.pem')}",
                          password=WRONG_PASSWORD))
    assert isinstance(error, pymysql.err.OperationalError) and error.args[0] == 1045, repr(error)
    assert _access_denied(port) == before + 1


@pytest.mark.parametrize("mode", ["VERIFY_IDENTITY", "VERIFY_CA"])
def test_mariadb_verifying_modes_connect_with_the_right_ca(mysql_driver, mode):
    _round_trip(_url("mariadb", _port("MARIADB_TLS_PORT"), f"ssl-mode={mode}&ssl-ca={_cert('ca.pem')}"))


def test_mariadb_required_encrypts_without_verifying(mysql_driver):
    """REQUIRED is encryption only, as in the mysql client; state_db checks the cipher."""
    _round_trip(_url("mariadb", _port("MARIADB_TLS_PORT"), "ssl-mode=REQUIRED"))


@pytest.mark.parametrize("mode", ["VERIFY_IDENTITY", "VERIFY_CA"])
def test_mariadb_untrusted_certificate_is_refused_before_login(mysql_driver, mode):
    error = _mysql_tls_failure(_port("MARIADB_TLS_PORT"),
                               f"ssl-mode={mode}&ssl-ca={_cert('untrusted-ca.pem')}")
    _assert_certificate_refused(error, "certificate verify failed")


def test_mariadb_certificate_for_another_host_is_refused_before_login(mysql_driver):
    error = _mysql_tls_failure(_port("MARIADB_WRONGHOST_PORT"),
                               f"ssl-mode=VERIFY_IDENTITY&ssl-ca={_cert('ca.pem')}")
    _assert_certificate_refused(error, "Hostname mismatch")


def test_mariadb_verify_ca_accepts_a_certificate_for_another_host(mysql_driver):
    """VERIFY_CA checks the chain only; the host name is VERIFY_IDENTITY's job."""
    _round_trip(_url("mariadb", _port("MARIADB_WRONGHOST_PORT"), f"ssl-mode=VERIFY_CA&ssl-ca={_cert('ca.pem')}"))


@pytest.mark.parametrize("query", [
    "ssl-mode=REQUIRED",
    "ssl-mode=VERIFY_CA&ssl-ca={ca}",
    "ssl-mode=VERIFY_IDENTITY&ssl-ca={ca}",
])
def test_mariadb_server_without_tls_is_refused_before_login(mysql_driver, query):
    error = _mysql_tls_failure(_port("MARIADB_PLAIN_PORT"), query.format(ca=_cert("ca.pem")))
    # CR_SSL_CONNECTION_ERROR, raised before the handshake response is written.
    assert error.args[0] == 2026, repr(error)


def test_mariadb_preferred_still_connects_to_a_server_without_tls(mysql_driver):
    """Without options the driver default (TLS if offered) is unchanged."""
    _round_trip(_url("mariadb", _port("MARIADB_PLAIN_PORT"), "ssl-mode=PREFERRED"))


def test_mariadb_has_one_writer_at_a_time(mysql_driver):
    _one_writer(_url("mariadb", _port("MARIADB_TLS_PORT"), "ssl-mode=REQUIRED"))


# -- PostgreSQL (psycopg) ------------------------------------------------------

@pytest.fixture(scope="module")
def pg_driver():
    """psycopg 3; with the servers running, a missing driver is a failure, not a skip."""
    if psycopg is None:
        pytest.fail("the database TLS servers are up but psycopg is not installed")
    return psycopg


def _pg_tls_failure(port: int, query: str) -> str:
    """Connect with a wrong password; require a TLS failure, never an auth one."""
    error = _refused(_url("postgresql", port, query, password=WRONG_PASSWORD))
    assert isinstance(error, psycopg.OperationalError), repr(error)
    message = str(error)
    # libpq negotiates TLS before it sends the startup packet with the user
    # name, so the server never got as far as asking for a password.
    assert "password authentication failed" not in message, message
    return message


def _pg_session_is_encrypted(port: int, query: str) -> bool:
    """Whether the server reports TLS on a fresh session made from a URL's options."""
    url = parse_url(_url("postgresql", port, query))
    with psycopg.connect(host=url.host, port=url.port, dbname=url.name, user=url.user,
                         password=url.password, connect_timeout=10, **dict(url.options)) as con:
        return bool(con.execute("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()").fetchone()[0])


def test_postgres_wrong_password_is_reported_when_tls_is_fine(pg_driver):
    """The control: a login that does reach the server fails as authentication."""
    error = _refused(_url("postgresql", _port("POSTGRES_TLS_PORT"),
                          f"sslmode=verify-full&sslrootcert={_cert('ca.pem')}", password=WRONG_PASSWORD))
    assert "password authentication failed" in str(error), str(error)


@pytest.mark.parametrize("mode", ["verify-full", "verify-ca"])
def test_postgres_verifying_modes_connect_with_the_right_ca(pg_driver, mode):
    query = f"sslmode={mode}&sslrootcert={_cert('ca.pem')}"
    _round_trip(_url("postgresql", _port("POSTGRES_TLS_PORT"), query))
    assert _pg_session_is_encrypted(_port("POSTGRES_TLS_PORT"), query)


@pytest.mark.parametrize("mode", ["verify-full", "verify-ca"])
def test_postgres_untrusted_certificate_is_refused_before_login(pg_driver, mode):
    message = _pg_tls_failure(_port("POSTGRES_TLS_PORT"),
                              f"sslmode={mode}&sslrootcert={_cert('untrusted-ca.pem')}")
    assert "certificate verify failed" in message, message


def test_postgres_certificate_for_another_host_is_refused_before_login(pg_driver):
    message = _pg_tls_failure(_port("POSTGRES_WRONGHOST_PORT"),
                              f"sslmode=verify-full&sslrootcert={_cert('ca.pem')}")
    assert "does not match host name" in message, message


def test_postgres_verify_ca_accepts_a_certificate_for_another_host(pg_driver):
    _round_trip(_url("postgresql", _port("POSTGRES_WRONGHOST_PORT"),
                     f"sslmode=verify-ca&sslrootcert={_cert('ca.pem')}"))


@pytest.mark.parametrize("query", ["sslmode=require", "sslmode=verify-full&sslrootcert={ca}"])
def test_postgres_server_without_tls_is_refused_before_login(pg_driver, query):
    message = _pg_tls_failure(_port("POSTGRES_PLAIN_PORT"), query.format(ca=_cert("ca.pem")))
    assert "server does not support SSL" in message, message


def test_postgres_has_one_writer_at_a_time(pg_driver):
    _one_writer(_url("postgresql", _port("POSTGRES_TLS_PORT"), "sslmode=require"))
