"""#752: TLS options for ROMARR_DATABASE_URL, now that the images ship the drivers."""
import ssl
import types

import pytest

from romarr import state_db
from romarr.state_db import DatabaseUnavailable, StateDatabase, describe, parse_url


def test_postgres_tls_options_are_parsed_and_canonical():
    url = parse_url("postgresql://u:p@db:5432/romarr?sslmode=Verify-Full&sslrootcert=/certs/ca.pem")
    assert url.option("sslmode") == "verify-full"
    assert url.option("sslrootcert") == "/certs/ca.pem"
    assert "ca.pem" not in describe(url) and "p@" not in repr(url)


@pytest.mark.parametrize("query", ["sslmode=verify_full", "ssl-mode=REQUIRED", "sslmode=require&sslmode=disable",
                                   "sslrootcert=", "unknown=1"])
def test_postgres_bad_options_are_refused(query):
    with pytest.raises(ValueError):
        parse_url(f"postgresql://u:p@db/romarr?{query}")


def test_mysql_options_accept_both_spellings():
    url = parse_url("mariadb://u:p@db/romarr?ssl-mode=verify-identity&ssl_ca=/certs/ca.pem")
    assert url.option("ssl_mode") == "VERIFY_IDENTITY"
    assert url.option("ssl_ca") == "/certs/ca.pem"


@pytest.mark.parametrize("query", ["ssl-mode=STRICT", "sslmode=require", "ssl-ca="])
def test_mysql_bad_options_are_refused(query):
    with pytest.raises(ValueError):
        parse_url(f"mysql://u:p@db/romarr?{query}")


def test_sqlite_path_with_a_question_mark_is_still_a_path():
    """SQLite takes no options: a '?' stays part of the file name, as before #752."""
    assert parse_url("sqlite:////config/what?.db").path == "/config/what?.db"


class _Cursor:
    def __init__(self, con):
        self.con = con

    def execute(self, sql, params=()):
        self.con.sql.append(sql)

    def fetchone(self):
        if self.con.sql and "Ssl_cipher" in self.con.sql[-1]:
            return ("Ssl_cipher", self.con.cipher)
        return None

    def fetchall(self):
        return []


class _Con:
    def __init__(self, cipher):
        self.cipher = cipher
        self.sql = []
        self.closed = False

    def cursor(self):
        return _Cursor(self)

    def commit(self):
        pass

    def close(self):
        self.closed = True


def _fake_driver(monkeypatch, name, cipher=""):
    calls = []
    con = _Con(cipher)

    def connect(**kwargs):
        calls.append(kwargs)
        return con

    module = types.SimpleNamespace(connect=connect)
    monkeypatch.setattr(state_db, "_driver", lambda kind: (name, module))
    return calls, con


def test_postgres_options_reach_libpq(monkeypatch):
    calls, _ = _fake_driver(monkeypatch, "psycopg")
    StateDatabase(parse_url("postgresql://u:p@db/romarr?sslmode=verify-full&sslrootcert=/c/ca.pem"))
    assert calls[0]["sslmode"] == "verify-full" and calls[0]["sslrootcert"] == "/c/ca.pem"


def test_postgres_without_options_keeps_driver_default(monkeypatch):
    calls, _ = _fake_driver(monkeypatch, "psycopg")
    StateDatabase(parse_url("postgresql://u:p@db/romarr"))
    assert "sslmode" not in calls[0]


def test_mysql_default_passes_no_tls_arguments(monkeypatch):
    calls, con = _fake_driver(monkeypatch, "pymysql")
    StateDatabase(parse_url("mysql://u:p@db/romarr"))
    assert not {"ssl", "ssl_disabled", "ssl_mode"} & set(calls[0])
    assert not any("Ssl_cipher" in q for q in con.sql)


def test_mysql_disabled(monkeypatch):
    calls, _ = _fake_driver(monkeypatch, "pymysql")
    StateDatabase(parse_url("mysql://u:p@db/romarr?ssl-mode=DISABLED"))
    assert calls[0]["ssl_disabled"] is True


def test_mysql_required_uses_pymysqls_own_tls_options(monkeypatch):
    calls, con = _fake_driver(monkeypatch, "pymysql", cipher="TLS_AES_256_GCM_SHA384")
    StateDatabase(parse_url("mariadb://u:p@db/romarr?ssl-mode=REQUIRED"))
    assert calls[0]["ssl"] == {"verify_mode": False, "check_hostname": False}
    assert any("Ssl_cipher" in q for q in con.sql) and any("CREATE TABLE" in q for q in con.sql)


def test_mysql_verify_ca_checks_the_chain(monkeypatch):
    calls, _ = _fake_driver(monkeypatch, "pymysql", cipher="TLS_AES_256_GCM_SHA384")
    StateDatabase(parse_url("mariadb://u:p@db/romarr?ssl-mode=VERIFY_CA&ssl-ca=/c/ca.pem"))
    assert calls[0]["ssl"] == {"verify_mode": True, "check_hostname": False, "ca": "/c/ca.pem"}


def test_mysql_verify_identity_uses_a_fully_verifying_context(monkeypatch):
    calls, con = _fake_driver(monkeypatch, "pymysql", cipher="TLS_AES_256_GCM_SHA384")
    StateDatabase(parse_url("mariadb://u:p@db/romarr?ssl-mode=VERIFY_IDENTITY"))
    ctx = calls[0]["ssl"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    assert any("CREATE TABLE" in q for q in con.sql)


def test_mysql_ca_file_alone_means_verify_ca():
    assert parse_url("mysql://u:p@db/romarr?ssl-ca=/c/ca.pem").option("ssl_mode") == "VERIFY_CA"


@pytest.mark.parametrize("mode", ["DISABLED", "PREFERRED"])
def test_mysql_files_with_a_weak_mode_are_refused(mode):
    with pytest.raises(ValueError):
        parse_url(f"mysql://u:p@db/romarr?ssl-mode={mode}&ssl-ca=/c/ca.pem")


def test_mysql_required_mode_refuses_a_plaintext_session(monkeypatch):
    _, con = _fake_driver(monkeypatch, "pymysql", cipher="")
    with pytest.raises(DatabaseUnavailable, match="did not encrypt") as err:
        StateDatabase(parse_url("mariadb://u:secret@db/romarr?ssl-mode=REQUIRED"))
    assert con.closed
    assert "secret" not in str(err.value)
    assert not any("CREATE TABLE" in q for q in con.sql)


def test_mysqlclient_gets_the_mode_natively(monkeypatch):
    calls, _ = _fake_driver(monkeypatch, "MySQLdb", cipher="TLS_AES_128_GCM_SHA256")
    StateDatabase(parse_url("mysql://u:p@db/romarr?ssl-mode=VERIFY_CA&ssl-ca=/c/ca.pem"))
    assert calls[0]["ssl_mode"] == "VERIFY_CA" and calls[0]["ssl"] == {"ca": "/c/ca.pem"}
