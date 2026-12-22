"""The databases the table tests run on.

SQLite always. ROMARR_TEST_DATABASE_URLS adds servers, separated by spaces:
`.github/workflows/database-tls.yml` gives a PostgreSQL and a MariaDB one. Each
test empties the database it is given, so never name one that is in use.
"""

from __future__ import annotations

import os

import pytest

from romarr.state_db import StateDatabase, parse_url

SERVERS = os.environ.get("ROMARR_TEST_DATABASE_URLS", "").split()


def _name(url: str) -> str:
    return url.partition(":")[0]


@pytest.fixture(params=["sqlite", *SERVERS], ids=_name)
def database_url(request, tmp_path):
    """The URL of an empty database, once for each kind."""
    if request.param == "sqlite":
        return f"sqlite:///{tmp_path}/state.db"
    empty(request.param)
    return request.param


def has_mode(path, mode: int) -> bool:
    """Whether a file has these permissions. Windows has none to look at."""
    return os.name == "nt" or path.stat().st_mode & 0o777 == mode


def connect(url: str) -> StateDatabase:
    """Open a database that `database_url` gave."""
    return StateDatabase(parse_url(url))


def tables(database: StateDatabase) -> list[str]:
    """The names of ROMarr's tables in a database."""
    if database.url.kind == "sqlite":
        sql = "SELECT name FROM sqlite_master WHERE type = 'table'"
    else:
        schema = "DATABASE()" if database.url.kind == "mysql" else "current_schema()"
        sql = f"SELECT table_name FROM information_schema.tables WHERE table_schema = {schema}"
    return sorted(row[0] for row in database.query(lambda tx: tx.rows(sql))
                  if row[0].startswith("romarr_"))


def empty(url: str) -> None:
    """Drop every ROMarr table on a server."""
    database = connect(url)
    names = tables(database)
    database._transaction(lambda cursor: [cursor.execute(f"DROP TABLE {name}") for name in names])
    database.close()
