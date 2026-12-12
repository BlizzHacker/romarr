"""Graylog: send each event as a GELF 1.1 message over HTTP, UDP or TCP.

The address picks the transport, matching the three GELF inputs Graylog has:

* ``http(s)://host:12201/gelf``: one JSON POST per event (GELF HTTP input).
* ``udp://host:12201``: the JSON, zlib-compressed, in one datagram; a message
  over 8192 bytes after compression is split into GELF chunks (magic bytes
  ``0x1e 0x0f``, an 8-byte message id, sequence number and count, at most
  128 chunks), each datagram at most 8192 bytes.
* ``tcp://host:12201``: the uncompressed JSON ending in a null byte, GELF
  TCP's frame. JSON escapes every control character, so the payload itself
  never contains one.

Each message carries ``short_message`` (the title), ``full_message`` (title,
body, reasons, link), a syslog ``level`` (3 error for a failure, 4 warning
for a bad dump, 6 informational otherwise) and the additional fields
``_event`` and ``_platform``.
"""

from __future__ import annotations

import json
import math
import os
import socket
import time
import urllib.parse
import zlib

from . import Connector
from .. import notify
from ..notify import Message
from ._base import base_url, fail, ok, plain, reason, request, require, value

DEFAULT_PORT = 12201
#: Largest datagram sent, chunk header included; every Graylog component
#: accepts 8192 bytes.
UDP_LIMIT = 8192
CHUNK_MAGIC = b"\x1e\x0f"
CHUNK_HEADER = 12
MAX_CHUNKS = 128
#: Characters of full_message kept; far beyond any ROMarr message.
TEXT_LIMIT = 32_000
#: Syslog levels per event; the rest are informational (6).
LEVELS = {notify.ON_FAILURE: 3, notify.ON_BAD_DUMP: 4}
INFORMATIONAL = 6
TEST = Message("test", "ROMarr test notification",
               body="If you can read this, the connection works.")


def _target(cfg: dict) -> tuple[tuple[str, str, int] | None, str]:
    """``(("http", url, 0) or (scheme, host, port), "")``, or ``(None, why not)``."""
    raw = value(cfg, "url")
    example = "e.g. http://graylog:12201/gelf or udp://graylog:12201"
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError:
        return None, "the port must be a number from 1 to 65535"
    scheme = parts.scheme.lower()
    if scheme in ("http", "https"):
        url = base_url(cfg)
        if not url:
            return None, f"enter the GELF input's address, {example}"
        if urllib.parse.urlsplit(url).path in ("", "/"):
            url += "/gelf"
        return ("http", url, 0), ""
    if scheme not in ("udp", "tcp") or "://" not in raw:
        return None, f"start the address with http://, https://, udp:// or tcp://, {example}"
    if (parts.username is not None or parts.path not in ("", "/") or parts.query
            or parts.fragment):
        return None, f"a udp:// or tcp:// address must be only a host and a port, {example}"
    if not parts.hostname:
        return None, f"the address needs a host name or IP address, {example}"
    if port == 0:
        return None, "the port must be a number from 1 to 65535"
    return (scheme, parts.hostname, port or DEFAULT_PORT), ""


def _hostname() -> str:
    try:
        return socket.gethostname() or "ROMarr"
    except OSError:
        return "ROMarr"


def gelf(message) -> dict:
    """The GELF 1.1 payload for `message`."""
    out = {"version": "1.1", "host": _hostname(),
           "short_message": (message.title or message.event or "ROMarr event")[:TEXT_LIMIT],
           "full_message": plain(message)[:TEXT_LIMIT],
           "timestamp": round(time.time(), 3),
           "level": LEVELS.get(message.event, INFORMATIONAL),
           "_event": message.event}
    if str(message.platform or "").strip():
        out["_platform"] = message.platform
    return out


def datagrams(data: bytes) -> list[bytes]:
    """`data` zlib-compressed, as one datagram or as GELF chunks."""
    packed = zlib.compress(data)
    if len(packed) <= UDP_LIMIT:
        return [packed]
    size = UDP_LIMIT - CHUNK_HEADER
    count = math.ceil(len(packed) / size)
    if count > MAX_CHUNKS:
        raise ValueError("message too large for GELF chunking")
    message_id = os.urandom(8)
    return [CHUNK_MAGIC + message_id + bytes((seq, count)) + packed[seq * size:(seq + 1) * size]
            for seq in range(count)]


def _sockets(scheme: str, host: str, port: int, data: bytes) -> str:
    """Send over UDP or TCP; '' when it left, else a reason a person can act on."""
    where = f"{host}:{port}"
    packets: list[bytes] = []
    if scheme == "udp":
        try:
            packets = datagrams(data)
        except ValueError:
            return "the message is too large for GELF over UDP; use tcp:// or http://"
    try:
        if scheme == "udp":
            family, kind, proto, _name, addr = socket.getaddrinfo(
                host, port, 0, socket.SOCK_DGRAM)[0]
            with socket.socket(family, kind, proto) as sock:
                sock.settimeout(notify.TIMEOUT)
                for packet in packets:
                    sock.sendto(packet, addr)
            return ""
        with socket.create_connection((host, port), timeout=notify.TIMEOUT) as sock:
            sock.sendall(data + b"\x00")
        return ""
    except (socket.gaierror, UnicodeError):
        return f"could not find the host {host}"
    except ConnectionRefusedError:
        return f"Graylog at {where} refused the connection"
    except TimeoutError:
        return f"timed out reaching Graylog at {where}"
    except OSError as exc:
        return f"could not reach Graylog at {where} ({exc.__class__.__name__})"


def send(cfg: dict, message) -> bool:
    if require(cfg, "url"):
        return fail("GELF needs the Graylog input's address, e.g. udp://graylog:12201")
    target, problem = _target(cfg)
    if problem:
        return fail(problem)
    scheme, where, port = target
    if scheme == "http":
        return request("POST", where, payload=gelf(message))[0]
    data = json.dumps(gelf(message)).encode("utf-8")
    why = _sockets(scheme, where, port, data)
    return fail(why) if why else ok()


def test(cfg: dict) -> tuple[bool, str]:
    """Send one message whose ``_event`` is ``test``."""
    if require(cfg, "url"):
        return False, "Enter the GELF Input Address first."
    target, problem = _target(cfg)
    if problem:
        return False, problem[0].upper() + problem[1:] + "."
    if not send(cfg, TEST):
        return False, "Not delivered: " + reason()
    scheme, where, port = target
    if scheme == "udp":
        return True, (f"Sent a test message to {where}:{port} over UDP. UDP has no delivery "
                      "receipt, so search Graylog for _event:test.")
    return True, "Graylog took a test message; search for it with _event:test"


CONNECTORS = (
    Connector(
        type="gelf", label="Graylog (GELF)", category="monitoring",
        summary="Sends each event to Graylog as a GELF 1.1 message over HTTP, UDP or TCP, "
                "with the event and platform as searchable fields.",
        help="The address of a GELF input in Graylog (System > Inputs): "
             "http://graylog:12201/gelf for GELF HTTP, udp://graylog:12201 for GELF UDP or "
             "tcp://graylog:12201 for GELF TCP.",
        fields=("url",),
        required=("url",),
        field_labels={"url": "GELF Input Address"},
        send=send, test=test,
        upstream_url="https://go2docs.graylog.org/current/getting_in_log_data/gelf_format.html",
        credit="GELF, the Graylog Extended Log Format, and Graylog are by Graylog, Inc.",
    ),
)
