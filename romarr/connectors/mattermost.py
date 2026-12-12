"""Mattermost: post each event into a channel through an incoming webhook.

An incoming webhook (``https://your-server/hooks/<key>``) takes a JSON post
with Markdown ``text`` and, optionally, a ``channel`` to post into instead of
its own, a ``username`` and an ``icon_url``. Those last two only take effect
when the System Console allows integrations to override them.

Mattermost turns ``@channel``, ``@here``, ``@all`` and ``@username`` in a
webhook's text into notifications, and translates Slack-style ``<!channel>``
too. ROMarr's text gets an invisible zero-width space after every ``@`` and
``<``, and between ``]`` and ``(``, so a release name can neither ping a
channel nor become a disguised link.
"""

from __future__ import annotations

import urllib.parse

from . import Connector
from ._base import base_url, fail, request, require, value

#: Mattermost splits a longer post into several; stay inside one.
MAX_CHARS = 16_383

_ZWSP = "\u200b"


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _defuse(text: str) -> str:
    """Text that cannot mention anyone or turn into a link."""
    return (str(text or "").replace("@", "@" + _ZWSP).replace("<", "<" + _ZWSP)
            .replace("](", "]" + _ZWSP + "("))


def _link(url: str) -> str:
    url = str(url or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    # Brackets, spaces and quotes would end a Markdown link target early.
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def render(message) -> str:
    """Bold title, body, reasons as a list and a link, in Markdown."""
    lines = [f"**{_defuse(_clip(message.title, 500))}**"]
    lines.extend(_defuse(text) for text in str(message.body or "").splitlines() if text.strip())
    lines.extend("- " + _defuse(text) for text in message.reasons if str(text).strip())
    link = _link(message.url)
    tail = f"\n[Open in ROMarr]({link})" if link else ""
    return _clip("\n".join(lines), MAX_CHARS - len(tail)) + tail


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Mattermost needs the incoming webhook URL")
    url = base_url(cfg)
    if not url:
        return fail("enter the Mattermost webhook URL as an http:// or https:// address")
    if "/hooks/" not in urllib.parse.urlsplit(url).path:
        return fail("that is not an incoming webhook URL; it looks like "
                    "https://your-server/hooks/<key> (Integrations > Incoming Webhooks)")
    payload = {"text": render(message)}
    channel = value(cfg, "channel").lstrip("#")
    if channel:
        payload["channel"] = channel
    username = value(cfg, "username")
    if username:
        payload["username"] = username
    if value(cfg, "icon_url"):
        icon = base_url(cfg, "icon_url")
        if not icon:
            return fail("the icon URL must be an http:// or https:// address")
        payload["icon_url"] = icon
    return request("POST", url, payload=payload)[0]


CONNECTORS = (
    Connector(
        type="mattermost", label="Mattermost", category="chat",
        summary="Posts grabs, imports and failures into a Mattermost channel through "
                "an incoming webhook.",
        help="The incoming webhook URL, e.g. https://chat.example.com/hooks/abc123.",
        fields=("url", "channel", "username", "icon_url"),
        required=("url",),
        field_labels={"url": "Webhook URL", "channel": "Channel",
                      "username": "Username", "icon_url": "Icon URL"},
        field_help={
            "url": "In Mattermost open Product menu > Integrations > Incoming Webhooks "
                   "> Add Incoming Webhook, pick the channel, save, and copy the URL. "
                   "If Integrations is missing, a System Admin can enable incoming "
                   "webhooks in System Console > Integrations > Integration Management.",
            "channel": "Optional. Post into this channel instead of the webhook's own: "
                       "its name from the channel URL (town-square, not Town Square), "
                       "or @username for a direct message. Leave it empty if the "
                       "webhook is locked to its channel.",
            "username": "Optional. The name posts appear under. Works only when the "
                        "System Console allows integrations to override usernames.",
            "icon_url": "Optional. An http(s) link to a picture for the posts. Works "
                        "only when the System Console allows integrations to override "
                        "profile picture icons.",
        },
        send=send,
        upstream_url="https://developers.mattermost.com/integrate/webhooks/incoming/",
        credit="Mattermost is an open-source chat platform by Mattermost, Inc.",
    ),
)
