"""MQTT: publish every ROMarr event to an MQTT broker as JSON.

A small MQTT 3.1.1 client on the standard library's ``socket`` and ``ssl``
modules, so it needs no paho and runs wherever ROMarr does, the Android app
included. Each delivery is one short connection:

1. CONNECT with a fresh client id, a clean session and the optional login,
   then wait for the broker's CONNACK and turn a refusal into words;
2. PUBLISH the structured event (the generic webhook's JSON) to
   ``<prefix>/<event>``, e.g. ``romarr/import``. Not retained: an event that
   is replayed whenever a subscriber reconnects would re-run automations;
3. PUBLISH the same JSON, retained, to ``<prefix>/last``, so a dashboard or
   a sensor always has the latest event;
4. DISCONNECT.

QoS 0 is the default; with QoS 1 every PUBLISH waits for the broker's
PUBACK. ``mqtts://`` wraps the socket in TLS with certificate checks.

With Home Assistant discovery turned on, ROMarr also publishes a retained
sensor definition to ``homeassistant/sensor/romarr/last_event/config``
(once per process, and again from the Test button), which makes Home
Assistant show ``sensor.romarr_last_event`` fed by ``<prefix>/last``.

Packet layouts follow the OASIS MQTT 3.1.1 standard (section numbers below).
"""

from __future__ import annotations

import dataclasses
import json
import re
import socket
import ssl
import struct
import threading
import urllib.parse
import uuid

from . import Connector
from ._base import as_dict, fail, ok, reason, test_message, value

#: Seconds to wait for the connection and for each answer (notify.TIMEOUT).
TIMEOUT = 15
#: Seconds announced in CONNECT. A delivery lasts well under this.
KEEPALIVE = 60
DEFAULT_PREFIX = "romarr"
PORTS = {"mqtt": 1883, "mqtts": 8883}

#: Home Assistant's default discovery prefix, component and object id.
DISCOVERY_TOPIC = "homeassistant/sensor/romarr/last_event/config"

# Control packet types (2.2.1).
CONNECT, CONNACK, PUBLISH, PUBACK, DISCONNECT = 1, 2, 3, 4, 14
DISCONNECT_PACKET = bytes((DISCONNECT << 4, 0))

#: CONNACK return codes (3.2.2.3), worded for the Test button.
CONNACK_CODES = {
    1: "it does not accept MQTT 3.1.1 (unacceptable protocol version)",
    2: "it rejected the client id (identifier rejected)",
    3: "the MQTT service is unavailable (server unavailable)",
    4: "bad user name or password",
    5: "this login may not connect (not authorized)",
}

#: Largest Remaining Length MQTT can encode (2.2.3).
MAX_REMAINING = 268_435_455

_HOST = re.compile(r"^[A-Za-z0-9._:-]+$")

_announced: set[tuple] = set()
_announced_lock = threading.Lock()


class _Problem(Exception):
    """A delivery problem whose message a person can act on."""


@dataclasses.dataclass(frozen=True)
class Broker:
    host: str
    port: int
    tls: bool
    user: str = ""
    password: str = ""


# --- encoding (MQTT 3.1.1) ------------------------------------------------------

def encode_length(n: int) -> bytes:
    """The Remaining Length field: 7 bits a byte, low bits first, top bit = more (2.2.3)."""
    if not 0 <= n <= MAX_REMAINING:
        raise ValueError(f"an MQTT packet carries at most {MAX_REMAINING} bytes")
    out = bytearray()
    while True:
        n, digit = divmod(n, 128)
        out.append(digit | (0x80 if n else 0))
        if not n:
            return bytes(out)


def encode_string(text: str) -> bytes:
    """A UTF-8 encoded string: a two-byte big-endian length, then the bytes (1.5.3).

    The spec forbids U+0000 and the surrogates U+D800..U+DFFF (which Python
    refuses to encode as UTF-8) and allows at most 65535 bytes.
    """
    if "\x00" in text:
        raise ValueError("MQTT text cannot contain the null character")
    data = text.encode("utf-8")           # UnicodeEncodeError (a ValueError) on surrogates
    if len(data) > 0xFFFF:
        raise ValueError("MQTT text is at most 65535 bytes")
    return struct.pack("!H", len(data)) + data


def encode_bytes(data: bytes) -> bytes:
    """Binary Data, used for the password: a two-byte length, then the bytes (1.5.3)."""
    if len(data) > 0xFFFF:
        raise ValueError("an MQTT password is at most 65535 bytes")
    return struct.pack("!H", len(data)) + data


def connect_packet(client_id: str, user: str = "", password: str = "",
                   keepalive: int = KEEPALIVE) -> bytes:
    """CONNECT (3.1): protocol "MQTT" level 4, clean session, optional login."""
    flags = 0x02                                         # Clean Session
    payload = encode_string(client_id)
    if user:
        flags |= 0x80
        payload += encode_string(user)
    if password:
        if not user:                                     # MQTT-3.1.2-22
            raise ValueError("a password needs a user name")
        flags |= 0x40
        payload += encode_bytes(password.encode("utf-8"))
    variable = encode_string("MQTT") + bytes((4, flags)) + struct.pack("!H", keepalive)
    body = variable + payload
    return bytes((CONNECT << 4,)) + encode_length(len(body)) + body


def publish_packet(topic: str, payload: bytes, *, qos: int = 0, retain: bool = False,
                   packet_id: int = 0) -> bytes:
    """PUBLISH (3.3): flags DUP=0, QoS, RETAIN; a Packet Identifier only for QoS 1."""
    if qos not in (0, 1):
        raise ValueError("only QoS 0 and 1 are supported")
    if qos and not 0 < packet_id <= 0xFFFF:              # MQTT-2.3.1-1
        raise ValueError("a QoS 1 PUBLISH needs a non-zero packet identifier")
    variable = encode_string(topic) + (struct.pack("!H", packet_id) if qos else b"")
    body = variable + payload
    first = (PUBLISH << 4) | (qos << 1) | (1 if retain else 0)
    return bytes((first,)) + encode_length(len(body)) + body


def topic_problem(topic: str) -> str:
    """Why `topic` cannot be published to (4.7, 3.3.2), or ''."""
    if not topic:
        return "is empty"
    if "+" in topic or "#" in topic:
        return "contains + or #, which are subscription wildcards and not allowed when publishing"
    if topic.startswith("$"):
        return "starts with $, which brokers keep for their own topics"
    if "\x00" in topic:
        return "contains the null character"
    try:
        size = len(topic.encode("utf-8"))
    except UnicodeEncodeError:
        return "is not valid text"
    return "is longer than 65535 bytes" if size > 0xFFFF else ""


# --- configuration ---------------------------------------------------------------

def broker(url: str) -> Broker:
    """The broker an ``mqtt://`` or ``mqtts://`` address names. ValueError says why not."""
    if not url:
        raise ValueError("MQTT needs the broker address, like mqtt://broker.example:1883")
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in PORTS or "://" not in url:
        raise ValueError("enter the broker as mqtt://host:1883, or mqtts://host:8883 for TLS")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("the broker's port must be a number from 1 to 65535") from None
    port = PORTS[scheme] if port is None else port
    if not 0 < port < 65536:
        raise ValueError("the broker's port must be a number from 1 to 65535")
    host = parts.hostname or ""
    if not host or not _HOST.match(host):
        raise ValueError("the broker address needs a host name or IP address, "
                         "like mqtt://broker.example:1883")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("enter only the broker's host and port, like mqtt://host:1883; "
                         "the topic goes in Topic Prefix")
    unquote = urllib.parse.unquote
    return Broker(host, port, scheme == "mqtts",
                  unquote(parts.username or ""), unquote(parts.password or ""))


def _prefix(cfg: dict) -> str:
    return value(cfg, "prefix").rstrip("/").strip() or DEFAULT_PREFIX


def _qos(cfg: dict) -> int:
    raw = value(cfg, "qos") or "0"
    if raw not in ("0", "1"):
        raise ValueError("QoS must be 0 or 1")
    return int(raw)


def _wants_discovery(cfg: dict) -> bool:
    return value(cfg, "discovery").lower() in ("yes", "true", "on", "1")


def discovery_config(prefix: str) -> dict:
    """Home Assistant MQTT discovery for ``sensor.romarr_last_event``.

    The state is the latest title (cut to Home Assistant's 255-character
    state limit by the template); the whole event becomes its attributes.
    Keys Home Assistant does not know are dropped by its discovery schema,
    so ``default_entity_id`` is safe on older versions; there the device
    name plus the entity name give the same entity id.
    """
    last = f"{prefix}/last"
    return {
        "name": "Last event",
        "unique_id": "romarr_last_event",
        "default_entity_id": "sensor.romarr_last_event",
        "state_topic": last,
        "value_template": "{{ value_json.title[:255] }}",
        "json_attributes_topic": last,
        "icon": "mdi:gamepad-variant",
        "device": {"identifiers": ["romarr"], "name": "ROMarr", "model": "ROMarr"},
    }


# --- the exchange -----------------------------------------------------------------

def _recv_exact(sock, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise _Problem("the broker closed the connection before answering")
        data += chunk
    return data


def _read_packet(sock, expect: int, limit: int = 1024) -> tuple[int, bytes]:
    """One control packet from the broker: (first byte, rest after the length).

    `expect` is the packet type that must come next. Anything else is not
    read further: a web server answering on the port would otherwise be
    waited on for bytes it is never going to send.
    """
    first = _recv_exact(sock, 1)[0]
    if first >> 4 != expect:
        raise _Problem("the server did not answer like an MQTT broker")
    size, shift = 0, 0
    for _ in range(4):
        digit = _recv_exact(sock, 1)[0]
        size |= (digit & 0x7F) << shift
        if not digit & 0x80:
            break
        shift += 7
    else:
        raise _Problem("the server did not answer like an MQTT broker")
    if size > limit:
        raise _Problem("the server did not answer like an MQTT broker")
    return first, _recv_exact(sock, size)


def _await_connack(sock) -> None:
    try:
        first, body = _read_packet(sock, CONNACK)
    except (socket.timeout, TimeoutError):
        raise _Problem(f"the broker did not answer the connection within {TIMEOUT:g} seconds; "
                       "is this an MQTT port?") from None
    if first != CONNACK << 4 or len(body) != 2:     # MQTT-3.2.0-1: CONNACK comes first
        raise _Problem("the server did not answer like an MQTT broker")
    if body[1]:
        words = CONNACK_CODES.get(body[1], f"return code {body[1]}")
        raise _Problem(f"the broker refused the connection: {words}")


def _await_puback(sock, packet_id: int, topic: str) -> None:
    try:
        first, body = _read_packet(sock, PUBACK)
    except (socket.timeout, TimeoutError):
        raise _Problem(f"the broker did not confirm the message to {topic} within "
                       f"{TIMEOUT:g} seconds (QoS 1)") from None
    if first != PUBACK << 4 or len(body) != 2 or struct.unpack("!H", body)[0] != packet_id:
        raise _Problem(f"the broker answered the message to {topic} with something "
                       "other than its PUBACK")


def _exchange(target: Broker, hello: bytes, publishes, qos: int) -> None:
    """Send CONNECT (`hello`), publish each (topic, payload, retain), disconnect."""
    raw = socket.create_connection((target.host, target.port), timeout=TIMEOUT)
    sock = raw
    try:
        if target.tls:
            context = ssl.create_default_context()
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            sock = context.wrap_socket(raw, server_hostname=target.host)
        sock.settimeout(TIMEOUT)
        sock.sendall(hello)
        _await_connack(sock)
        packet_id = 0
        for topic, payload, retain in publishes:
            if qos:
                packet_id += 1
            sock.sendall(publish_packet(topic, payload, qos=qos, retain=retain,
                                        packet_id=packet_id))
            if qos:
                _await_puback(sock, packet_id, topic)
        sock.sendall(DISCONNECT_PACKET)
    finally:
        for each in (sock, raw):
            try:
                each.close()
            except OSError:
                pass


def _deliver(cfg: dict, message, *, announce: bool = False) -> bool:
    try:
        target = broker(value(cfg, "url"))
        qos = _qos(cfg)
    except ValueError as exc:
        return fail(str(exc))
    user = value(cfg, "user") or target.user
    password = str(cfg.get("password") or "") or target.password
    if password and not user:
        return fail("MQTT sends a password only together with a user name; enter the user name")
    try:
        hello = connect_packet("romarr" + uuid.uuid4().hex[:16], user, password)
    except ValueError as exc:
        return fail(f"the login cannot be sent over MQTT: {exc}")
    prefix = _prefix(cfg)
    topics = (f"{prefix}/{message.event}", f"{prefix}/last")
    for topic in topics:
        problem = topic_problem(topic)
        if problem:
            return fail(f"the topic {topic!r} {problem}; change Topic Prefix")
    payload = json.dumps(as_dict(message), ensure_ascii=False).encode("utf-8", "replace")
    publishes = []
    key = (target.host, target.port, prefix)
    if _wants_discovery(cfg):
        with _announced_lock:
            fresh = announce or key not in _announced
        if fresh:
            config = json.dumps(discovery_config(prefix)).encode()
            publishes.append((DISCOVERY_TOPIC, config, True))
    publishes += [(topics[0], payload, False), (topics[1], payload, True)]
    where = f"{target.host}:{target.port}"
    try:
        _exchange(target, hello, publishes, qos)
    except _Problem as exc:
        return fail(str(exc))
    # SSLCertVerificationError is also a ValueError, so it is caught first.
    except ssl.SSLCertVerificationError as exc:
        return fail(f"the broker's TLS certificate at {where} is not trusted "
                    f"({exc.verify_message or 'certificate verify failed'})")
    except ssl.SSLError as exc:
        return fail(f"TLS with {where} failed ({exc.reason or exc.__class__.__name__}); "
                    "is that port really an mqtts:// (TLS) listener?")
    except (socket.timeout, TimeoutError):
        return fail(f"the broker at {where} did not answer within {TIMEOUT:g} seconds")
    except socket.gaierror:
        return fail(f"could not find the host {target.host}")
    except ConnectionRefusedError:
        return fail(f"nothing accepted the connection at {where}; check that the broker "
                    "runs and listens on that port")
    except ConnectionResetError:
        return fail(f"the broker at {where} closed the connection; is that port an "
                    "MQTT listener, and does it need TLS (mqtts://)?")
    except OSError as exc:
        return fail(f"could not reach the broker at {where} ({exc.__class__.__name__})")
    if publishes[0][0] == DISCOVERY_TOPIC:
        with _announced_lock:
            _announced.add(key)
    return ok()


def send(cfg: dict, message) -> bool:
    return _deliver(cfg, message)


def test(cfg: dict) -> tuple[bool, str]:
    """Connect, log in and publish a test event to ``<prefix>/test``.

    A separate ``test`` topic keeps the Test button away from automations
    that listen to real events. With discovery on, the sensor definition is
    sent again, which also recreates a sensor deleted in Home Assistant.
    """
    message = dataclasses.replace(test_message(), event="test")
    if not _deliver(cfg, message, announce=True):
        return False, "Not delivered: " + reason()
    prefix = _prefix(cfg)
    note = (" and announced sensor.romarr_last_event to Home Assistant"
            if _wants_discovery(cfg) else "")
    return True, f"Connected and published to {prefix}/test and {prefix}/last{note}."


CONNECTORS = (
    Connector(
        type="mqtt", label="MQTT", category="home-automation",
        summary="Publishes every event as JSON to an MQTT broker (romarr/import, romarr/grab "
                "...), with the latest one retained, and can announce a Home Assistant sensor.",
        help="The broker address: mqtt://host:1883, or mqtts://host:8883 for TLS.",
        fields=("url", "user", "password", "prefix", "qos", "discovery"),
        required=("url",),
        field_labels={"url": "Broker Address", "user": "User Name", "password": "Password",
                      "prefix": "Topic Prefix", "qos": "QoS", "discovery": "Home Assistant Discovery"},
        field_help={
            "user": "Optional. A login the broker accepts. Leave empty for a broker that "
                    "allows anonymous clients.",
            "password": "Optional. The password for that user name.",
            "prefix": "Optional, default romarr. Each event goes to <prefix>/<event> "
                      "(romarr/import, romarr/bad-dump ...) and, retained, to <prefix>/last. "
                      "No + or #.",
            "qos": "Optional. 0 (default) sends each message once; 1 waits for the broker "
                   "to confirm each one.",
            "discovery": "Optional. 'yes' also announces sensor.romarr_last_event to Home "
                         "Assistant through MQTT discovery (prefix homeassistant).",
        },
        send=send, test=test,
        upstream_url="https://docs.oasis-open.org/mqtt/mqtt/v3.1.1/os/mqtt-v3.1.1-os.html",
        credit="MQTT is an OASIS standard; Home Assistant MQTT discovery is documented by "
               "the Home Assistant project.",
    ),
)
