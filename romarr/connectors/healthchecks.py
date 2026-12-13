"""Healthchecks.io: ping a check on every event, and signal failures at once.

Works with the hosted service (``hc-ping.com``) and with a self-hosted
Healthchecks, by UUID or by ping key and slug. A grab, import, upgrade or
update pings the check's URL; a failure or a bad dump pings ``<url>/fail``,
so the check goes down immediately instead of waiting out its grace time.

The event's text travels as the request body, which Healthchecks stores with
the ping, so the check's event log reads like ROMarr's history. The body is
cut to 10,000 bytes, the self-hosted default ``PING_BODY_LIMIT`` (the hosted
service keeps 100 kB), on a whole UTF-8 character.

The Test button uses the documented ``/log`` endpoint, which records an
entry without changing the check's status, and answers 404 for a check that
does not exist.
"""

from __future__ import annotations

import re
import urllib.parse

from . import Connector
from .. import notify
from ._base import base_url, fail, ok, plain, reason, request, require, test_message

#: Events that ping ``/fail``. Every other event is a success ping.
FAIL_EVENTS = (notify.ON_FAILURE, notify.ON_BAD_DUMP)
#: Bytes of body to send: the self-hosted default PING_BODY_LIMIT.
BODY_LIMIT = 10_000
_TEXT = {"Content-Type": "text/plain; charset=utf-8"}
_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
#: Endpoint suffixes a pasted UUID ping URL may already carry.
_SUFFIXES = ("start", "fail", "log")


def clip_bytes(text: str, limit: int = BODY_LIMIT) -> bytes:
    """`text` as UTF-8, at most `limit` bytes, never splitting a character."""
    raw = str(text).encode("utf-8")
    if len(raw) <= limit:
        return raw
    marker = "…".encode("utf-8")
    cut = raw[:max(limit - len(marker), 0)].decode("utf-8", "ignore")
    return cut.encode("utf-8") + marker


def _ping_url(cfg: dict) -> tuple[str, str]:
    """The check's base ping URL, or ``("", why it cannot be used)``.

    A UUID URL pasted with ``/start``, ``/fail``, ``/log`` or an exit status
    on the end is trimmed back to the check itself. Slug URLs are left alone:
    a slug may legitimately be ``log``.
    """
    url = base_url(cfg)
    if not url:
        return "", "enter the ping URL as an http:// or https:// address"
    parts = urllib.parse.urlsplit(url)
    segments = parts.path.rstrip("/").split("/")
    if len(segments) >= 2 and _UUID.fullmatch(segments[-2]) and (
            segments[-1] in _SUFFIXES
            or (segments[-1].isdigit() and int(segments[-1]) <= 255)):
        segments = segments[:-1]
    path = "/".join(segments)
    if not path.strip("/"):
        return "", ("the ping URL must end with the check's UUID or ping key and slug, "
                    "e.g. https://hc-ping.com/<uuid>")
    return urllib.parse.urlunsplit(parts._replace(path=path)), ""


def endpoint(url: str, suffix: str) -> str:
    """`url` with `suffix` (``/fail``, ``/log``) added to its path."""
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(parts._replace(path=parts.path.rstrip("/") + suffix))


def _not_recorded(body) -> str:
    """Why a 200 answer still means the ping was dropped, or ''."""
    text = body.strip().lower() if isinstance(body, str) else ""
    if text.startswith("ok (not found)"):
        return ("Healthchecks has no check with this ping URL (it answered "
                "'OK (not found)'); copy the URL again from the check's page")
    if text.startswith("ok (rate limited)"):
        return ("Healthchecks rate-limited the ping and did not record it; it takes "
                "about five pings a minute per check")
    return ""


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Healthchecks needs the check's ping URL")
    url, problem = _ping_url(cfg)
    if problem:
        return fail(problem)
    target = endpoint(url, "/fail") if message.event in FAIL_EVENTS else url
    delivered, _status, body = request("POST", target, data=clip_bytes(plain(message)),
                                       headers=_TEXT)
    if not delivered:
        return False
    why = _not_recorded(body)
    return fail(why) if why else ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Log a test entry on the check without changing its status."""
    if require(cfg, "url"):
        return False, "Enter the Ping URL first."
    url, problem = _ping_url(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    delivered, status, body = request("POST", endpoint(url, "/log"),
                                      data=clip_bytes(plain(test_message())), headers=_TEXT)
    if not delivered:
        if status == 404:
            return False, ("Healthchecks has no check at this ping URL. Copy it again "
                           "from the check's page.")
        return False, "Not delivered: " + reason()
    why = _not_recorded(body)
    if why:
        return False, why[0].upper() + why[1:] + "."
    return True, "Logged a test entry on the check without changing its status"


CONNECTORS = (
    Connector(
        type="healthchecks", label="Healthchecks.io", category="monitoring",
        summary="Pings a Healthchecks.io check on every event and signals a failure the "
                "moment a download fails or a bad dump is imported.",
        help="The check's ping URL, from its page in Healthchecks.io or your own "
             "instance, e.g. https://hc-ping.com/<uuid> or https://hc-ping.com/<ping-key>/<slug>. "
             "Leave off /start or /fail; ROMarr adds /fail itself.",
        fields=("url",),
        required=("url",),
        field_labels={"url": "Ping URL"},
        send=send, test=test,
        upstream_url="https://healthchecks.io/docs/http_api/",
        credit="Healthchecks.io is an open-source cron and heartbeat monitor by Pēteris Caune.",
    ),
)
