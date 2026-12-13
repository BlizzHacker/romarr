"""Rocket.Chat: post each event into a room through an incoming webhook.

An incoming webhook integration (``https://your-server/hooks/<id>/<token>``)
takes the body of Rocket.Chat's chat.postMessage call: ``text`` in Rocket.Chat
Markdown, and optionally ``alias`` (the name shown), ``avatar`` (a picture
URL) and ``channel``. A ``channel`` is honoured only when the integration has
"Allow to overwrite destination channel in the body parameters" switched on.

``@all``, ``@here`` and ``@username`` in the text notify people. ROMarr's text
gets an invisible zero-width space after every ``@`` and ``<``, and between
``]`` and ``(``, so a release name can neither ping a room nor become a
disguised link.
"""

from __future__ import annotations

import urllib.parse

from . import Connector
from ._base import base_url, fail, ok, request, require, value

#: Rocket.Chat's "Maximum Allowed Characters Per Message" setting also limits
#: webhook posts. ROMarr keeps the text under 5,000 characters, the setting's
#: usual value.
MAX_CHARS = 5_000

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
    return urllib.parse.quote(url, safe=":/?#[]@!$&*+,;=%~")


def render(message) -> str:
    """Bold title (one asterisk in Rocket.Chat), body, reasons and a link."""
    lines = [f"*{_defuse(_clip(message.title, 500))}*"]
    lines.extend(_defuse(text) for text in str(message.body or "").splitlines() if text.strip())
    lines.extend("- " + _defuse(text) for text in message.reasons if str(text).strip())
    link = _link(message.url)
    tail = f"\n[Open in ROMarr]({link})" if link else ""
    return _clip("\n".join(lines), MAX_CHARS - len(tail)) + tail


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("Rocket.Chat needs the incoming webhook URL")
    url = base_url(cfg)
    if not url:
        return fail("enter the Rocket.Chat webhook URL as an http:// or https:// address")
    if "/hooks/" not in urllib.parse.urlsplit(url).path:
        return fail("that is not an incoming webhook URL; it looks like "
                    "https://your-server/hooks/<id>/<token>")
    payload = {"text": render(message)}
    for name in ("channel", "alias"):
        if value(cfg, name):
            payload[name] = value(cfg, name)
    if value(cfg, "avatar"):
        avatar = base_url(cfg, "avatar")
        if not avatar:
            return fail("the avatar must be an http:// or https:// picture address")
        payload["avatar"] = avatar
    delivered, status, answer = request("POST", url, payload=payload)
    if not delivered:
        return False
    if isinstance(answer, dict) and answer.get("success") is False:
        detail = answer.get("error") or answer.get("message") or "no reason given"
        return fail(f"Rocket.Chat did not post the message: {detail}", status)
    return ok()


CONNECTORS = (
    Connector(
        type="rocketchat", label="Rocket.Chat", category="chat",
        summary="Posts grabs, imports and failures into a Rocket.Chat room through an "
                "incoming webhook.",
        help="The incoming webhook URL, e.g. https://chat.example.com/hooks/<id>/<token>.",
        fields=("url", "channel", "alias", "avatar"),
        required=("url",),
        field_labels={"url": "Webhook URL", "channel": "Channel", "alias": "Alias",
                      "avatar": "Avatar URL"},
        field_help={
            "url": "In Rocket.Chat open Manage > Workspace > Integrations (older "
                   "versions: Administration > Workspace > Integrations) > New > "
                   "Incoming, switch Enabled on, choose Post to Channel and Post as "
                   "(a bot user), save, then copy the Webhook URL under Instructions.",
            "channel": "Optional. Post somewhere else: #room or @username. Works only "
                       "when the integration's 'Allow to overwrite destination channel "
                       "in the body parameters' is on.",
            "alias": "Optional. The name shown on the messages instead of the bot's.",
            "avatar": "Optional. An http(s) link to a picture shown on the messages.",
        },
        send=send,
        upstream_url="https://docs.rocket.chat/docs/integrations",
        credit="Rocket.Chat is an open-source chat platform by Rocket.Chat Technologies Corp.",
    ),
)
