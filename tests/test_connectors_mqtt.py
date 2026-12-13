"""MQTT connector: the bytes an MQTT 3.1.1 broker receives.

`RawServer` plays the broker. The tests decode every packet themselves,
following the OASIS MQTT 3.1.1 standard, rather than reusing the module's
encoder, so a mistake in the encoder cannot hide behind the same mistake in
the check.
"""

from __future__ import annotations

import json
import struct
import threading
import time

import pytest
from connector_harness import RawServer

from romarr import notify
from romarr.connectors import mqtt
from romarr.connectors._base import as_dict
from romarr.notify import Message

SEND = mqtt.CONNECTORS[0].send
TEST = mqtt.CONNECTORS[0].test


@pytest.fixture(autouse=True)
def fresh_discovery(monkeypatch):
    monkeypatch.setattr(mqtt, "_announced", set())


# --- an independent MQTT 3.1.1 decoder ---------------------------------------------

def remaining_length(data: bytes, i: int):
    """Decode the variable-length Remaining Length starting at data[i] (spec 2.2.3)."""
    multiplier, value = 1, 0
    while True:
        if i >= len(data):
            return None, i
        digit = data[i]
        i += 1
        value += (digit & 127) * multiplier
        multiplier *= 128
        if not digit & 128:
            return value, i


def split_packets(data: bytes):
    """Complete control packets in `data`, as (first byte, body) pairs."""
    out, i = [], 0
    while i < len(data):
        size, start = remaining_length(data, i + 1)
        if size is None or start + size > len(data):
            break
        out.append((data[i], data[start:start + size]))
        i = start + size
    return out


def string_at(body: bytes, i: int):
    size = struct.unpack("!H", body[i:i + 2])[0]
    return body[i + 2:i + 2 + size], i + 2 + size


def decode_connect(body: bytes) -> dict:
    name, i = string_at(body, 0)
    level, flags = body[i], body[i + 1]
    keepalive = struct.unpack("!H", body[i + 2:i + 4])[0]
    client, i = string_at(body, i + 4)
    out = {"protocol": name, "level": level, "flags": flags, "keepalive": keepalive,
           "client": client.decode(), "user": None, "password": None}
    if flags & 0x80:
        user, i = string_at(body, i)
        out["user"] = user.decode()
    if flags & 0x40:
        password, i = string_at(body, i)
        out["password"] = password
    assert i == len(body), "bytes left over after the CONNECT payload"
    return out


def decode_publish(first: int, body: bytes) -> dict:
    qos = (first >> 1) & 3
    topic, i = string_at(body, 0)
    packet_id = None
    if qos:
        packet_id = struct.unpack("!H", body[i:i + 2])[0]
        i += 2
    return {"dup": bool(first & 8), "qos": qos, "retain": bool(first & 1),
            "topic": topic.decode(), "packet_id": packet_id, "payload": body[i:]}


class FakeBroker:
    """A `RawServer` script: answers CONNECT with CONNACK and QoS 1 PUBLISH with PUBACK."""

    def __init__(self, code: int = 0, puback: bool = True):
        self.code = code
        self.puback = puback
        # RawServer handles each TCP connection in its own thread.
        self._connection = threading.local()

    def __call__(self, got: bytes):
        if not got:              # a new connection
            self._connection.answered = 0
            return None
        reply = b""
        packets = split_packets(got)
        for first, body in packets[self._connection.answered:]:
            kind = first >> 4
            if kind == 1:
                reply += bytes((0x20, 0x02, 0x00, self.code))
            elif kind == 3 and (first >> 1) & 3 == 1 and self.puback:
                reply += bytes((0x40, 0x02)) + decode_publish(first, body)["packet_id"].to_bytes(2, "big")
        self._connection.answered = len(packets)
        return reply or None


def received(srv: RawServer, count: int = 1, timeout: float = 5.0) -> list[bytes]:
    deadline = time.monotonic() + timeout
    while len(srv.received) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(srv.received) >= count, "the broker did not see the connection close"
    return srv.received


def cfg(port, **kw):
    return {"type": "mqtt", "name": "MQTT", "url": f"mqtt://127.0.0.1:{port}", **kw}


def grabbed():
    return Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo — from RetroWithin",
                   reasons=("+50 verified good dump [!]",), url="https://r.example/#queue",
                   platform="snes")


# --- the exchange ---------------------------------------------------------------------

def test_connect_publish_twice_and_disconnect_byte_for_byte():
    msg = grabbed()
    with RawServer(script=FakeBroker()) as srv:
        assert SEND(cfg(srv.port), msg), notify._last.reason
        data = received(srv)[0]
    packets = split_packets(data)
    assert [first >> 4 for first, _ in packets] == [1, 3, 3, 14]
    # CONNECT: "MQTT", level 4, clean session only, keep-alive 60, then the client id.
    first, body = packets[0]
    assert first == 0x10
    assert body[:10] == b"\x00\x04MQTT\x04\x02\x00\x3c"
    connect = decode_connect(body)
    assert connect["client"].startswith("romarr") and connect["client"].isalnum()
    assert 1 <= len(connect["client"]) <= 23
    assert connect["user"] is None and connect["password"] is None
    # PUBLISH to romarr/grab: QoS 0, not retained, the webhook's JSON as payload.
    payload = json.dumps(as_dict(msg), ensure_ascii=False).encode()
    topic = b"romarr/grab"
    variable = len(topic).to_bytes(2, "big") + topic
    size = len(variable) + len(payload)
    assert size > 127                                   # a two-byte Remaining Length
    expected = bytes((0x30, (size % 128) | 0x80, size // 128)) + variable + payload
    assert len(body) < 128                              # CONNECT: a one-byte length
    assert data[2 + len(body):].startswith(expected)    # the very next bytes
    assert json.loads(packets[1][1][len(variable):]) == as_dict(msg)
    # PUBLISH to romarr/last: the same payload with the RETAIN bit.
    last = decode_publish(*packets[2])
    assert packets[2][0] == 0x31
    assert last["topic"] == "romarr/last" and last["retain"] and last["qos"] == 0
    assert last["payload"] == payload
    # DISCONNECT closes the conversation.
    assert data.endswith(b"\xe0\x00")


def test_a_login_sets_both_flags_and_follows_the_client_id():
    with RawServer(script=FakeBroker()) as srv:
        assert SEND(cfg(srv.port, user="romarr", password="s3cret pass"), grabbed())
        first, body = split_packets(received(srv)[0])[0]
    connect = decode_connect(body)
    assert connect["flags"] == 0x80 | 0x40 | 0x02
    assert connect["user"] == "romarr"
    assert connect["password"] == b"s3cret pass"


def test_a_login_in_the_address_is_used_and_percent_decoded():
    with RawServer(script=FakeBroker()) as srv:
        url = f"mqtt://bob:p%40ss@127.0.0.1:{srv.port}"
        assert SEND({"type": "mqtt", "url": url}, grabbed())
        connect = decode_connect(split_packets(received(srv)[0])[0][1])
    assert connect["user"] == "bob" and connect["password"] == b"p@ss"


def test_a_password_without_a_user_name_is_refused_before_connecting():
    # Port 9 refuses connections: a reason about the user name proves none was tried.
    assert not SEND(cfg(9, password="secret"), grabbed())
    assert "user name" in notify._last.reason


def test_qos_1_numbers_each_publish_and_waits_for_its_puback():
    with RawServer(script=FakeBroker()) as srv:
        assert SEND(cfg(srv.port, qos="1"), Message("bad-dump", "Imported Sonic (World)"))
        packets = split_packets(received(srv)[0])
    publishes = [decode_publish(first, body) for first, body in packets if first >> 4 == 3]
    assert [p["topic"] for p in publishes] == ["romarr/bad-dump", "romarr/last"]
    assert [p["qos"] for p in publishes] == [1, 1]
    assert [p["packet_id"] for p in publishes] == [1, 2]
    assert [first for first, _ in packets if first >> 4 == 3] == [0x32, 0x33]
    assert not any(p["dup"] for p in publishes)


def test_qos_1_without_a_puback_fails_with_a_reason(monkeypatch):
    monkeypatch.setattr(mqtt, "TIMEOUT", 0.3)
    with RawServer(script=FakeBroker(puback=False)) as srv:
        assert not SEND(cfg(srv.port, qos="1"), grabbed())
    assert "did not confirm" in notify._last.reason
    assert "romarr/grab" in notify._last.reason


def test_a_refused_connack_is_put_in_words_and_nothing_is_published():
    codes = {1: "unacceptable protocol version", 2: "identifier rejected",
             3: "server unavailable", 4: "bad user name or password", 5: "not authorized",
             9: "return code 9"}
    broker = FakeBroker()
    with RawServer(script=broker) as srv:
        for count, (code, words) in enumerate(codes.items(), start=1):
            broker.code = code
            assert not SEND(cfg(srv.port, user="u", password="p"), grabbed())
            assert words in notify._last.reason
            packets = split_packets(received(srv, count)[count - 1])
            assert [first >> 4 for first, _ in packets] == [1]


def test_a_server_that_is_not_a_broker_is_named_as_such():
    with RawServer(script=lambda got: b"HTTP/1.1 400 Bad Request\r\n\r\n" if got else None) as srv:
        assert not SEND(cfg(srv.port), grabbed())
    assert "did not answer like an MQTT broker" in notify._last.reason


def test_a_broker_that_never_answers_times_out_with_a_reason(monkeypatch):
    monkeypatch.setattr(mqtt, "TIMEOUT", 0.3)
    with RawServer(script=lambda got: None) as srv:
        assert not SEND(cfg(srv.port), grabbed())
    assert "did not answer" in notify._last.reason


def test_mqtts_against_a_plain_listener_fails_fast_with_a_tls_reason():
    with RawServer(script=lambda got: b"HTTP/1.1 400 Bad Request\r\n\r\n" if got else None) as srv:
        started = time.monotonic()
        assert not SEND({"type": "mqtt", "url": f"mqtts://127.0.0.1:{srv.port}"}, grabbed())
    assert time.monotonic() - started < 5
    assert "TLS" in notify._last.reason


def test_an_unreachable_broker_fails_without_raising():
    assert not SEND(cfg(9), grabbed())
    assert "127.0.0.1:9" in notify._last.reason


@pytest.mark.parametrize("url, words", [
    ("", "needs the broker address"),
    ("http://127.0.0.1:1883", "mqtt://host:1883"),
    ("127.0.0.1:1883", "mqtt://host:1883"),
    ("mqtt://127.0.0.1:99999", "port"),
    ("mqtt://127.0.0.1:0", "port"),
    ("mqtt://127.0.0.1:abc", "port"),
    ("mqtt://", "host name"),
    ("mqtt://bad host:1883", "host name"),
    ("mqtt://127.0.0.1:1883/romarr", "Topic Prefix"),
    ("mqtt://127.0.0.1:1883?x=1", "only the broker"),
])
def test_an_address_that_is_not_an_mqtt_host_and_port_is_refused(url, words):
    assert not SEND({"type": "mqtt", "url": url}, grabbed())
    assert words in notify._last.reason


def test_the_default_ports():
    assert mqtt.broker("mqtt://broker.lan").port == 1883
    assert mqtt.broker("mqtts://broker.lan").port == 8883
    assert mqtt.broker("mqtts://broker.lan").tls
    assert mqtt.broker("mqtt://[::1]:1884").host == "::1"


@pytest.mark.parametrize("prefix, words", [
    ("home/#", "+ or #"), ("home/+/romarr", "+ or #"), ("$SYS", "starts with $"),
])
def test_a_prefix_with_wildcards_is_refused(prefix, words):
    assert not SEND(cfg(9, prefix=prefix), grabbed())
    assert words in notify._last.reason


def test_a_custom_prefix_loses_its_trailing_slash():
    with RawServer(script=FakeBroker()) as srv:
        assert SEND(cfg(srv.port, prefix="home/romarr/"), Message("update", "ROMarr 9 is out"))
        packets = split_packets(received(srv)[0])
    topics = [decode_publish(f, b)["topic"] for f, b in packets if f >> 4 == 3]
    assert topics == ["home/romarr/update", "home/romarr/last"]


def test_an_unknown_qos_is_refused():
    assert not SEND(cfg(9, qos="2"), grabbed())
    assert "QoS must be 0 or 1" in notify._last.reason


def test_home_assistant_discovery_is_published_once_and_retained():
    with RawServer(script=FakeBroker()) as srv:
        assert SEND(cfg(srv.port, discovery="yes"), grabbed())
        assert SEND(cfg(srv.port, discovery="yes"), grabbed())
        first, second = received(srv, 2)[:2]
    one = [decode_publish(f, b) for f, b in split_packets(first) if f >> 4 == 3]
    two = [decode_publish(f, b) for f, b in split_packets(second) if f >> 4 == 3]
    assert [p["topic"] for p in one] == ["homeassistant/sensor/romarr/last_event/config",
                                         "romarr/grab", "romarr/last"]
    assert [p["topic"] for p in two] == ["romarr/grab", "romarr/last"]
    config = one[0]
    assert config["retain"]
    body = json.loads(config["payload"])
    assert body["state_topic"] == "romarr/last"
    assert body["json_attributes_topic"] == "romarr/last"
    assert body["unique_id"] == "romarr_last_event"
    assert body["default_entity_id"] == "sensor.romarr_last_event"
    assert body["value_template"] == "{{ value_json.title[:255] }}"
    assert body["device"]["name"] == "ROMarr"


def test_the_test_button_publishes_to_the_test_topic_and_reannounces():
    with RawServer(script=FakeBroker()) as srv:
        assert SEND(cfg(srv.port, discovery="yes"), grabbed())
        ok, detail = TEST(cfg(srv.port, discovery="yes"))
        second = received(srv, 2)[1]
    assert ok, detail
    assert "romarr/test" in detail and "sensor.romarr_last_event" in detail
    publishes = [decode_publish(f, b) for f, b in split_packets(second) if f >> 4 == 3]
    assert [p["topic"] for p in publishes] == ["homeassistant/sensor/romarr/last_event/config",
                                               "romarr/test", "romarr/last"]
    assert json.loads(publishes[1]["payload"])["title"] == "ROMarr test notification"


def test_the_test_button_reports_a_refused_login():
    with RawServer(script=FakeBroker(code=4)) as srv:
        ok, detail = TEST(cfg(srv.port, user="u", password="wrong"))
    assert not ok and "bad user name or password" in detail


# --- the encoders, against the examples in the standard -----------------------------

@pytest.mark.parametrize("value, encoded", [
    (0, b"\x00"), (127, b"\x7f"), (128, b"\x80\x01"), (16_383, b"\xff\x7f"),
    (16_384, b"\x80\x80\x01"), (2_097_151, b"\xff\xff\x7f"),
    (2_097_152, b"\x80\x80\x80\x01"), (268_435_455, b"\xff\xff\xff\x7f"),
])
def test_remaining_length_matches_the_table_in_section_2_2_3(value, encoded):
    assert mqtt.encode_length(value) == encoded
    assert remaining_length(encoded, 0) == (value, len(encoded))


def test_remaining_length_refuses_what_four_bytes_cannot_hold():
    with pytest.raises(ValueError):
        mqtt.encode_length(268_435_456)


def test_utf8_strings_follow_section_1_5_3():
    assert mqtt.encode_string("MQTT") == b"\x00\x04MQTT"
    # The standard's own example: "A" then U+2A6D4.
    assert mqtt.encode_string("A\U0002A6D4") == b"\x00\x05\x41\xf0\xaa\x9b\x94"
    for bad in ("a\x00b", "\ud800", "x" * 65_536):
        with pytest.raises(ValueError):
            mqtt.encode_string(bad)


def test_a_qos_1_publish_needs_a_packet_identifier():
    with pytest.raises(ValueError):
        mqtt.publish_packet("romarr/x", b"{}", qos=1, packet_id=0)
    assert mqtt.publish_packet("a", b"x", qos=1, packet_id=258) == b"\x32\x06\x00\x01a\x01\x02x"
