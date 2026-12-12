"""Opt-in account roles with an exact, default-deny route policy."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from html import escape

PUBLIC = frozenset({
    ("GET", "/"), ("GET", "/login"), ("POST", "/api/v1/login"),
    ("GET", "/api/health"),
})
INBOX = "/api/v1/account-requests"
ACCOUNT = "/api/v1/account"
LIBRARY = "/api/v1/account-library"
DOWNLOAD = "/api/v1/account-download"
SCOPED = {
    "request-only": frozenset({("GET", ACCOUNT), ("GET", INBOX), ("POST", INBOX)}),
    "member": frozenset({("GET", ACCOUNT), ("GET", INBOX), ("POST", INBOX),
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


def oidc_principal(issuer: str, subject: str) -> str:
    """An inbox identity survives display-name changes and separates issuers."""
    identity = json.dumps([issuer, subject])
    return "oidc:" + hashlib.sha256(identity.encode()).hexdigest()


def library_key(game) -> str:
    """Avoid returning backend paths or IDs to the restricted browser."""
    scope = json.dumps([game.library_id, game.source, game.platform, str(game.id)])
    return hashlib.sha256(scope.encode()).hexdigest()


def render_portal(platforms, role: str) -> str:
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
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>ROMarr account</title><main><h1>ROMarr account</h1>'
        + member
        + '<section><h2>My requests</h2><form id="request">'
        '<label>Game title <input id="title" required maxlength="180"></label> '
        '<label>Platform <select id="platform">' + options + '</select></label> '
        '<button type="submit">Submit request</button></form><ul id="requests"></ul></section>'
        '<p id="status" role="status"></p></main>'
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
  for (const entry of result.items) listRow(find('requests'), entry.title, entry.platform);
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
