"""Email: send each event as a mail through any SMTP server.

Gmail, Outlook, Fastmail, a self-hosted Postfix or the relay on your router:
anything that speaks SMTP. Uses Python's own ``smtplib``, so it runs
everywhere ROMarr does. The mail is multipart: a plain-text part, and an
HTML part with every value escaped.

Security modes:

* ``starttls`` (the default, usually port 587) upgrades the connection to TLS
  before logging in, and stops if the server cannot;
* ``ssl`` (usually port 465) is TLS from the first byte;
* ``prefer_tls`` (usually port 25) upgrades when the relay offers STARTTLS,
  otherwise permits unauthenticated plaintext delivery with a warning;
* ``plain`` explicitly permits unencrypted delivery on a trusted network.
  Neither relay mode permits credentials; use required TLS for authentication.

Certificates are always checked. Line breaks in the subject, sender or
recipients are refused, so nothing can smuggle extra headers into the mail.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.policy import SMTP as SMTP_POLICY
from email.utils import formataddr, formatdate, getaddresses, make_msgid

from .. import notify
from . import Connector
from ._base import fail, html_text, ok, plain, require, value

log = logging.getLogger(__name__)

#: Security mode -> the port used when the server is given without one.
MODES = {"starttls": 587, "ssl": 465, "prefer_tls": 25, "plain": 25}

LABELS = {"server": "SMTP Server", "from": "From", "to": "To"}

#: A host name or IPv4 address, then an optional port.
_HOST = re.compile(r"^([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(?::(\d{1,5}))?$")
#: A bracketed IPv6 address, then an optional port.
_HOST6 = re.compile(r"^\[([0-9A-Fa-f:.]+)\](?::(\d{1,5}))?$")
_ADDRESS = re.compile(r"^[^@\s<>,;\"]+@[^@\s<>,;\"]+$")
#: Characters that would end a header line.
_BREAKS = ("\r", "\n", "\0")


def _host_port(text: str, default_port: int) -> tuple[str, int] | None:
    """``(host, port)`` from ``host``, ``host:port`` or ``[v6]:port``; else None."""
    found = _HOST6.match(text)
    if found:
        try:
            ipaddress.IPv6Address(found.group(1))
        except ValueError:
            return None
    else:
        found = _HOST.match(text)
        if not found:
            return None
    port = int(found.group(2)) if found.group(2) else default_port
    return (found.group(1), port) if 0 < port < 65536 else None


def _addresses(text: str) -> list[tuple[str, str]]:
    """``(name, address)`` pairs from a comma list; [] if any is not an address."""
    pairs = getaddresses([text])
    if not all(_ADDRESS.match(address) for _name, address in pairs):
        # Python's strict parser gives up on a stray comma or a semicolon;
        # take the entries one at a time instead.
        pairs = [pair for piece in re.split(r"[,;]", text) if piece.strip()
                 for pair in getaddresses([piece])]
    if not pairs or not all(_ADDRESS.match(address) for _name, address in pairs):
        return []
    return pairs


def _mail(sender: tuple[str, str], recipients: list[tuple[str, str]], message) -> EmailMessage:
    mail = EmailMessage(policy=SMTP_POLICY.clone(cte_type="7bit"))
    mail["Subject"] = message.title
    mail["From"] = formataddr(sender)
    mail["To"] = ", ".join(formataddr(pair) for pair in recipients)
    mail["Date"] = formatdate(localtime=True)
    mail["Message-ID"] = make_msgid("romarr", domain=sender[1].rpartition("@")[2])
    mail.set_content(plain(message))
    mail.add_alternative('<!DOCTYPE html><html><body style="font-family:sans-serif">'
                         + html_text(message) + "</body></html>", subtype="html")
    return mail


def _said(code, text) -> str:
    """An SMTP reply as ``535 5.7.8 Username and Password not accepted``."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return f"{code} {' '.join(str(text or '').split())[:200]}".strip()


def send(cfg: dict, message) -> bool:
    """Sends an email using the given configuration and message."""
    missing = require(cfg, "server", "from", "to")
    if missing:
        return fail(f"Email needs its {LABELS[missing]}")
    mode = value(cfg, "mode").lower() or "starttls"
    if mode not in MODES:
        return fail("the security mode must be starttls, ssl or plain (or prefer_tls for a relay)")
    target = _host_port(value(cfg, "server"), MODES[mode])
    if not target:
        return fail("enter the SMTP server as host:port, e.g. smtp.example.com:587, "
                    "with no smtp:// in front")
    for label, text in (("From address", value(cfg, "from")), ("To address", value(cfg, "to")),
                        ("subject", message.title)):
        if any(mark in text for mark in _BREAKS):
            return fail(f"the {label} contains a line break, which could add headers to "
                        "the mail; not sent")
    senders = _addresses(value(cfg, "from"))
    if len(senders) != 1:
        return fail("From must be one email address, e.g. ROMarr <romarr@example.com>")
    recipients = _addresses(value(cfg, "to"))
    if not recipients:
        return fail("To must be one or more email addresses separated by commas")
    user, password = value(cfg, "user"), str(cfg.get("password") or "")
    if mode == "prefer_tls" and (user or password):
        return fail("prefer_tls allows unencrypted delivery when TLS is unavailable; "
                    "use starttls or ssl when authentication is required")
    if mode == "plain" and (user or password):
        return fail("plain mode has no encryption, so ROMarr will not send a password "
                    "over it; use starttls or ssl, or clear the username and password "
                    "for a relay that needs no login")
    if password and not user:
        return fail("Email has a password but no username")
    try:
        mail = _mail(senders[0], recipients, message)
    except (ValueError, TypeError) as exc:
        return fail(f"the mail could not be built ({exc.__class__.__name__})")

    host, port = target
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    client = None
    step = "connect"
    try:
        if mode == "ssl":
            client = smtplib.SMTP_SSL(host, port, timeout=notify.TIMEOUT, context=context)
        else:
            client = smtplib.SMTP(host, port, timeout=notify.TIMEOUT)  # NOSONAR - STARTTLS upgraded below for starttls/prefer_tls
        client.ehlo()
        if mode == "starttls" or (mode == "prefer_tls" and client.has_extn("starttls")):
            step = "starttls"
            client.starttls(context=context)
            client.ehlo()
        elif mode in {"plain", "prefer_tls"}:
            log.warning("Email (SMTP): unencrypted relay delivery; message contents and "
                        "addresses are not confidential. Use starttls or ssl when available.")
        if user:
            step = "login"
            client.login(user, password)
        step = "send"
        client.send_message(mail, from_addr=senders[0][1],
                            to_addrs=[address for _name, address in recipients])
    except smtplib.SMTPAuthenticationError as exc:
        return fail("the mail server refused the username or password "
                    f"({_said(exc.smtp_code, exc.smtp_error)}); Gmail and Outlook need "
                    "an app password")
    except smtplib.SMTPNotSupportedError:
        if step == "starttls":
            return fail("the mail server does not offer STARTTLS on this port; use mode "
                        "ssl for port 465, or check the port")
        if step == "login":
            return fail("the mail server does not take a login on this connection; clear "
                        "the username and password, or use its submission port (587 or 465)")
        return fail("the mail server does not support what this mail needs (an address "
                    "with non-English letters?)")
    except smtplib.SMTPRecipientsRefused as exc:
        said = "; ".join(_said(code, text) for code, text in exc.recipients.values())
        return fail(f"the mail server refused the recipients ({said})")
    except smtplib.SMTPSenderRefused as exc:
        if exc.smtp_code == 530:
            return fail("the mail server wants a login "
                        f"({_said(exc.smtp_code, exc.smtp_error)}); fill in the username "
                        "and password")
        return fail(f"the mail server refused the From address "
                    f"({_said(exc.smtp_code, exc.smtp_error)})")
    except smtplib.SMTPResponseException as exc:
        return fail(f"the mail server answered {_said(exc.smtp_code, exc.smtp_error)}")
    except ssl.SSLCertVerificationError as exc:
        return fail(f"the mail server's certificate is not trusted ({exc.verify_message}); "
                    "use the host name the certificate was issued for")
    except ssl.SSLError as exc:
        return fail(f"TLS with the mail server failed ({exc.reason or exc.__class__.__name__}); "
                    "check that the port matches the mode (587 starttls, 465 ssl)")
    except smtplib.SMTPServerDisconnected:
        return fail("the mail server closed the connection; check the port and mode")
    except (smtplib.SMTPException, OSError) as exc:
        return fail(f"could not reach the mail server ({exc.__class__.__name__})")
    except Exception as exc:              # never let a mail problem escape
        log.warning("email not sent: %s", exc.__class__.__name__)
        return fail(f"the mail was not sent ({exc.__class__.__name__})")
    finally:
        if client is not None:
            try:
                if step == "starttls":
                    # A failed upgrade must not send more SMTP commands or retry in plaintext.
                    client.close()
                else:
                    client.quit()
            except Exception:
                client.close()
    return ok()


CONNECTORS = (
    Connector(
        type="email", label="Email (SMTP)", category="push",
        summary="Mails grabs, imports and failures to one or more addresses through any "
                "SMTP server: Gmail, Outlook, your own server or your router's relay.",
        help="The mail server as host:port, e.g. smtp.gmail.com:587.",
        fields=("server", "mode", "user", "password", "from", "to"),
        required=("server", "from", "to"),
        field_labels={"server": "SMTP Server", "mode": "Security", "user": "Username",
                      "password": "Password", "from": "From", "to": "To"},
        field_help={
            "server": "The mail server as host:port, e.g. smtp.gmail.com:587. Without a "
                      "port ROMarr uses 587 (starttls), 465 (ssl) or 25 (plain/prefer_tls). Your mail "
                      "provider lists it under SMTP or outgoing mail.",
            "mode": "starttls (default, port 587) or ssl (port 465) require encryption. "
                    "For a trusted relay without login, prefer_tls (port 25) upgrades when "
                    "offered; plain disables encryption. Without TLS, addresses and message "
                    "contents can be read on the network.",
            "user": "Optional. The login for the mail server, usually your full email "
                    "address. Empty sends without logging in.",
            "password": "The mail account's password. Gmail and Outlook need an app "
                        "password (Google Account > Security > App passwords) rather than "
                        "your normal one.",
            "from": "The sender, e.g. ROMarr <romarr@example.com>. Many servers only accept "
                    "the address you log in with.",
            "to": "Who gets the mail; several addresses separated by commas.",
        },
        send=send,
        upstream_url="https://www.rfc-editor.org/rfc/rfc5321",
        credit="SMTP is an Internet standard (RFC 5321); this connector uses Python's "
               "smtplib.",
    ),
)
