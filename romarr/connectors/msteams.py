"""Microsoft Teams: post each event into a channel as an Adaptive Card.

Teams takes webhook posts through its Workflows app (Power Automate). The
"Send webhook alerts to a channel" template, or any workflow that starts with
"When a Teams webhook request is received", gives a URL that accepts an
Adaptive Card message envelope::

    {"type": "message",
     "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                      "contentUrl": null, "content": {<the card>}}]}

The Office 365 connector incoming webhooks (``*.webhook.office.com``) took the
same envelope, so one payload serves both. Microsoft retired those connectors
in May 2026. A URL from one is still posted to, and its answer is read the
way those webhooks answered (the body ``1`` for success, an error text in a
200 answer otherwise), so the Test button can say why it stopped working.

Every piece of text is a ``TextRun``, which Adaptive Cards render without
Markdown, so a release name cannot turn into a link or formatting. A webhook
card can only mention someone through an ``msteams`` mention entity, and none
is ever sent.
"""

from __future__ import annotations

import json
import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, reason, request, require, secure_endpoint

#: Hosts of the retired Office 365 connector webhooks.
LEGACY_HOSTS: tuple[str, ...] = ("webhook.office.com",)
#: Older connector URLs lived under /webhook on these hosts.
LEGACY_OUTLOOK: tuple[str, ...] = ("outlook.office.com", "outlook.office365.com")
#: Power Automate's former trigger host. Its URLs stopped working on
#: 30 November 2025; workflows show a replacement URL on the new host.
OLD_FLOW_HOST = "logic.azure.com"

#: Teams refuses a webhook message over 28 KB. The card is trimmed to stay
#: under this many bytes of JSON.
MAX_BYTES = 27_000

CARD_SCHEMA = "https://adaptivecards.io/schemas/adaptive-card.json"
CARD_TYPE = "application/vnd.microsoft.card.adaptive"

#: Title colour per event, from Adaptive Cards' named colours.
COLOURS = {"import": "good", "upgrade": "good", "failure": "attention",
           "bad-dump": "warning", "update": "accent"}


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _link(url: str) -> str:
    """The message's ROMarr link, only when it is an http(s) address."""
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def _host_is(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def _legacy(url: str) -> bool:
    """Whether `url` is an Office 365 connector webhook rather than a workflow."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if any(_host_is(host, suffix) for suffix in LEGACY_HOSTS):
        return True
    return host in LEGACY_OUTLOOK and parts.path.lower().startswith("/webhook")


def _line(text: str, **style) -> dict:
    """One line of literal text: a RichTextBlock holding one TextRun."""
    return {"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": text, **style}]}


def card(message) -> dict:
    """The Adaptive Card message envelope Teams posts for `message`."""
    head = {"weight": "bolder", "size": "medium"}
    if message.event in COLOURS:
        head["color"] = COLOURS[message.event]
    body = [_line(_clip(message.title, 300) or "ROMarr", **head)]
    body.extend(_line(_clip(text, 1000)) for text in str(message.body or "").splitlines()
                if text.strip())
    body.extend({**_line("• " + _clip(text, 500), isSubtle=True), "spacing": "none"}
                for text in message.reasons if str(text).strip())
    content = {"$schema": CARD_SCHEMA, "type": "AdaptiveCard", "version": "1.2",
               "body": body, "msteams": {"width": "Full"}}
    link = _link(message.url)
    if link:
        content["actions"] = [{"type": "Action.OpenUrl", "title": "Open in ROMarr", "url": link}]
    envelope = {"type": "message",
                "attachments": [{"contentType": CARD_TYPE, "contentUrl": None,
                                 "content": content}]}
    # Over the size limit: drop lines from the end (reasons first), keeping
    # the title, and say that there was more.
    trimmed = False
    while len(json.dumps(envelope).encode()) > MAX_BYTES and len(body) > 1:
        body.pop()
        trimmed = True
    if trimmed:
        body.append(_line("… more in ROMarr", isSubtle=True))
    return envelope


def _hint(url: str, legacy: bool, status: int) -> str:
    """What to do about a failed post, from the kind of URL it went to."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if legacy:
        return ("; this is an Office 365 connector webhook, which Microsoft retired "
                "in May 2026: make a Workflows webhook instead")
    if _host_is(host, OLD_FLOW_HOST):
        return ("; Power Automate stopped taking logic.azure.com trigger URLs on "
                "30 November 2025: copy the workflow's new URL")
    if status in (401, 403):
        return "; set the workflow trigger's 'Who can trigger the flow' to Anyone"
    return ""


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Microsoft Teams needs the webhook URL from its Workflows app")
    try:
        url = base_url(cfg)
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return fail("enter a valid Teams webhook URL")
    if not secure_endpoint(parts) or parts.fragment:
        return fail("use an HTTPS Teams webhook URL or a numeric loopback address")
    legacy = _legacy(url)
    delivered, status, answer = request("POST", url, payload=card(message), follow_redirects=False,
                                        include_error_detail=False)
    if not delivered:
        return fail(reason() + _hint(url, legacy, status), status)
    if legacy and str(answer if answer is not None else "").strip() != "1":
        # Connector webhooks answered 200 with an error text, throttling included.
        text = " ".join(str(answer or "").split())[:200] or "an empty answer"
        return fail(f"Teams did not post the card: {text}" + _hint(url, legacy, status), status)
    return ok()


CONNECTORS = (
    Connector(
        type="msteams", label="Microsoft Teams", category="chat",
        summary="Posts grabs, imports and failures into a Teams channel as a card, "
                "through a Workflows webhook.",
        help="The webhook URL from the Teams Workflows app.",
        fields=("url",),
        required=("url",),
        field_labels={"url": "Workflows Webhook URL"},
        field_help={
            "url": "In Teams, open the channel's ••• menu > Workflows and pick "
                   "'Send webhook alerts to a channel' (older Teams: 'Post to a channel "
                   "when a webhook request is received'). Save it, then copy the "
                   "webhook link it shows. The workflow's 'Who can trigger the flow' "
                   "must be Anyone.",
        },
        send=send,
        upstream_url="https://learn.microsoft.com/en-us/connectors/teams/#microsoft-teams-webhook",
        credit="Microsoft Teams and Power Automate are Microsoft products.",
    ),
)
