"""Opt-in forward-auth roles with an exact, default-deny route policy."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

PUBLIC = frozenset({
    ("GET", "/"), ("GET", "/login"), ("POST", "/api/v1/login"),
    ("GET", "/api/health"),
})
INBOX = "/api/v1/account-requests"
ACCOUNT = "/api/v1/account"
SCOPED = {
    "request-only": frozenset({("GET", ACCOUNT), ("GET", INBOX), ("POST", INBOX)}),
    "member": frozenset({("GET", ACCOUNT), ("GET", INBOX), ("POST", INBOX),
                         ("GET", "/api/v1/account-platforms")}),
}


def load_roles(value: str | None, mode: str) -> dict[str, str] | None:
    """An unset variable preserves legacy access. Invalid opt-in never falls back."""
    if value is None:
        return None
    if mode != "forward":
        raise ValueError("ROMARR_FORWARD_ROLES requires ROMARR_AUTH=forward")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate username")
            result[key] = value
        return result

    try:
        parsed = json.loads(value, object_pairs_hook=unique)
        allowed = {"admin", *SCOPED}
        if not isinstance(parsed, dict) or any(
            not k or len(k) > 256 or k.strip() != k or not k.isprintable()
            or not isinstance(v, str) or v not in allowed
            for k, v in parsed.items()
        ):
            raise ValueError
        return parsed
    except ValueError:
        raise ValueError(
            "ROMARR_FORWARD_ROLES must be a JSON object mapping exact proxy usernames "
            "to admin, member, or request-only"
        ) from None


class Inbox:
    """Bounded suggestion inbox, independent of the download queue."""
    def __init__(self, path):
        self.path = path

    @contextmanager
    def _connection(self):
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            with con:
                con.execute("""CREATE TABLE IF NOT EXISTS account_requests (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL, title TEXT NOT NULL,
                    platform TEXT NOT NULL, created_at TEXT NOT NULL
                )""")
                yield con
        finally:
            con.close()

    def list(self, username):
        with self._connection() as con:
            sql = "SELECT id, title, platform, created_at"
            if username is None:
                rows = con.execute(sql + ", username FROM account_requests "
                                   "ORDER BY created_at DESC, id DESC LIMIT 1000")
            else:
                rows = con.execute(sql + " FROM account_requests WHERE username=? "
                                   "ORDER BY created_at DESC, id DESC LIMIT 50", (username,))
            return [dict(row) for row in rows]

    def add(self, username, title, platform):
        item = {"id": uuid.uuid4().hex, "title": title, "platform": platform,
                "created_at": datetime.now(timezone.utc).isoformat()}
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            duplicate = con.execute(
                "SELECT 1 FROM account_requests WHERE username=? AND title=? AND platform=?",
                (username, title, platform),
            ).fetchone()
            full = (con.execute("SELECT COUNT(*) FROM account_requests").fetchone()[0] >= 1000
                    or con.execute("SELECT COUNT(*) FROM account_requests WHERE username=?",
                                   (username,)).fetchone()[0] >= 50)
            if duplicate or full:
                return None
            con.execute("INSERT INTO account_requests VALUES (?, ?, ?, ?, ?)",
                        (item["id"], username, title, platform, item["created_at"]))
        return item

    def remove(self, item_id):
        with self._connection() as con:
            return bool(con.execute("DELETE FROM account_requests WHERE id=?", (item_id,)).rowcount)
