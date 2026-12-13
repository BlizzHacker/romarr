"""Shared plumbing for connector modules.

Everything a connector needs to talk HTTP, report why a delivery failed to
the editor's Test button, and render a :class:`notify.Message` for a service.
The standard library only, so connectors load on every platform ROMarr runs
on, the Android app included.
"""

from __future__ import annotations

import html
import ipaddress
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from .. import notify
from ..notify import Message

log = logging.getLogger(__name__)

USER_AGENT = "ROMarr (+https://github.com/BlizzHacker/romarr)"


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Keep a delivery with credentials on the configured origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_no_redirect = urllib.request.build_opener(_RefuseRedirect()).open

#: Events that change what is in the library. Media servers and anything that
#: rescans acts on these only; a grab or a failure has nothing new to scan.
SCAN_EVENTS = (notify.ON_IMPORT, notify.ON_UPGRADE)

#: Every event, for connectors that forward all of them.
ALL_EVENTS = notify.EVENTS


def fail(reason: str, status: int = 0) -> bool:
    """Record why a delivery failed, for the Test button, and return False."""
    notify._last.reason = reason
    notify._last.status = status
    log.warning("connection not delivered: %s", reason)
    return False


def ok() -> bool:
    """Record a clean delivery and return True."""
    notify._last.reason = ""
    notify._last.status = 0
    return True


def value(cfg: dict, name: str, default: str = "") -> str:
    """A configured field as a stripped string."""
    raw = cfg.get(name)
    return default if raw is None else str(raw).strip()


def base_url(cfg: dict, name: str = "url") -> str:
    """The configured server address without a trailing slash, or ''.

    Only http and https are accepted: urllib would also open ``file://`` and
    ``ftp://``, and a connection is never meant to read a local file.
    """
    url = value(cfg, name).rstrip("/")
    if not url:
        return ""
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    return url if scheme in ("http", "https") and "://" in url else ""


def secure_endpoint(parts: urllib.parse.SplitResult) -> bool:
    """Allow credentials over verified HTTPS or on a numeric loopback address."""
    try:
        host = parts.hostname
        if not host or parts.username is not None or parts.port == 0:
            return False
        if parts.scheme == "https":
            return True
        return parts.scheme == "http" and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require(cfg: dict, *names: str) -> str:
    """The first missing field among `names`, or '' when all are set."""
    for name in names:
        if not value(cfg, name):
            return name
    return ""


def quote(text: str) -> str:
    """One URL path segment."""
    return urllib.parse.quote(str(text), safe="")


def request(method: str, url: str, *, payload=None, form: dict | None = None,
            data: bytes | None = None, headers: dict | None = None,
            timeout: float | None = None, follow_redirects: bool = True,
            include_error_detail: bool = True) -> tuple[bool, int, object]:
    """Make one HTTP request and say how it went.

    Returns ``(ok, status, body)``: ``ok`` is a 2xx answer, ``body`` the
    parsed JSON when the answer is JSON and the decoded text otherwise. On
    failure the reason is recorded for the Test button, as ``notify._post``
    does, and the URL is logged without its path (webhook paths are secrets).
    """
    scheme = urllib.parse.urlsplit(str(url or "")).scheme.lower()
    if scheme not in ("http", "https"):
        return fail("enter an http:// or https:// address"), 0, None
    all_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode()
        all_headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        all_headers["Content-Type"] = "application/x-www-form-urlencoded"
    all_headers.update(headers or {})
    try:
        req = urllib.request.Request(url, data=data, method=method)
    except ValueError as exc:
        return fail(f"not a usable URL ({exc})"), 0, None
    for name, val in all_headers.items():
        req.add_header(name, val)
    try:
        open_url = urllib.request.urlopen if follow_redirects else _no_redirect
        with open_url(req, timeout=timeout or notify.TIMEOUT) as resp:
            raw = resp.read(1 << 20)
            status = resp.status
            body = _decode(raw, resp.headers.get("Content-Type", ""))
            if 200 <= status < 300:
                ok()
                return True, status, body
            return fail(f"the server answered HTTP {status}", status), status, body
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            text = (exc.read(4096) if include_error_detail else b"").decode("utf-8", "replace")
            parsed = _decode(text.encode(), exc.headers.get("Content-Type", "") if exc.headers else "")
            if isinstance(parsed, dict):
                for key in ("message", "error", "detail", "errmsg", "msg"):
                    if isinstance(parsed.get(key), str) and parsed[key]:
                        text = parsed[key]
                        break
            text = " ".join(str(text).split())[:240]
            detail = f" — {text}" if text else ""
        except (OSError, ValueError, UnicodeError):
            pass
        log.warning("connection to %s rejected: HTTP %s", notify._safe(url), exc.code)
        return fail(f"the server answered HTTP {exc.code}{detail}", exc.code), exc.code, None
    except Exception as exc:              # a server that is down is routine
        log.warning("connection to %s failed (%s)", notify._safe(url), type(exc).__name__)
        return fail(f"could not reach the server ({exc.__class__.__name__})"), 0, None


def _decode(raw: bytes, content_type: str):
    text = raw.decode("utf-8", "replace")
    if "json" in content_type.lower() or text[:1] in ("{", "["):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def post_json(url: str, payload, headers: dict | None = None) -> bool:
    """POST JSON and return whether the server took it."""
    return request("POST", url, payload=payload, headers=headers)[0]


def post_form(url: str, form: dict, headers: dict | None = None) -> bool:
    """POST a form and return whether the server took it."""
    return request("POST", url, form=form, headers=headers)[0]


# --- rendering ---------------------------------------------------------------

def lines(message: Message) -> list[str]:
    """The body, the scorer's reasons and nothing else, as lines."""
    return [part for part in (message.body, *message.reasons) if part]


def plain(message: Message) -> str:
    """Title, body, reasons and link as plain text (``Message.text``)."""
    return message.text()


def markdown(message: Message) -> str:
    """The message as Markdown: bold title, body, reasons as a list, link."""
    out = [f"**{message.title}**"]
    if message.body:
        out.append(message.body)
    out.extend(f"- {reason}" for reason in message.reasons)
    if message.url:
        out.append(f"[Open in ROMarr]({message.url})")
    return "\n".join(out)


def html_text(message: Message) -> str:
    """The message as a small HTML fragment, every value escaped."""
    out = [f"<b>{html.escape(message.title)}</b>"]
    if message.body:
        out.append(html.escape(message.body).replace("\n", "<br>"))
    if message.reasons:
        out.append("<ul>" + "".join(f"<li>{html.escape(r)}</li>" for r in message.reasons)
                   + "</ul>")
    if message.url:
        out.append(f'<a href="{html.escape(message.url, quote=True)}">Open in ROMarr</a>')
    return "<br>".join(out)


def as_dict(message: Message) -> dict:
    """The structured event, as the generic webhook sends it."""
    return {"event": message.event, "title": message.title, "body": message.body,
            "reasons": list(message.reasons), "url": message.url,
            "platform": message.platform,
            "external_request_id": message.external_request_id,
            "assets": list(message.assets)}


def wants_scan(message: Message) -> bool:
    """Whether this event changed the library, so a rescan is worth doing."""
    return message.event in SCAN_EVENTS


def reason() -> str:
    """Why the most recent delivery on this thread failed."""
    return getattr(notify._last, "reason", "") or "unknown error"


def test_message() -> Message:
    """The message the Test button sends."""
    return Message(notify.ON_GRAB, "ROMarr test notification",
                   body="If you can read this, the connection works.",
                   reasons=("+50 this is a test",))


def deliver_test(send, cfg: dict, done: str = "Delivered") -> tuple[bool, str]:
    """Send the test message through `send` and word the outcome."""
    if send(cfg, test_message()):
        return True, done
    return False, "Not delivered: " + reason()
