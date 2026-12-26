"""Opt-in account roles with an exact, default-deny route policy."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from html import escape

from .moved_sqlite import FileTable, SqliteTables, sqlite_bytes
from .tables import Column, Table, key_for

log = logging.getLogger(__name__)

PUBLIC = frozenset({
    ("GET", "/"), ("GET", "/login"), ("POST", "/api/v1/login"),
    ("GET", "/api/health"),
    ("GET", "/apple-touch-icon.png"), ("GET", "/apple-touch-icon-precomposed.png"),
})
#: Cross-site OAuth/OpenID return endpoints that cannot carry the SameSite=Strict
#: session cookie; each handler authorizes solely via a single-use state token
#: minted by an authenticated admin.
STATE_CALLBACKS = frozenset({
    ("GET", "/api/v1/connect/steam/return"),
    ("GET", "/api/v1/cloud/oauth/callback"),
})
INBOX = "/api/v1/account-requests"
ACCOUNT = "/api/v1/account"
LIBRARY = "/api/v1/account-library"
DOWNLOAD = "/api/v1/account-download"
KEYS = "/api/v1/account-keys"
#: What the inbox's file is called: the state file's name, and this.
FILE_SUFFIX = ".account-requests.sqlite3"
KEY_PREFIX = "romarr-user-"
KEY_MAX_AGE = 86400
KEY_METHODS = frozenset({("GET", KEYS), ("POST", KEYS), ("DELETE", KEYS)})
SCOPED = {
    "request-only": KEY_METHODS | frozenset({("GET", ACCOUNT), ("GET", INBOX), ("POST", INBOX)}),
    "member": KEY_METHODS | frozenset({("GET", ACCOUNT), ("GET", INBOX), ("POST", INBOX),
                         ("GET", "/api/v1/account-platforms"), ("GET", LIBRARY), ("GET", DOWNLOAD)}),
}


def load_roles(value: str | None, mode: str) -> dict[str, str] | None:
    """An unset variable preserves legacy access. Invalid opt-in never falls back."""
    if value is None:
        return None
    if mode != "forward":
        raise ValueError("ROMARR_FORWARD_ROLES requires ROMARR_AUTH=forward")

    return _load_map(value, "ROMARR_FORWARD_ROLES", "proxy usernames")


def load_oidc_roles(value: str | None, mode: str) -> dict[str, str] | None:
    """Parse opt-in role assignments for verified OIDC groups."""
    if value is None:
        return None
    if mode in {"disabled", "forward"}:
        raise ValueError("ROMARR_OIDC_ROLE_GROUPS requires native authenticated OIDC")
    return _load_map(value, "ROMARR_OIDC_ROLE_GROUPS", "OIDC groups")


def _load_map(value: str, variable: str, identity_type: str) -> dict[str, str]:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate mapping key")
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
            f"{variable} must map exact {identity_type} to admin, member, or request-only"
        ) from None


def oidc_policy(client, groups: dict[str, str]) -> str:
    """Bind a role session to the current verification and mapping policy."""
    if client is None or not client.verify_signature or not client.issuer.startswith("https://"):
        return ""
    policy = json.dumps([client.issuer, client.client_id, groups], sort_keys=True)
    return hashlib.sha256(policy.encode()).hexdigest()


def key_policy(policy: str, owner_key: str) -> str:
    """Invalidate API keys when OIDC policy or the owner credential changes."""
    return hmac.new(owner_key.encode(), policy.encode(), hashlib.sha256).hexdigest() if policy and owner_key else ""


def oidc_principal(issuer: str, subject: str) -> str:
    """An inbox identity survives display-name changes and separates issuers."""
    identity = json.dumps([issuer, subject])
    return "oidc:" + hashlib.sha256(identity.encode()).hexdigest()


def library_key(game) -> str:
    """Avoid returning backend paths or IDs to the restricted browser."""
    scope = json.dumps([game.library_id, game.source, game.platform, str(game.id)])
    return hashlib.sha256(scope.encode()).hexdigest()


def render_portal(platforms, role: str, *, api_keys: bool = False) -> str:
    """Render the restricted UI without embedding user-controlled HTML."""
    options = "".join(
        f'<option value="{escape(p.slug, quote=True)}">{escape(p.name)}</option>' for p in platforms
    )
    member = (
        '<section><h2>Library</h2><label>Filter by title <input id="filter" type="search"></label>'
        '<button id="browse" type="button">Search library</button><ul id="library"></ul>'
        '<button id="more" type="button" hidden>Load more</button></section>'
        if role == "member" else ""
    )
    keys = (
        '<section><h2>API keys</h2><p>Keys expire after 24 hours.</p>'
        '<button id="new-key" type="button">Create API key</button>'
        '<output id="key-value" aria-live="polite"></output><ul id="keys"></ul></section>'
        if api_keys else ""
    )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>ROMarr account</title><main><h1>ROMarr account</h1>'
        + member
        + '<section><h2>My requests</h2><form id="request">'
        '<label>Game title <input id="title" required maxlength="160"></label> '
        '<label>Platform <select id="platform">' + options + '</select></label> '
        '<button type="submit">Submit request</button></form><ul id="requests"></ul></section>'
        + keys + '<p id="status" role="status"></p></main>'
        """<script>
const find = id => document.getElementById(id);
const status = message => { find('status').textContent = message; };
function listRow(list, title, platform) {
  const row = document.createElement('li');
  row.textContent = title + ' (' + platform + ')';
  list.append(row);
  return row;
}
function addLink(row, label, href) {
  if (!href) return;
  const link = document.createElement('a');
  link.href = href;
  link.textContent = label;
  link.rel = 'noreferrer';
  row.append(' ', link);
}
async function read(url, options) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Request failed.');
  return result;
}
async function requests() {
  const result = await read('/api/v1/account-requests');
  find('requests').replaceChildren();
  for (const entry of result.items) listRow(find('requests'), entry.title, entry.platform + ' · ' + entry.status);
}
find('request').onsubmit = async event => {
  event.preventDefault();
  const button = event.currentTarget.querySelector('button');
  button.disabled = true;
  try {
    await read('/api/v1/account-requests', {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-ROMarr-Request': '1'},
      body: JSON.stringify({title: find('title').value, platform: find('platform').value}),
    });
    find('title').value = '';
    await requests();
    status('Request sent.');
  } catch (error) {
    status(error.message);
  } finally {
    button.disabled = false;
  }
};
if (find('library')) {
  let offset = 0;
  let title = '';
  async function browse(reset) {
    find('browse').disabled = find('more').disabled = true;
    try {
      if (reset) {
        offset = 0;
        title = find('filter').value;
        find('library').replaceChildren();
      }
      const query = new URLSearchParams({title, offset});
      const result = await read('/api/v1/account-library?' + query);
      for (const game of result.items) {
        const row = listRow(find('library'), game.title, game.platform);
        addLink(row, 'Play in RomM', game.play);
        addLink(row, 'Download', game.download);
      }
      offset += result.items.length;
      find('more').hidden = !result.more;
    } catch (error) {
      status(error.message);
    } finally {
      find('browse').disabled = find('more').disabled = false;
    }
  }
  find('browse').onclick = () => browse(true);
  find('more').onclick = () => browse(false);
  browse(true);
}
if (find('new-key')) {
  const writeKey = (method, body) => read('/api/v1/account-keys', {
    method, headers: {'Content-Type': 'application/json', 'X-ROMarr-Request': '1'},
    body: JSON.stringify(body),
  });
  async function keys() {
    const result = await read('/api/v1/account-keys');
    find('keys').replaceChildren();
    for (const key of result.items) {
      const row = listRow(find('keys'), key.id, new Date(key.expires_at * 1000).toLocaleString());
      const remove = document.createElement('button');
      remove.textContent = 'Revoke';
      remove.onclick = async () => {
        remove.disabled = true;
        try {
          await writeKey('DELETE', {id: key.id});
          find('key-value').textContent = '';
          await keys();
        } catch (error) {
          status(error.message);
          remove.disabled = false;
        }
      };
      row.append(' ', remove);
    }
  }
  find('new-key').onclick = async function () {
    this.disabled = true;
    try {
      const result = await writeKey('POST', {});
      find('key-value').textContent = result.key;
      await keys();
    } catch (error) {
      status(error.message);
    } finally {
      this.disabled = false;
    }
  };
  keys().catch(error => status(error.message));
}
requests().catch(error => status(error.message));
</script></html>"""
    )


_LAYOUT = """
CREATE TABLE IF NOT EXISTS account_requests (
    id TEXT PRIMARY KEY, username TEXT NOT NULL, title TEXT NOT NULL,
    platform TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_request_reviews (
    request_id TEXT PRIMARY KEY REFERENCES account_requests(id) ON DELETE CASCADE,
    status TEXT NOT NULL, reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_keys (
    id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, username TEXT NOT NULL,
    role TEXT NOT NULL, policy TEXT NOT NULL, expires_at INTEGER NOT NULL
);
"""

#: The username as every database compares it: a key column holds 255
#: characters, a proxy's username can have 256, and MariaDB ignores spaces at
#: the end.
_ACCOUNT = Column("account", "key", computed=True)


def _account_of(row: dict) -> dict:
    name = row["username"]
    return {"account": key_for(name) if isinstance(name, str) else None}


REQUESTS = FileTable("account_requests", ("id",), Table(
    "romarr_account_requests", _ACCOUNT, Column("username"), Column("title"),
    Column("platform", "key"), Column("created_at", "time"), key_is_field=False), _account_of)
REVIEWS = FileTable("account_request_reviews", ("request_id",), Table(
    "romarr_account_reviews", Column("status", "key"), Column("reviewer"), Column("reviewed_at", "time"),
    key=Column("request_id", "key", required=True), key_is_field=False))
ACCOUNT_KEYS = FileTable("account_keys", ("id",), Table(
    "romarr_account_keys", _ACCOUNT, Column("digest", "key"), Column("username"), Column("role", "key"),
    Column("policy", "key"), Column("expires_at", "int"), key_is_field=False,
    unique=(("digest",),)), _account_of)         # also how a presented key is found
FILE_TABLES = (REQUESTS, REVIEWS, ACCOUNT_KEYS)
#: What the schema step creates (state_tables.py).
TABLES = tuple(of.table for of in FILE_TABLES)


def _prepare(con: sqlite3.Connection) -> None:
    """Give a SQLite file the inbox's layout."""
    con.executescript(_LAYOUT)


def inbox_in(database) -> bytes | None:
    """The inbox's file from the database's tables, or None when they are empty."""
    return database.query(lambda tx: sqlite_bytes(tx, FILE_TABLES, _prepare))


class Inbox:
    """Bounded suggestion inbox, independent of the download queue.

    In a private SQLite file, or in `database`'s `romarr_account_*` tables.
    Everything that counts or checks before it writes does both in one
    `run`, which no other change to the inbox can come between.
    """
    MAX_REQUESTS = 1000
    MAX_PER_ACCOUNT = 50
    MAX_KEYS = 5

    def __init__(self, path, database=None):
        self.path = path
        self._inbox = SqliteTables(path, FILE_TABLES, connect=self._connect, prepare=_prepare,
                                   database=database, scope="account-requests")
        # Now, so an orderly stop leaves the file up to date even when nobody
        # used the inbox. A failure is logged, and each use tries again.
        with contextlib.suppress(Exception):
            self._inbox.open()

    def _connect(self):
        """Open the file, adding the tables it does not have."""
        con = sqlite3.connect(self.path, timeout=5)
        try:
            con.execute("PRAGMA foreign_keys=ON")
            _prepare(con)
        except BaseException:
            con.close()
            raise
        return con

    def leave(self):
        """Write the file from the database, on an orderly stop."""
        self._inbox.leave()

    def _of(self, username):
        """The condition for one account's rows, and its bound parameters."""
        if self._inbox.database is None:
            return '"username" = ?', (username,)
        return '"account" = ? AND "username" = ?', (key_for(username), username)

    def list(self, username):
        """Return pending and reviewed inbox rows visible to the caller."""
        order = 'ORDER BY "created_at" DESC, "id" DESC LIMIT '

        def read(rows):
            if username is None:
                found = rows.find(REQUESTS, tail=f"{order}{self.MAX_REQUESTS}")
                reviews = rows.find(REVIEWS)
            else:
                where, params = self._of(username)
                found = rows.find(REQUESTS, where, params, f"{order}{self.MAX_PER_ACCOUNT}")
                marks = ", ".join("?" * len(found))
                reviews = (rows.find(REVIEWS, f'"request_id" IN ({marks})', [row["id"] for row in found])
                           if found else [])
            return found, {review["request_id"]: review for review in reviews}

        found, reviews = self._inbox.query(read, snapshot=True)
        listing = []
        for row in found:
            review = reviews.get(row["id"], {})
            item = {name: row[name] for name in ("id", "title", "platform", "created_at")}
            item["status"] = review.get("status", "pending")
            if username is None:
                item |= {"username": row["username"], "reviewer": review.get("reviewer"),
                         "reviewed_at": review.get("reviewed_at")}
            listing.append(item)
        return listing

    def review(self, item_id, status, reviewer):
        """Record the first owner's decision without dispatching a download."""
        def decide(rows):
            if not rows.get(REQUESTS, item_id):
                return "missing"
            if rows.get(REVIEWS, item_id):
                return "reviewed"
            rows.add(REVIEWS, {"request_id": item_id, "status": status, "reviewer": reviewer,
                               "reviewed_at": datetime.now(timezone.utc).isoformat()})
            return "saved"
        return self._inbox.run(decide)

    def add(self, username, title, platform):
        """File a request; None when it is a duplicate or the inbox is full."""
        item = {"id": uuid.uuid4().hex, "title": title, "platform": platform,
                "created_at": datetime.now(timezone.utc).isoformat(), "status": "pending"}
        where, params = self._of(username)

        def file(rows):
            mine = rows.find(REQUESTS, where, params, columns=("title", "platform"))
            if ({"title": title, "platform": platform} in mine or len(mine) >= self.MAX_PER_ACCOUNT
                    or rows.count(REQUESTS) >= self.MAX_REQUESTS):
                return False
            rows.add(REQUESTS, {"id": item["id"], "username": username, "title": title,
                                "platform": platform, "created_at": item["created_at"]})
            return True
        return item if self._inbox.run(file) else None

    def remove(self, item_id):
        """Delete a request and its review."""
        def delete(rows):
            rows.drop(REVIEWS, item_id)
            return bool(rows.drop(REQUESTS, item_id))
        return self._inbox.run(delete)

    def keys(self, username, policy):
        """Show unexpired key identifiers for the current account policy."""
        live, values = '"policy" = ? AND "expires_at" > ?', (policy, int(time.time()))
        order = 'ORDER BY "expires_at" DESC, "id"'
        if username is None:
            return self._inbox.query(lambda rows: rows.find(
                ACCOUNT_KEYS, live, values, f"{order} LIMIT 500",
                columns=("id", "expires_at", "username", "role")))
        where, params = self._of(username)
        return self._inbox.query(lambda rows: rows.find(
            ACCOUNT_KEYS, f"{where} AND {live}", (*params, *values), order, columns=("id", "expires_at")))

    def create_key(self, username, role, policy):
        """Return the generated value once and retain only its digest."""
        raw = KEY_PREFIX + secrets.token_urlsafe(32)
        now = int(time.time())
        key = {"id": uuid.uuid4().hex, "digest": hashlib.sha256(raw.encode()).hexdigest(),
               "username": username, "role": role, "policy": policy, "expires_at": now + KEY_MAX_AGE}
        where, params = self._of(username)

        def issue(rows):
            rows.remove(ACCOUNT_KEYS, '"expires_at" <= ?', (now,))
            if rows.count(ACCOUNT_KEYS, f'{where} AND "policy" = ?', (*params, policy)) >= self.MAX_KEYS:
                return False
            rows.add(ACCOUNT_KEYS, key)
            return True
        if not self._inbox.run(issue):
            return None
        return {"id": key["id"], "key": raw, "expires_at": key["expires_at"]}

    def key_account(self, raw, policy):
        """Resolve a current credential under the policy that issued it."""
        digest = hashlib.sha256(raw.encode()).hexdigest()
        try:
            found = self._inbox.query(lambda rows: rows.find(
                ACCOUNT_KEYS, '"digest" = ? AND "policy" = ? AND "expires_at" > ?',
                (digest, policy, int(time.time())), columns=("role", "username")))
        except OSError as err:
            log.warning("An account API key was refused, because it could not be checked: %s", err)
            return "", ""
        return (found[0]["role"], found[0]["username"]) if found else ("", "")

    def revoke_key(self, key_id, username):
        """Remove an owned key, or let the installation owner revoke any key."""
        if username is None:
            return bool(self._inbox.run(lambda rows: rows.drop(ACCOUNT_KEYS, key_id)))
        where, params = self._of(username)
        return bool(self._inbox.run(lambda rows: rows.remove(
            ACCOUNT_KEYS, f'"id" = ? AND {where}', (key_id, *params))))

    def remove_outdated_keys(self, username, role, policy):
        """Revoke older key grants after a fresh OIDC account check."""
        where, params = self._of(username)

        def revoke(rows):
            # Compared here, so a role no column could hold is not a match.
            for key in rows.find(ACCOUNT_KEYS, where, params, columns=("id", "role", "policy")):
                if (key["role"], key["policy"]) != (role, policy):
                    rows.drop(ACCOUNT_KEYS, key["id"])
        self._inbox.run(revoke)
