"""Datadog: post each event to Datadog's event stream.

Uses the v2 Events API, ``POST https://event-management-intake.<site>/api/v2/events``
with only a ``DD-API-KEY`` header. (The v1 ``/api/v1/events`` endpoint is
deprecated and, per Datadog's reference, open only to organizations that
used it before, so a new account could not use it.) Each event is an
``alert`` event whose status follows ROMarr's event: ``error`` for a failure,
``warn`` for a bad dump, ``ok`` for the rest. Tags are ``romarr``,
``event:<event>`` and ``platform:<platform>`` in Datadog's tag form.

The text is sent as plain text with every ``@`` followed by a zero-width
space, so a title such as ``@team`` can never notify anybody.

The Test button calls ``GET https://api.<site>/api/v1/validate``, which
checks the API key against the chosen site and posts nothing.
"""

from __future__ import annotations

import re
import urllib.parse

from . import Connector
from .. import notify
from ._base import fail, reason, request, require, value

#: Hosts per Datadog site. ``{site}`` is filled in; tests swap in a local
#: server address with no placeholder.
INTAKE = "https://event-management-intake.{site}"
API = "https://api.{site}"
#: Every Datadog site, as its "site parameter" (Datadog: Getting Started with
#: Datadog Sites). A key is only ever sent to one of these hosts.
SITES = ("datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com", "datadoghq.eu",
         "ap1.datadoghq.com", "ap2.datadoghq.com", "uk1.datadoghq.com", "ddog-gov.com",
         "us2.ddog-gov.com")
DEFAULT_SITE = "datadoghq.com"
#: Alert status per event; the rest are "ok".
STATUS = {notify.ON_FAILURE: "error", notify.ON_BAD_DUMP: "warn"}
TITLE_LIMIT = 500
MESSAGE_LIMIT = 4000
TAG_LIMIT = 200


def site(cfg: dict) -> str:
    """The configured site as Datadog's site parameter, or '' if unknown.

    Accepts the parameter itself or the address of the Datadog app, so
    ``https://app.datadoghq.eu`` and ``datadoghq.eu`` both work.
    """
    raw = value(cfg, "site").lower()
    if "://" in raw:
        raw = urllib.parse.urlsplit(raw).hostname or ""
    raw = raw.strip().strip("/")
    for prefix in ("app.", "api."):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
    raw = raw or DEFAULT_SITE
    return raw if raw in SITES else ""


def _quiet(text: str) -> str:
    """No ``@mention`` survives: a zero-width space follows every ``@``."""
    return str(text).replace("@", "@​")


def _clip(text: str, limit: int) -> str:
    text = str(text).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def tag(name: str, raw: str) -> str:
    """``name:value`` in Datadog's tag form, or '' when nothing is left."""
    cleaned = re.sub(r"[^\w\-:./]+", "_", str(raw).lower()).strip("_")
    return f"{name}:{cleaned}"[:TAG_LIMIT] if cleaned else ""


def event_body(message) -> dict:
    """The v2 Events API body for `message`."""
    text = "\n".join([*(part for part in (message.body, *message.reasons) if part),
                      *([message.url] if message.url else [])])
    tags = ["romarr"] + [t for t in (tag("event", message.event),
                                     tag("platform", message.platform)) if t]
    custom = {"event": message.event}
    for name, val in (("platform", message.platform), ("reasons", list(message.reasons)),
                      ("url", message.url)):
        if val:
            custom[name] = val
    attributes = {"category": "alert", "integration_id": "custom-events",
                  "title": _clip(_quiet(message.title or message.event), TITLE_LIMIT),
                  "tags": tags,
                  "attributes": {"status": STATUS.get(message.event, "ok"), "custom": custom}}
    if text.strip():
        attributes["message"] = _clip(_quiet(text), MESSAGE_LIMIT)
    return {"data": {"type": "event", "attributes": attributes}}


def _settings(cfg: dict) -> tuple[str, str]:
    """``(site, "")`` or ``("", why not)``."""
    if require(cfg, "key"):
        return "", "Datadog needs an API key"
    chosen = site(cfg)
    if not chosen:
        return "", ("unknown Datadog site; use the one on your My Preferences page: "
                    + ", ".join(SITES))
    return chosen, ""


def send(cfg: dict, message) -> bool:
    chosen, problem = _settings(cfg)
    if problem:
        return fail(problem)
    url = INTAKE.format(site=chosen) + "/api/v2/events"
    return request("POST", url, payload=event_body(message),
                   headers={"DD-API-KEY": value(cfg, "key")})[0]


def test(cfg: dict) -> tuple[bool, str]:
    """Check the API key against the site; nothing is posted."""
    chosen, problem = _settings(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    delivered, status, body = request("GET", API.format(site=chosen) + "/api/v1/validate",
                                      headers={"DD-API-KEY": value(cfg, "key")})
    if not delivered:
        if status == 403:
            return False, (f"Datadog refused the API key on {chosen}. Check the key, and "
                           "that this is the site on your My Preferences page.")
        return False, "Datadog did not answer: " + reason()
    if isinstance(body, dict) and body.get("valid") is True:
        return True, f"Datadog accepted the API key on {chosen}"
    return False, "Datadog did not confirm the API key"


CONNECTORS = (
    Connector(
        type="datadog", label="Datadog", category="monitoring",
        summary="Posts each event to Datadog's event stream, tagged romarr and by event and "
                "platform, with failures as error events.",
        help="A Datadog API key and your Datadog site.",
        fields=("key", "site"),
        required=("key",),
        field_labels={"key": "API Key", "site": "Site"},
        field_help={
            "key": "A Datadog API key: Organization Settings > API Keys. No application "
                   "key is needed.",
            "site": "Optional. Your Datadog site as shown at the top of the My Preferences "
                    "page: datadoghq.com (the default), us3.datadoghq.com, us5.datadoghq.com, "
                    "datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, uk1.datadoghq.com, "
                    "ddog-gov.com or us2.ddog-gov.com.",
        },
        send=send, test=test,
        upstream_url="https://docs.datadoghq.com/api/latest/events/post-an-event/",
        credit="Datadog is a monitoring and analytics platform by Datadog, Inc.",
    ),
)
