"""Syslog connector: RFC 5424 messages as a collector receives them."""

from __future__ import annotations

import re
import ssl
import time

from connector_harness import RawServer

from romarr import notify
from romarr.connectors import syslog_rfc5424 as syslog
from romarr.notify import Message

SEND = syslog.CONNECTORS[0].send
TEST = syslog.CONNECTORS[0].test

#: HEADER SP STRUCTURED-DATA [SP MSG], with the fields captured.
SHAPE = re.compile(
    rb"^<(?P<pri>\d{1,3})>1 (?P<ts>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z) (?P<host>\S+) ROMarr "
    rb"(?P<proc>\S+) (?P<msgid>\S+) (?P<sd>\[romarr@32473 [^\n]*?(?<!\\)\])(?: (?P<msg>.*))?$",
    re.S)


def cfg(url, **kw):
    return {"type": "syslog", "name": "Syslog", "url": url, **kw}


def parse(raw: bytes) -> dict:
    match = SHAPE.match(raw)
    assert match, raw
    return match.groupdict()


def wait_for(srv, count: int) -> list[bytes]:
    """Every datagram once `count` of them have arrived."""
    deadline = time.monotonic() + 5
    while len(srv.received) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(srv.received) >= count, srv.received
    return list(srv.received)


def grab():
    return Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo - from RetroWithin",
                   reasons=("+50 verified good dump [!]",), platform="Super Nintendo")


def test_udp_sends_one_rfc5424_datagram():
    with RawServer("udp") as srv:
        assert SEND(cfg(f"udp://127.0.0.1:{srv.port}"), grab())
        raw = srv.wait()
    parts = parse(raw)
    assert parts["pri"] == b"134"                      # local0 (16) * 8 + informational (6)
    assert parts["msgid"] == b"grab"
    assert parts["sd"] == b'[romarr@32473 event="grab" platform="Super Nintendo"]'
    assert parts["msg"] == (b"Grabbed Chrono Trigger (USA) | Super Nintendo - from RetroWithin | "
                            b"+50 verified good dump [!]")
    assert parts["proc"].isdigit()


def test_severity_follows_the_event_and_facility_is_configurable():
    with RawServer("udp") as srv:
        SEND(cfg(f"udp://127.0.0.1:{srv.port}"), Message("failure", "Failed Zelda"))
        SEND(cfg(f"udp://127.0.0.1:{srv.port}", facility="user"), Message("bad-dump", "Imported Mario"))
        SEND(cfg(f"udp://127.0.0.1:{srv.port}", facility="3"), Message("update", "ROMarr 9"))
        pris = sorted(parse(raw)["pri"] for raw in wait_for(srv, 3))
    assert pris == sorted([b"131", b"12", b"30"])   # 16*8+3, 1*8+4, 3*8+6


def test_structured_data_values_are_escaped():
    msg = Message("grab", "x", platform='Sega "Mega" Drive [JP] \\ v1')
    assert syslog.structured_data(msg) == r'[romarr@32473 event="grab" platform="Sega \"Mega\" Drive [JP\] \\ v1"]'


def test_an_ascii_message_has_no_bom_and_a_unicode_one_starts_with_it():
    ascii_msg = syslog.build(Message("grab", "Plain title"), 16, hostname="nas", procid="1")
    unicode_msg = syslog.build(Message("grab", "Pokémon Red"), 16, hostname="nas", procid="1")
    assert syslog.BOM not in ascii_msg
    assert parse(unicode_msg)["msg"].startswith(syslog.BOM + "Pokémon".encode())


def test_header_fields_are_printable_ascii_or_nil():
    raw = syslog.build(Message("grab", "x"), 16, hostname="ma chine\u00e9", procid="")
    parts = parse(raw)
    assert parts["host"] == b"machine" and parts["proc"] == b"-"


def test_a_long_message_is_cut_to_2048_octets_on_a_whole_character():
    raw = syslog.build(Message("grab", "é" * 3000), 16, hostname="nas", procid="1")
    assert len(raw) <= syslog.MAX_OCTETS
    raw.decode("utf-8")                              # no split character


def test_tcp_uses_octet_counting_frames():
    with RawServer("tcp") as srv:
        assert SEND(cfg(f"tcp://127.0.0.1:{srv.port}"), grab())
        raw = srv.wait()
    length, _sp, msg = raw.partition(b" ")
    assert int(length) == len(msg)
    assert parse(msg)["msgid"] == b"grab"


class _PlainContext:
    """Stands in for the TLS context: records the host name, skips the crypto."""

    def __init__(self):
        self.hostnames = []

    def wrap_socket(self, sock, server_hostname=None):
        self.hostnames.append(server_hostname)
        return sock


def test_tls_wraps_the_connection_and_sends_the_same_frame(monkeypatch):
    context = _PlainContext()
    monkeypatch.setattr(syslog, "_tls_context", lambda: context)
    with RawServer("tcp") as srv:
        assert SEND(cfg(f"tls://127.0.0.1:{srv.port}"), grab())
        raw = srv.wait()
    assert context.hostnames == ["127.0.0.1"]
    length, _sp, msg = raw.partition(b" ")
    assert int(length) == len(msg) and parse(msg)["msgid"] == b"grab"


def test_the_real_tls_context_checks_certificates_and_host_names():
    context = syslog._tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_a_collector_that_does_not_speak_tls_is_reported():
    with RawServer("tcp", script=lambda got: b"HTTP/1.1 400 Bad Request\r\n\r\n" if got else None) as srv:
        assert not SEND(cfg(f"tls://127.0.0.1:{srv.port}"), grab())
    assert "TLS handshake" in notify._last.reason


def test_a_closed_port_is_reported_without_raising():
    assert not SEND(cfg("tcp://127.0.0.1:9"), grab())
    assert "refused the connection" in notify._last.reason


def test_addresses_that_are_not_host_and_port_are_refused():
    for bad, words in (("", "address"), ("http://logs.example.org:514", "udp://"),
                       ("logs.example.org:514", "udp://"),
                       ("udp://logs.example.org:514/path", "only a host and a port"),
                       ("udp://user:pw@logs.example.org:514", "only a host and a port"),
                       ("udp://:514", "host name"), ("udp://logs.example.org:99999", "port"),
                       ("udp://logs.example.org:0", "port")):
        assert not SEND(cfg(bad), grab()), bad
        assert words in notify._last.reason, (bad, notify._last.reason)


def test_ports_default_by_scheme_and_ipv6_literals_parse():
    assert syslog._address(cfg("udp://logs.example.org"))[0] == ("udp", "logs.example.org", 514)
    assert syslog._address(cfg("TCP://logs.example.org"))[0] == ("tcp", "logs.example.org", 514)
    assert syslog._address(cfg("tls://logs.example.org"))[0] == ("tls", "logs.example.org", 6514)
    assert syslog._address(cfg("udp://[::1]:5514"))[0] == ("udp", "::1", 5514)


def test_an_unknown_facility_is_refused():
    assert not SEND(cfg("udp://127.0.0.1:9", facility="local9"), grab())
    assert "facility" in notify._last.reason
    assert syslog.facility(cfg("x", facility="LOCAL7")) == 23
    assert syslog.facility(cfg("x", facility="24")) is None


def test_the_test_button_over_udp_says_there_is_no_receipt():
    with RawServer("udp") as srv:
        ok, detail = TEST(cfg(f"udp://127.0.0.1:{srv.port}"))
        raw = srv.wait()
    assert ok and "no delivery receipt" in detail
    assert parse(raw)["msgid"] == b"test"


def test_the_test_button_over_tcp_confirms_delivery():
    with RawServer("tcp") as srv:
        ok, detail = TEST(cfg(f"tcp://127.0.0.1:{srv.port}"))
        srv.wait()
    assert ok and "over TCP" in detail


def test_the_test_button_explains_a_bad_address():
    ok, detail = TEST(cfg("https://logs.example.org"))
    assert not ok and detail.startswith("Start the address with udp://")
