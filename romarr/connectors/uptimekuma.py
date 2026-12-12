"""Uptime Kuma: turn each event into a heartbeat on a Push monitor.

A Push monitor in Uptime Kuma does not probe anything itself; it waits for
requests to ``/api/push/<token>``. ROMarr sends one per event: ``status=down``
when a download failed or a bad dump was imported, ``status=up`` for
everything else, with a one-line summary as ``msg``. The monitor's history
becomes a timeline of what ROMarr did, and a failure turns it red until the
next good event.

The push URL is the credential (anyone holding it can push), so it lives in
the ``url`` field and only its host is ever logged.
"""

from __future__ import annotations

import urllib.parse

from . import Connector
from .. import notify
from ._base import base_url, deliver_test, fail, ok, reason, request, require

#: Events that mark the monitor down. Every other event marks it up.
DOWN_EVENTS = (notify.ON_FAILURE, notify.ON_BAD_DUMP)
#: Uptime Kuma keeps about 250 characters of a push message.
MSG_LIMIT = 250
#: The query values ROMarr sets itself; any others in the pasted URL stay.
_OWN = ("status", "msg", "ping")


def _clip(text: str, limit: int) -> str:
    """`text` on one line, cut to `limit` characters with an ellipsis."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _push_url(cfg: dict) -> tuple[str, str]:
    """The configured push URL, or ``("", why it cannot be used)``."""
    url = base_url(cfg)
    if not url:
        return "", "enter the push URL as an http:// or https:// address"
    path = urllib.parse.urlsplit(url).path
    _before, marker, token = path.partition("/api/push/")
    token = token.strip("/")
    if not marker or not token or "/" in token:
        return "", ("this is not a push URL: copy it from a monitor of type Push "
                    "in Uptime Kuma (it contains /api/push/)")
    return url, ""


def _summary(message) -> str:
    """The title and the first part of the body, as Kuma's ``msg``."""
    text = message.title
    body = " ".join(str(message.body or "").split())
    if body:
        text = f"{text} — {body}"
    return _clip(text, MSG_LIMIT)


def push_url(url: str, status: str, msg: str) -> str:
    """`url` with ``status``, ``msg`` and an empty ``ping`` as its query."""
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k not in _OWN]
    query += [("status", status), ("msg", msg), ("ping", "")]
    return urllib.parse.urlunsplit(parts._replace(
        query=urllib.parse.urlencode(query, quote_via=urllib.parse.quote)))


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Uptime Kuma needs the push URL of a Push monitor")
    url, problem = _push_url(cfg)
    if problem:
        return fail(problem)
    status = "down" if message.event in DOWN_EVENTS else "up"
    delivered, code, body = request("GET", push_url(url, status, _summary(message)))
    if not delivered:
        if code == 404:
            return fail("Uptime Kuma has no active Push monitor for this URL; check the "
                        f"monitor exists and is not paused ({reason()})", code)
        return False
    if isinstance(body, dict) and body.get("ok") is False:
        return fail("Uptime Kuma refused the push: " + str(body.get("msg") or "no reason given"))
    return ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Push one 'up' heartbeat carrying the test message."""
    if require(cfg, "url"):
        return False, "Enter the Push URL first."
    _url, problem = _push_url(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    return deliver_test(send, cfg, "Uptime Kuma took the test push; the monitor shows it as up")


CONNECTORS = (
    Connector(
        type="uptimekuma", label="Uptime Kuma", category="monitoring",
        summary="Pushes every event to an Uptime Kuma Push monitor: failures and bad dumps "
                "mark it down, everything else marks it up.",
        help="The Push URL of a monitor of type Push in Uptime Kuma, e.g. "
             "https://kuma.example.org/api/push/AbC123xyz. Copy it from the monitor's "
             "settings; any ?status=up&msg=OK&ping= on the end is fine, ROMarr sets those.",
        fields=("url",),
        required=("url",),
        field_labels={"url": "Push URL"},
        send=send, test=test,
        upstream_url="https://github.com/louislam/uptime-kuma/wiki/Internal-API",
        credit="Uptime Kuma is an open-source monitoring tool by Louis Lam and contributors.",
    ),
)
