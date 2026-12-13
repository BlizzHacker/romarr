"""Syslog: send each event as an RFC 5424 message over UDP, TCP or TLS.

Every log collector and SIEM takes syslog: rsyslog, syslog-ng, Graylog,
Splunk, Wazuh, a NAS's log centre. ROMarr writes RFC 5424 itself rather than
using Python's ``syslog`` module, which exists only on POSIX systems and only
talks to the local daemon; this sends straight to the collector from any
platform ROMarr runs on, the Android app included.

* ``udp://host:514``: one message per datagram (RFC 5426).
* ``tcp://host:514``: octet-counting frames, ``<length> <message>`` (RFC 6587).
* ``tls://host:6514``: the same frames inside TLS, with the collector's
  certificate checked against the system's trust store (RFC 5425).

A message looks like::

    <134>1 2026-12-12T10:00:00.000Z nas ROMarr 4242 grab [romarr@32473 event="grab" platform="Super Nintendo"] Grabbed Chrono Trigger (USA) | ...

The severity follows the event: error for a failure, warning for a bad dump,
informational for the rest. A message is capped at 2048 octets, the size RFC
5424 says every receiver should accept, and a message with any non-ASCII
text starts with the UTF-8 byte order mark, as RFC 5424 section 6.4 requires.
ROMarr has no IANA private enterprise number, so its structured-data id
uses 32473, the number RFC 5612 reserves for examples.
"""

from __future__ import annotations

import datetime
import os
import socket
import ssl
import urllib.parse

from . import Connector
from .. import notify
from ..notify import Message
from ._base import fail, ok, require, value

#: Address schemes and the port each uses when the address names none.
SCHEMES = {"udp": 514, "tcp": 514, "tls": 6514}
#: Octets every receiver should accept (RFC 5424 section 6.1).
MAX_OCTETS = 2048
APP_NAME = "ROMarr"
#: RFC 5424 SD-ID: a name, "@", and a private enterprise number (here the
#: documentation number 32473, as ROMarr has none of its own).
SD_ID = "romarr@32473"
#: Severity per event (RFC 5424 table 2); anything else is informational.
SEVERITY = {notify.ON_FAILURE: 3, notify.ON_BAD_DUMP: 4}
INFORMATIONAL = 6
#: Facility names and codes (RFC 5424 table 1).
FACILITIES = {
    "kern": 0, "user": 1, "mail": 2, "daemon": 3, "auth": 4, "syslog": 5, "lpr": 6,
    "news": 7, "uucp": 8, "cron": 9, "authpriv": 10, "ftp": 11, "ntp": 12, "audit": 13,
    "alert": 14, "clock": 15,
    **{f"local{n}": 16 + n for n in range(8)},
}
BOM = b"\xef\xbb\xbf"
#: Characters of one structured-data value; platform names are far shorter.
PARAM_LIMIT = 200
TEST = Message("test", "ROMarr test notification",
               body="If you can read this, the connection works.")


def _address(cfg: dict) -> tuple[tuple[str, str, int] | None, str]:
    """``((scheme, host, port), "")`` or ``(None, why the address is unusable)``."""
    raw = value(cfg, "url")
    example = "e.g. udp://logs.example.org:514"
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError:
        return None, "the port must be a number from 1 to 65535"
    scheme = parts.scheme.lower()
    if scheme not in SCHEMES or "://" not in raw:
        return None, f"start the address with udp://, tcp:// or tls://, {example}"
    if (parts.username is not None or parts.path not in ("", "/") or parts.query
            or parts.fragment):
        return None, f"the address must be only a host and a port, {example}"
    if not parts.hostname:
        return None, f"the address needs a host name or IP address, {example}"
    if port == 0:
        return None, "the port must be a number from 1 to 65535"
    return (scheme, parts.hostname, port or SCHEMES[scheme]), ""


def facility(cfg: dict) -> int | None:
    """The configured facility code (default local0), or None if unknown."""
    raw = value(cfg, "facility").lower() or "local0"
    if raw.isdecimal():
        code = int(raw)
        return code if code <= 23 else None
    return FACILITIES.get(raw)


def _printable(text, limit: int) -> str:
    """Printable US-ASCII only (RFC 5424 header fields), or the nil value '-'."""
    out = "".join(ch for ch in str(text) if 33 <= ord(ch) <= 126)[:limit]
    return out or "-"


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _timestamp() -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def param(text) -> str:
    """A PARAM-VALUE: one line, with ``"``, ``\\`` and ``]`` escaped (RFC 5424 6.3.3)."""
    text = " ".join(str(text or "").split())[:PARAM_LIMIT]
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("]", "\\]")


def structured_data(message) -> str:
    params = [f'event="{param(message.event)}"']
    if str(message.platform or "").strip():
        params.append(f'platform="{param(message.platform)}"')
    return f"[{SD_ID} {' '.join(params)}]"


def message_text(message) -> str:
    """Title, body, reasons and link on one line, separated by `` | ``."""
    parts = [message.title, *str(message.body or "").splitlines(), *message.reasons,
             message.url]
    return " | ".join(" ".join(str(p).split()) for p in parts if str(p or "").strip())


def build(message, facility_code: int, *, hostname: str | None = None,
          procid: str | None = None) -> bytes:
    """One RFC 5424 message, at most :data:`MAX_OCTETS` octets."""
    pri = facility_code * 8 + SEVERITY.get(message.event, INFORMATIONAL)
    host = _printable(_hostname() if hostname is None else hostname, 255)
    proc = _printable(os.getpid() if procid is None else procid, 128)
    header = (f"<{pri}>1 {_timestamp()} {host} {APP_NAME} {proc} "
              f"{_printable(message.event, 32)} {structured_data(message)}").encode("utf-8")
    body = message_text(message).encode("utf-8")
    if not body:
        return header
    bom = b"" if body.isascii() else BOM
    room = MAX_OCTETS - len(header) - 1 - len(bom)
    if len(body) > room:
        body = body[:max(room, 0)].decode("utf-8", "ignore").encode("utf-8")
    return header + b" " + bom + body


def frame(msg: bytes) -> bytes:
    """RFC 6587 octet counting: ``MSG-LEN SP SYSLOG-MSG`` (also RFC 5425's frame)."""
    return str(len(msg)).encode("ascii") + b" " + msg


def _tls_context() -> ssl.SSLContext:
    """Use TLS 1.2 or later, verifying the certificate and host name."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def deliver(scheme: str, host: str, port: int, msg: bytes) -> str:
    """Send one message; '' when it left, else a reason a person can act on."""
    where = f"{host}:{port}"
    try:
        if scheme == "udp":
            family, kind, proto, _name, addr = socket.getaddrinfo(
                host, port, 0, socket.SOCK_DGRAM)[0]
            with socket.socket(family, kind, proto) as sock:
                sock.settimeout(notify.TIMEOUT)
                sock.sendto(msg, addr)
            return ""
        with socket.create_connection((host, port), timeout=notify.TIMEOUT) as sock:
            if scheme == "tls":
                with _tls_context().wrap_socket(sock, server_hostname=host) as tls:
                    tls.sendall(frame(msg))
            else:
                sock.sendall(frame(msg))
        return ""
    except ssl.SSLCertVerificationError as exc:
        return (f"the collector's TLS certificate at {where} is not trusted "
                f"({exc.verify_message or 'verification failed'})")
    except ssl.SSLError as exc:
        return f"the TLS handshake with {where} failed ({exc.reason or exc.__class__.__name__})"
    except (socket.gaierror, UnicodeError):
        return f"could not find the host {host}"
    except ConnectionRefusedError:
        return f"the collector at {where} refused the connection"
    except TimeoutError:
        return f"timed out reaching the collector at {where}"
    except OSError as exc:
        return f"could not reach the collector at {where} ({exc.__class__.__name__})"


def _settings(cfg: dict) -> tuple[tuple[str, str, int] | None, int | None, str]:
    if require(cfg, "url"):
        return None, None, "Syslog needs the collector's address, e.g. udp://logs.example.org:514"
    address, problem = _address(cfg)
    if problem:
        return None, None, problem
    code = facility(cfg)
    if code is None:
        return None, None, ("the facility must be local0 to local7, a name such as user "
                            "or daemon, or a number from 0 to 23")
    return address, code, ""


def send(cfg: dict, message) -> bool:
    address, code, problem = _settings(cfg)
    if problem:
        return fail(problem)
    why = deliver(*address, build(message, code))
    return fail(why) if why else ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Send one message whose event is ``test``, so no grab count includes it."""
    address, code, problem = _settings(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    scheme, host, port = address
    why = deliver(scheme, host, port, build(TEST, code))
    if why:
        return False, "Not delivered: " + why
    if scheme == "udp":
        return True, (f"Sent a test message to {host}:{port} over UDP. UDP has no delivery "
                      "receipt, so look for it in the collector.")
    return True, f"Delivered a test message to {host}:{port} over {scheme.upper()}"


CONNECTORS = (
    Connector(
        type="syslog", label="Syslog", category="monitoring",
        summary="Sends each event as an RFC 5424 syslog message over UDP, TCP or TLS to "
                "rsyslog, syslog-ng, Graylog or any SIEM.",
        help="The collector's address: udp://host:514, tcp://host:514 or tls://host:6514. "
             "The port may be left off; tls:// checks the collector's certificate.",
        fields=("url", "facility"),
        required=("url",),
        field_labels={"url": "Collector Address", "facility": "Facility"},
        field_help={
            "facility": "Optional. The syslog facility: local0 to local7, a standard name "
                        "such as user or daemon, or a number from 0 to 23. Empty means local0.",
        },
        send=send, test=test,
        upstream_url="https://datatracker.ietf.org/doc/html/rfc5424",
        credit="Syslog is the IETF's standard log protocol (RFC 5424, RFC 6587, RFC 5425).",
    ),
)
