"""Telling somebody what happened.

Radarr has twenty-four notification providers and gamarr has two. The number
is not the interesting part -- almost every one of them is an HTTP POST with a
differently-shaped body, which is why this is a driver table over one sender
rather than twenty-four clients, the same way the indexer registry is a table
over two protocol clients.

**What is worth doing better is the message.** Every one of these tools sends
"Grabbed: Chrono Trigger (USA)". ROMarr's scorer already knows *why* it chose
that release and its importer knows whether the bytes verified against a DAT,
so the notification carries both:

    Grabbed Chrono Trigger (USA) [!] for Super Nintendo
    +50 verified good dump [!], +40 region usa, +40 30 seeders
    from RetroWithin

An operator reading that can tell a good pick from a lucky one without
opening the UI, which is the entire reason to send a message at all.

Nothing here retries. A notification that failed is logged and dropped: it is
not worth holding up an import, and a queue of stale "grabbed" messages
arriving an hour late is worse than none.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import uuid
import urllib.error
import urllib.parse
import threading
import urllib.request
from collections import Counter
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

#: Events worth telling somebody about.
ON_GRAB = "grab"
ON_IMPORT = "import"
ON_FAILURE = "failure"
ON_UPGRADE = "upgrade"
ON_BAD_DUMP = "bad-dump"
ON_UPDATE = "update"

EVENTS = (ON_GRAB, ON_IMPORT, ON_UPGRADE, ON_FAILURE, ON_BAD_DUMP, ON_UPDATE)

TIMEOUT = 15

#: Why the most recent delivery on this thread failed, for the Test button.
#: The providers return a bare bool; the reason is the part a person needs.
_last = threading.local()


@dataclass
class Message:
    """One thing that happened, in a shape every provider can render."""

    event: str
    title: str
    body: str = ""
    #: The scorer's reasons, when there are any. This is the part other tools
    #: do not have and cannot add: it comes from `Judgement.why()`.
    reasons: tuple[str, ...] = ()
    url: str = ""
    #: The ROMarr page this is about, as a path such as "/#queue". The
    #: Notifier turns it into `url` when the install knows its public address.
    path: str = ""
    #: Structured context for generic webhook integrations.
    platform: str = ""
    external_request_id: str = ""
    assets: tuple[str, ...] = ()

    def text(self) -> str:
        lines = [self.title]
        if self.body:
            lines.append(self.body)
        lines.extend(self.reasons)
        if self.url:
            lines.append(self.url)
        return "\n".join(lines)


def _post(url: str, *, data: bytes | None = None, headers: dict | None = None,
          method: str = "POST") -> bool:
    _last.reason = ""
    _last.status = 0
    try:
        request = urllib.request.Request(url, data=data, method=method)
    except ValueError as exc:
        _last.reason = f"not a usable URL ({exc})"
        log.warning("notification not sent: %s", _last.reason)
        return False
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            _last.status = response.status
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        _last.status = exc.code
        detail = ""
        try:
            text = exc.read(4096).decode("utf-8", "replace")
            try:
                payload = json.loads(text)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and isinstance(payload.get("message"), str):
                text = payload["message"] or text
            text = " ".join(text.split())[:240]
            if text:
                detail = " — " + text
        except (OSError, ValueError, UnicodeError):
            pass
        _last.reason = f"the endpoint answered HTTP {exc.code}{detail}"
        log.warning("notification to %s rejected: HTTP %s",
                    _safe(url), exc.code)
    except Exception as exc:                    # a down endpoint is routine
        _last.reason = f"could not reach the endpoint ({exc.__class__.__name__})"
        log.warning("notification to %s failed: %s", _safe(url), exc)
    return False


def _safe(url: str) -> str:
    """A URL fit for a log. Discord and Slack webhook paths ARE the credential."""
    parts = urllib.parse.urlsplit(str(url or ""))
    return f"{parts.scheme}://{parts.netloc}/…" if parts.netloc else "the endpoint"


def _json_post(url: str, payload: dict, headers: dict | None = None) -> bool:
    return _post(url, data=json.dumps(payload).encode(),
                 headers={"Content-Type": "application/json",
                          "User-Agent": "ROMarr (+https://github.com/BlizzHacker/romarr)",
                          **(headers or {})})


# --- providers -------------------------------------------------------------
#
# Each takes (config, message) and returns whether it was delivered.

def _discord(cfg: dict, message: Message) -> bool:
    payload = {"content": message.text()[:1900],
               "allowed_mentions": {"parse": []}}
    if cfg.get("username"):
        payload["username"] = cfg["username"]
    parts = urllib.parse.urlsplit(str(cfg.get("url", "")))
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(key == "wait" for key, _ in query):
        query.append(("wait", "true"))
    url = urllib.parse.urlunsplit(parts._replace(
        query=urllib.parse.urlencode(query)))
    return _json_post(url, payload)


def _slack(cfg: dict, message: Message) -> bool:
    return _json_post(cfg.get("url", ""), {"text": message.text()})


#: Seconds to wait before the second and third webhook attempts.
WEBHOOK_RETRY_DELAYS = (2, 10)
#: Answers worth trying again: the receiver was busy or briefly down. Any
#: other 4xx is the receiver saying no, and asking again will not change it.
_RETRY_STATUSES = frozenset({408, 429})


def _retriable(status: int) -> bool:
    return status == 0 or status in _RETRY_STATUSES or status >= 500


def sign_webhook(secret: str, timestamp: int, body: bytes) -> str:
    """`sha256=<hex>` over "<timestamp>.<raw body>", keyed by the secret.

    The timestamp is inside the signature so a receiver can refuse a replayed
    delivery; the body is signed exactly as sent, so a receiver must verify
    the raw bytes before parsing them.
    """
    digest = hmac.new(str(secret).encode(), f"{timestamp}.".encode() + body,
                      hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _later(delay: float, call) -> None:
    """Run `call` after `delay` seconds without holding up the caller.

    Notifications are sent from the grab and import paths; a receiver that is
    down must not stall an import for twelve seconds of retries.
    """
    timer = threading.Timer(delay, call)
    timer.daemon = True
    timer.start()


def _webhook(cfg: dict, message: Message) -> bool:
    """A generic webhook gets the structured event, not a rendered string.

    Anything consuming this is a program, and handing it prose to parse back
    into fields is the thing that makes generic webhooks useless.

    With a `secret` the delivery is signed (behaviour learned from Questarr,
    GPL-3.0; nothing copied): `X-ROMarr-Signature` is an HMAC-SHA256 of
    "<X-ROMarr-Timestamp>.<body>". `X-ROMarr-Delivery` stays the same on
    every attempt, so a receiver can drop a retry it already handled. A
    network error, 408, 429 or 5xx is retried twice in the background.
    """
    delivery = uuid.uuid4().hex
    created = int(time.time())
    payload = {
        "id": delivery, "createdAt": created,
        "event": message.event, "title": message.title,
        "body": message.body, "reasons": list(message.reasons),
        "url": message.url,
        "platform": message.platform,
        "external_request_id": message.external_request_id,
        "assets": list(message.assets),
    }
    body = json.dumps(payload).encode()
    url = cfg.get("url", "")
    secret = str(cfg.get("secret") or "")

    def attempt() -> bool:
        headers = {"Content-Type": "application/json",
                   "User-Agent": "ROMarr (+https://github.com/BlizzHacker/romarr)",
                   "X-ROMarr-Event": message.event,
                   "X-ROMarr-Delivery": delivery}
        if secret:
            stamp = int(time.time())
            headers["X-ROMarr-Timestamp"] = str(stamp)
            headers["X-ROMarr-Signature"] = sign_webhook(secret, stamp, body)
        return _post(url, data=body, headers=headers)

    def retry(remaining: tuple) -> None:
        if attempt() or not remaining or not _retriable(getattr(_last, "status", 0)):
            return
        _later(remaining[0], lambda: retry(remaining[1:]))

    if attempt():
        return True
    if _retriable(getattr(_last, "status", 0)) and WEBHOOK_RETRY_DELAYS:
        _later(WEBHOOK_RETRY_DELAYS[0], lambda: retry(WEBHOOK_RETRY_DELAYS[1:]))
    return False


def _ntfy(cfg: dict, message: Message) -> bool:
    headers = {"Title": message.title, "Content-Type": "text/plain"}
    if cfg.get("token"):
        headers["Authorization"] = f"Bearer {cfg['token']}"
    if cfg.get("priority"):
        headers["Priority"] = str(cfg["priority"])
    if message.url:
        headers["Click"] = message.url
    body = "\n".join([message.body, *message.reasons]).strip() or message.title
    return _post(cfg.get("url", ""), data=body.encode(),
                 headers={"User-Agent": "ROMarr (+https://github.com/BlizzHacker/romarr)",
                          **headers})


def _gotify(cfg: dict, message: Message) -> bool:
    base = str(cfg.get("url", "")).rstrip("/")
    token = urllib.parse.quote(str(cfg.get("token", "")))
    return _json_post(f"{base}/message?token={token}",
                      {"title": message.title,
                       "message": "\n".join([message.body, *message.reasons]).strip(),
                       "priority": int(cfg.get("priority") or 5)})


def _telegram(cfg: dict, message: Message) -> bool:
    token = str(cfg.get("token", ""))
    return _json_post(f"https://api.telegram.org/bot{token}/sendMessage",
                      {"chat_id": cfg.get("chat_id", ""),
                       "text": message.text(),
                       "disable_web_page_preview": True})


def _pushover(cfg: dict, message: Message) -> bool:
    data = urllib.parse.urlencode({
        "token": cfg.get("token", ""), "user": cfg.get("user", ""),
        "title": message.title,
        "message": "\n".join([message.body, *message.reasons]).strip(),
    }).encode()
    return _post("https://api.pushover.net/1/messages.json", data=data,
                 headers={"Content-Type": "application/x-www-form-urlencoded"})


def _apprise(cfg: dict, message: Message) -> bool:
    """An Apprise API server, which is itself a fan-out to a hundred more.

    Worth carrying because it makes "every provider Radarr has" a
    configuration question rather than a code question.
    """
    base = str(cfg.get("url", "")).rstrip("/")
    payload = {"body": "\n".join([message.body, *message.reasons]).strip()
                       or message.title,
               "title": message.title, "type": "info"}
    if cfg.get("urls"):
        payload["urls"] = cfg["urls"]
    return _json_post(f"{base}/notify", payload)


#: Notifiarr's generic integration. The API key is a path segment, so the
#: logged form of this URL (see `_safe`) drops the path.
NOTIFIARR_URL = "https://notifiarr.com/api/v1/notification/passthrough/"
#: Embed colours by event, as Notifiarr's six-digit HTML codes.
NOTIFIARR_COLOURS = {"grab": "3498DB", "import": "2ECC71", "upgrade": "9B59B6",
                     "failure": "E74C3C", "bad-dump": "E67E22", "update": "F1C40F"}


def _notifiarr(cfg: dict, message: Message) -> bool:
    """Notifiarr's Passthrough integration, which posts an embed to Discord.

    Notifiarr has no ROMarr integration of its own, so this uses the generic
    passthrough: the API key from its Passthrough integration page and the
    Discord channel id to post into, both required.
    """
    key = urllib.parse.quote(str(cfg.get("token") or "").strip(), safe="")
    channel = str(cfg.get("channel") or "").strip()
    if not key or not channel.isdigit():
        _last.reason = "Notifiarr needs its passthrough API key and a numeric Discord channel id"
        _last.status = 0
        return False
    fields = [{"title": "Platform", "text": message.platform, "inline": True}] if message.platform else []
    if message.reasons:
        fields.append({"title": "Why", "text": "\n".join(message.reasons)[:1000], "inline": False})
    if message.url:
        fields.append({"title": "Open", "text": message.url, "inline": False})
    payload = {
        "notification": {"update": False, "name": "ROMarr", "event": ""},
        "discord": {
            "color": NOTIFIARR_COLOURS.get(message.event, "95A5A6"),
            "text": {"title": message.title[:250], "description": message.body[:2000],
                     "fields": fields[:25], "footer": "ROMarr"},
            "ids": {"channel": int(channel)},
        },
    }
    return _json_post(NOTIFIARR_URL + key, payload)


#: Hints for the fields that are not the main address. Without these the
#: editor repeated the provider's URL hint under every field, so Discord's
#: Username box said "A Discord channel webhook URL."
FIELD_LABELS = {"url": "URL", "chat_id": "Chat ID", "urls": "Apprise URLs",
                "secret": "Signing Secret", "channel": "Discord Channel ID"}

FIELD_HELP = {
    "username": "Optional. Overrides the webhook's display name.",
    "token": "The access token for this service.",
    "priority": "Optional message priority.",
    "chat_id": "The chat id to post into.",
    "user": "Your user key.",
    "urls": "Optional. Apprise URLs to notify, one per line or comma separated.",
    "channel": "The Discord channel id Notifiarr posts into (Developer Mode → Copy Channel ID).",
    "secret": "Optional, 16 characters or more. Signs every delivery with "
              "HMAC-SHA256 in the X-ROMarr-Signature header.",
}

NOTIFIERS: dict[str, dict] = {
    "discord": {"label": "Discord", "send": _discord,
                "fields": ("url", "username"),
                "help": "A Discord channel webhook URL."},
    "slack": {"label": "Slack", "send": _slack, "fields": ("url",),
              "help": "A Slack incoming-webhook URL."},
    "webhook": {"label": "Webhook", "send": _webhook, "fields": ("url", "secret"),
                "help": "Receives the structured event as JSON."},
    "ntfy": {"label": "ntfy.sh", "send": _ntfy,
             "fields": ("url", "token", "priority"),
             "help": "The full topic URL, e.g. https://ntfy.sh/my-topic."},
    "gotify": {"label": "Gotify", "send": _gotify,
               "fields": ("url", "token", "priority"),
               "help": "Server URL plus an application token."},
    "telegram": {"label": "Telegram", "send": _telegram,
                 "fields": ("token", "chat_id"),
                 "help": "A bot token and the chat id to post into."},
    "pushover": {"label": "Pushover", "send": _pushover,
                 "fields": ("token", "user"),
                 "help": "Application token and user key."},
    "apprise": {"label": "Apprise", "send": _apprise,
                "fields": ("url", "urls"),
                "help": "An Apprise API server, which fans out to a hundred "
                        "more services."},
    "notifiarr": {"label": "Notifiarr", "send": _notifiarr,
                  "fields": ("token", "channel"),
                  "help": "The API key from Notifiarr's Passthrough integration "
                          "and the Discord channel to post into."},
}


def extra_types() -> dict[str, dict]:
    """Connection types added by built-in connector plugins (``connectors``).

    Imported on first use rather than at the top: the connectors import this
    module for :class:`Message` and the HTTP plumbing.
    """
    from . import connectors
    return connectors.SPECS


def spec_for(kind) -> dict | None:
    """The provider spec for a connection type, core or add-on, or None."""
    name = str(kind or "").lower()
    return NOTIFIERS.get(name) or extra_types().get(name)


def all_types() -> dict[str, dict]:
    """Every connection type: the core providers first, then the add-ons."""
    return {**NOTIFIERS, **{k: v for k, v in extra_types().items() if k not in NOTIFIERS}}


@dataclass
class Notifier:
    """Every configured connection, fanned out to."""

    connections: list[dict] = field(default_factory=list)
    #: This install's public address, e.g. https://romarr.example.com. When
    #: set, a message about a page links to it.
    base_url: str = ""
    custom_script: object = None
    #: ``plugin_enabled(slug) -> bool``. A connection whose type comes from a
    #: built-in plugin is skipped while that plugin is off. None skips nothing.
    plugin_enabled: object = None

    def link(self, message: Message) -> Message:
        """The message with `url` filled from its page, when that is possible."""
        base = str(self.base_url or "").strip().rstrip("/")
        if message.url or not message.path or not base.startswith(("http://", "https://")):
            return message
        return Message(**{**message.__dict__, "url": base + message.path})

    def send(self, message: Message, *, include_custom_script: bool = True) -> list[dict]:
        """Deliver to every connection subscribed to this event.

        Never raises. One provider being down must not fail an import that
        already succeeded -- the delivery is a courtesy, the import is the
        work.
        """
        message = self.link(message)
        out = []
        if include_custom_script and self.custom_script is not None:
            from .custom_script import LABEL
            outcome = self.custom_script.submit(message.event, message.platform)
            if outcome is not None:
                ok, detail = outcome
                out.append({"name": LABEL, "ok": ok, "detail": detail, "queued": ok})
        for cfg in self.connections:
            if not cfg.get("enable", True):
                continue
            if not self.wants(cfg, message.event):
                continue
            spec = spec_for(cfg.get("type"))
            if spec is None:
                log.warning("unknown notification type %r", cfg.get("type"))
                continue
            plugin = spec.get("plugin")
            if plugin and callable(self.plugin_enabled) and not self.plugin_enabled(plugin):
                log.info("connection %r skipped: plugin %s is off", cfg.get("name"), plugin)
                continue
            try:
                ok = bool(spec["send"](cfg, message))
            except Exception as exc:
                log.warning("notification %r raised: %s", cfg.get("name"), exc)
                ok = False
            out.append({"name": cfg.get("name") or spec["label"], "ok": ok})
        return out

    @staticmethod
    def wants(cfg: dict, event: str) -> bool:
        """Whether this connection subscribes to this event.

        A connection with no `events` key gets everything. That is the useful
        default -- somebody who just pasted a Discord webhook wants to be told
        things -- and an empty list means exactly what it says: nothing.
        """
        events = cfg.get("events")
        if events is None:
            return True
        return event in events


def grabbed(title: str, platform: str, indexer: str, reasons, *,
            external_request_id: str = "", assets: tuple[str, ...] | list[str] = ()) -> Message:
    """The message other tools cannot send.

    Radarr tells you it grabbed something. This tells you what it weighed,
    which is the difference between trusting the automation and checking it.
    """
    return Message(
        event=ON_GRAB,
        title=f"Grabbed {title}",
        body=f"{platform} — from {indexer}" if platform else f"from {indexer}",
        reasons=tuple(reasons or ()),
        path="/#queue",
        platform=str(platform or ""),
        external_request_id=str(external_request_id or ""),
        assets=tuple(str(a) for a in (assets or ())),
    )


def imported(title: str, platform: str, verification, *,
             external_request_id: str = "", assets: tuple[str, ...] | list[str] = ()) -> Message:
    status = getattr(verification, "status", "") or ""
    detail = getattr(verification, "detail", "") or ""
    game = getattr(verification, "game", "") or ""
    if status == "verified":
        note = f"verified against DAT as {game}" if game else "verified"
        event = ON_IMPORT
    elif status == "bad-dump":
        note = f"BAD DUMP — {detail}"
        event = ON_BAD_DUMP
    else:
        note = "not in any loaded DAT"
        event = ON_IMPORT
    return Message(event=event, title=f"Imported {title}",
                   body=f"{platform} — {note}" if platform else note,
                   path="/#history",
                   platform=str(platform or ""),
                   external_request_id=str(external_request_id or ""),
                   assets=tuple(str(a) for a in (assets or ())))


def failed(title: str, reason: str, *, platform: str = "",
           external_request_id: str = "", assets: tuple[str, ...] | list[str] = ()) -> Message:
    return Message(event=ON_FAILURE, title=f"Failed {title}", body=reason,
                   path="/#history",
                   platform=str(platform or ""),
                   external_request_id=str(external_request_id or ""),
                   assets=tuple(str(a) for a in (assets or ())))


def import_digest(messages: list[Message]) -> Message:
    """Summarize repeated events from one completed-download sweep."""
    if len(messages) == 1:
        return messages[0]
    event = messages[0].event
    label = "Import failures" if event == ON_FAILURE else "Bad dumps"
    titles = ", ".join(dict.fromkeys(msg.title.removeprefix("Failed ").removeprefix("Imported ")
                                     for msg in messages))[:230]
    reasons = Counter(msg.body for msg in messages if msg.body)
    body = "\n".join(f"{count} × {reason[:130]}" for reason, count in reasons.most_common(4))
    if len(reasons) > 4:
        body += f"\n{len(reasons) - 4} other reasons. See History."
    return Message(event=event, title=f"{len(messages)} {label.lower()} in one scan",
                   body=f"{titles}\n{body}".strip(), path="/#history")


def update_available(current: str, latest: str, url: str = "") -> Message:
    """A newer ROMarr exists. Telling somebody is the entire feature: nothing
    is downloaded or applied, because an *arr that updates itself is an *arr
    that restarts mid-import."""
    return Message(
        event=ON_UPDATE,
        title=f"ROMarr {latest} is available",
        body=f"This install is running {current}.",
        url=url,
    )


def send_test(cfg: dict) -> tuple[bool, str]:
    """Send one test message through ONE connection and say what happened.

    Used by the editor's Test button, which tests the form on screen -- saved
    or not. Returns (delivered, message).
    """
    spec = spec_for(cfg.get("type"))
    if spec is None:
        return False, "unknown connection type"
    if spec.get("required"):
        for name in spec["required"]:
            if not str(cfg.get(name) or "").strip():
                label = spec.get("field_labels", {}).get(name) or FIELD_LABELS.get(
                    name, name.replace("_", " ").title())
                return False, f"Enter the {label} first."
    else:
        needs = [f for f in spec["fields"] if f in ("url", "token")]
        missing = [f for f in needs if not str(cfg.get(f) or "").strip()]
        if missing and "url" in spec["fields"] and "url" in missing:
            return False, "Enter the URL first."
    if callable(spec.get("test")):
        _last.reason = ""
        try:
            delivered, detail = spec["test"](cfg)
        except Exception as exc:
            return False, f"failed: {exc.__class__.__name__}"
        return bool(delivered), str(detail or ("Connected" if delivered else "Not connected"))
    message = Message("grab", "ROMarr test notification",
                      body="If you can read this, the connection works.",
                      reasons=("+50 this is a test",))
    _last.reason = ""
    try:
        ok = bool(spec["send"](cfg, message))
    except Exception as exc:
        return False, f"failed: {exc.__class__.__name__}"
    if ok:
        return True, "Delivered"
    return False, "Not delivered: " + (getattr(_last, "reason", "") or "unknown error")
