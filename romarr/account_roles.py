"""Opt-in account roles with an exact, default-deny route policy."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from html import escape

PUBLIC = frozenset({
    ("GET", "/"), ("GET", "/login"), ("POST", "/api/v1/login"),
    ("GET", "/api/health"),
    ("GET", "/apple-touch-icon.png"), ("GET", "/apple-touch-icon-precomposed.png"),
})
INBOX = "/api/v1/account-requests"
ACCOUNT = "/api/v1/account"
LIBRARY = "/api/v1/account-library"
DOWNLOAD = "/api/v1/account-download"
KEYS = "/api/v1/account-keys"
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


class Inbox:
    """Bounded suggestion inbox, independent of the download queue."""
    def __init__(self, path):
        self.path = path

    @contextmanager
    def _connection(self):
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            with con:
                con.execute("""CREATE TABLE IF NOT EXISTS account_requests (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL, title TEXT NOT NULL,
                    platform TEXT NOT NULL, created_at TEXT NOT NULL
                )""")
                con.execute("""CREATE TABLE IF NOT EXISTS account_request_reviews (
                    request_id TEXT PRIMARY KEY REFERENCES account_requests(id) ON DELETE CASCADE,
                    status TEXT NOT NULL, reviewer TEXT NOT NULL, reviewed_at TEXT NOT NULL
                )""")
                con.execute("""CREATE TABLE IF NOT EXISTS account_keys (
                    id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, username TEXT NOT NULL,
                    role TEXT NOT NULL, policy TEXT NOT NULL, expires_at INTEGER NOT NULL
                )""")
                yield con
        finally:
            con.close()

    def list(self, username):
        """Return pending and reviewed inbox rows visible to the caller."""
        listing = ("SELECT requests.id, requests.title, requests.platform, requests.created_at, "
                   "COALESCE(reviews.status, 'pending') AS status")
        join = (" FROM account_requests AS requests LEFT JOIN account_request_reviews AS reviews "
                "ON requests.id=reviews.request_id")
        order = " ORDER BY requests.created_at DESC, requests.id DESC LIMIT "
        with self._connection() as con:
            if username is None:
                rows = con.execute(listing + ", requests.username, reviews.reviewer, reviews.reviewed_at"
                                   + join + order + "1000")
            else:
                rows = con.execute(listing + join + " WHERE requests.username=?" + order + "50", (username,))
            return [dict(row) for row in rows]

    def review(self, item_id, status, reviewer):
        """Record the first owner's decision without dispatching a download."""
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            if not con.execute("SELECT 1 FROM account_requests WHERE id=?", (item_id,)).fetchone():
                return "missing"
            changed = con.execute(
                "INSERT OR IGNORE INTO account_request_reviews VALUES (?, ?, ?, ?)",
                (item_id, status, reviewer, datetime.now(timezone.utc).isoformat()),
            ).rowcount
            return "saved" if changed else "reviewed"

    def add(self, username, title, platform):
        item = {"id": uuid.uuid4().hex, "title": title, "platform": platform,
                "created_at": datetime.now(timezone.utc).isoformat(), "status": "pending"}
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

    def keys(self, username, policy):
        """Show unexpired key identifiers for the current account policy."""
        with self._connection() as con:
            now = int(time.time())
            if username is None:
                rows = con.execute(
                    "SELECT id, expires_at, username, role FROM account_keys "
                    "WHERE policy=? AND expires_at>? ORDER BY expires_at DESC, id LIMIT 500",
                    (policy, now),
                )
            else:
                rows = con.execute(
                    "SELECT id, expires_at FROM account_keys "
                    "WHERE username=? AND policy=? AND expires_at>? ORDER BY expires_at DESC, id",
                    (username, policy, now),
                )
            return [dict(row) for row in rows]

    def create_key(self, username, role, policy):
        """Return the generated value once and retain only its digest."""
        raw = KEY_PREFIX + secrets.token_urlsafe(32)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        now = int(time.time())
        expires = now + KEY_MAX_AGE
        key_id = uuid.uuid4().hex
        with self._connection() as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM account_keys WHERE expires_at<=?", (now,))
            count = con.execute(
                "SELECT COUNT(*) FROM account_keys WHERE username=? AND policy=?",
                (username, policy),
            ).fetchone()[0]
            if count >= 5:
                return None
            con.execute("INSERT INTO account_keys VALUES (?, ?, ?, ?, ?, ?)",
                        (key_id, digest, username, role, policy, expires))
        return {"id": key_id, "key": raw, "expires_at": expires}

    def key_account(self, raw, policy):
        """Resolve a current credential under the policy that issued it."""
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self._connection() as con:
            row = con.execute(
                "SELECT role, username FROM account_keys WHERE digest=? AND policy=? AND expires_at>?",
                (digest, policy, int(time.time())),
            ).fetchone()
        return tuple(row) if row else ("", "")

    def revoke_key(self, key_id, username):
        """Remove an owned key, or let the installation owner revoke any key."""
        with self._connection() as con:
            if username is None:
                return bool(con.execute("DELETE FROM account_keys WHERE id=?", (key_id,)).rowcount)
            return bool(con.execute("DELETE FROM account_keys WHERE id=? AND username=?",
                                    (key_id, username)).rowcount)

    def remove_outdated_keys(self, username, role, policy):
        """Revoke older key grants after a fresh OIDC account check."""
        with self._connection() as con:
            con.execute("DELETE FROM account_keys WHERE username=? AND (role!=? OR policy!=?)",
                        (username, role, policy))
