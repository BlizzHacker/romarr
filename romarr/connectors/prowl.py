"""Prowl: push each event to iOS through Prowl.

Uses Prowl's long-standing public API, ``POST /publicapi/add`` as a form,
the same call Sonarr and Radarr make. Prowl answers in XML, with the reason
in an ``<error code="...">`` element when it refuses a push, so this module
reads the answer itself instead of the shared JSON helper: the shared helper
does not hand back the body of an error answer.

Limits are Prowl's: application 256 bytes, event 1,024 bytes, description
10,000 bytes, link 512 characters. Each API key may make 1,000 calls an hour.
"""

from __future__ import annotations

import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from xml.etree import ElementTree

from .. import notify
from . import Connector
from ._base import USER_AGENT, fail, lines, ok, require, value

log = logging.getLogger(__name__)

#: Prowl's public API. A module constant so tests can point it at a local
#: server.
API = "https://api.prowlapp.com/publicapi"

APPLICATION = "ROMarr"
EVENT_BYTES = 1024
DESCRIPTION_BYTES = 10000
URL_CHARS = 512

_KEY = re.compile(r"^[0-9a-fA-F]{40}$")

#: What to do about the error codes Prowl documents.
_HINTS = {
    401: "check the API key (log in at prowl.app and copy it from your API keys)",
    406: "this address has used up its Prowl API calls for the hour; they come back "
         "within the hour",
    500: "Prowl had a problem on its side; it usually passes",
}


def _cut(text: str, limit: int) -> str:
    """`text` cut to at most `limit` UTF-8 bytes, never mid-character."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit - 3].decode("utf-8", "ignore").rstrip() + "…"


def _keys(cfg: dict) -> list[str]:
    return [part for part in re.split(r"[,;\s]+", value(cfg, "key")) if part]


def _priority(cfg: dict) -> int | None:
    raw = value(cfg, "priority")
    if not raw:
        return 0
    try:
        number = int(raw)
    except ValueError:
        return None
    return number if -2 <= number <= 2 else None


def _post(url: str, form: dict) -> tuple[int, bytes, str]:
    """POST a form; ``(status, body, problem)``. Never raises."""
    if urllib.parse.urlsplit(url).scheme.lower() not in ("http", "https"):
        return 0, b"", "not an http(s) address"
    request = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(),
                                     method="POST")
    request.add_header("User-Agent", USER_AGENT)
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=notify.TIMEOUT) as response:
            return response.status, response.read(65536), ""
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(65536)
        except OSError:
            body = b""
        return exc.code, body, ""
    except Exception as exc:              # Prowl being unreachable is routine
        log.warning("Prowl not reached: %s", exc.__class__.__name__)
        return 0, b"", exc.__class__.__name__


def _answer(body: bytes) -> tuple[str, int, str]:
    """``(kind, code, text)`` from Prowl's XML: kind is success, error or ''."""
    head = body[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:   # never expand entities
        return "", 0, ""
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return "", 0, ""
    for node in root.iter():
        if node.tag in ("success", "error"):
            try:
                code = int(node.get("code") or 0)
            except ValueError:
                code = 0
            return node.tag, code, " ".join((node.text or "").split())[:240]
    return "", 0, ""


def send(cfg: dict, message) -> bool:
    if require(cfg, "key"):
        return fail("Prowl needs its API key")
    keys = _keys(cfg)
    if not all(_KEY.match(key) for key in keys):
        return fail("a Prowl API key is 40 characters, 0-9 and a-f; check for a "
                    "missing or extra character")
    priority = _priority(cfg)
    if priority is None:
        return fail("the Prowl priority must be a whole number from -2 to 2")
    form = {"apikey": ",".join(keys), "application": APPLICATION,
            "event": _cut(message.title, EVENT_BYTES), "priority": str(priority)}
    description = "\n".join(lines(message))
    if description:
        form["description"] = _cut(description, DESCRIPTION_BYTES)
    if message.url and len(message.url) <= URL_CHARS:
        form["url"] = message.url
    status, body, problem = _post(f"{API}/add", form)
    if not status:
        return fail(f"could not reach Prowl ({problem})")
    kind, code, text = _answer(body)
    if kind == "success":
        return ok()
    if kind == "error":
        code = code or status
        hint = _HINTS.get(code, "")
        detail = "; ".join(part for part in (text, hint) if part)
        return fail(f"Prowl refused the push (code {code})"
                    + (f": {detail}" if detail else ""), code)
    if 200 <= status < 300:
        return ok()
    return fail(f"Prowl answered HTTP {status}", status)


CONNECTORS = (
    Connector(
        type="prowl", label="Prowl", category="push",
        summary="Pushes grabs, imports and failures to iPhone and iPad through Prowl, "
                "with a priority you choose.",
        help="Your Prowl API key: log in at prowl.app and copy it from your API keys.",
        fields=("key", "priority"),
        required=("key",),
        field_labels={"key": "API Key", "priority": "Priority"},
        field_help={
            "key": "Your Prowl API key, 40 characters: log in at prowl.app and copy it "
                   "from your API keys. Several keys, comma separated, reach several "
                   "accounts.",
            "priority": "Optional. -2 (very low) to 2 (emergency); empty is 0 (normal). "
                        "Emergency can break through quiet hours, depending on your "
                        "Prowl settings.",
        },
        send=send,
        upstream_url="https://www.prowl.app/api",
        credit="Prowl is a service of Prowl Solutions LLC.",
    ),
)
