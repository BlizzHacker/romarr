"""Graylog GELF connector: GELF 1.1 over HTTP, UDP (compressed, chunked) and TCP."""

from __future__ import annotations

import json
import random
import string
import time
import zlib

from connector_harness import CaptureServer, RawServer

from romarr import notify
from romarr.connectors import gelf
from romarr.notify import Message

SEND = gelf.CONNECTORS[0].send
TEST = gelf.CONNECTORS[0].test


def cfg(url, **kw):
    return {"type": "gelf", "name": "Graylog", "url": url, **kw}


def grab():
    return Message("grab", "Grabbed Chrono Trigger (USA)", body="Super Nintendo",
                   reasons=("+50 verified good dump [!]",), platform="Super Nintendo")


def wait_for(srv, count: int) -> list[bytes]:
    """Every datagram once `count` of them have arrived."""
    deadline = time.monotonic() + 5
    while len(srv.received) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(srv.received) >= count, srv.received
    return list(srv.received)


def check_payload(payload: dict, *, level: int = 6, event: str = "grab") -> None:
    assert payload["version"] == "1.1"
    assert payload["host"]
    assert payload["short_message"] == "Grabbed Chrono Trigger (USA)"
    assert payload["full_message"] == ("Grabbed Chrono Trigger (USA)\nSuper Nintendo\n"
                                       "+50 verified good dump [!]")
    assert payload["level"] == level and payload["_event"] == event
    assert payload["_platform"] == "Super Nintendo"
    assert abs(payload["timestamp"] - time.time()) < 5
    assert "_id" not in payload


def test_http_posts_gelf_json_to_the_gelf_path():
    with CaptureServer() as srv:
        srv.reply("POST", "/gelf", 202, "")
        assert SEND(cfg(srv.url), grab())
        hit = srv.last
    assert hit.method == "POST" and hit.path == "/gelf"
    assert hit.header("Content-Type") == "application/json"
    check_payload(hit.json)


def test_http_keeps_a_path_that_was_given():
    with CaptureServer() as srv:
        srv.reply("POST", "/", 202, "")
        assert SEND(cfg(srv.url + "/graylog/gelf"), grab())
        path = srv.last.path
    assert path == "/graylog/gelf"


def test_udp_sends_one_zlib_compressed_datagram():
    with RawServer("udp") as srv:
        assert SEND(cfg(f"udp://127.0.0.1:{srv.port}"), grab())
        raw = srv.wait()
    assert raw[:1] == b"\x78"                      # a zlib stream
    check_payload(json.loads(zlib.decompress(raw)))


def test_udp_splits_a_large_message_into_gelf_chunks():
    rng = random.Random(7)
    noise = "".join(rng.choice(string.ascii_letters) for _ in range(30_000))
    msg = Message("failure", "Grabbed Chrono Trigger (USA)", body=noise)
    with RawServer("udp") as srv:
        assert SEND(cfg(f"udp://127.0.0.1:{srv.port}"), msg)
        expected = srv.wait()[11]                 # every chunk carries the count
        chunks = wait_for(srv, expected)
    # 30,000 random letters compress to about 21 kB: three chunks of 8,180.
    assert expected == 3
    assert all(len(c) <= gelf.UDP_LIMIT for c in chunks)
    assert {c[:2] for c in chunks} == {b"\x1e\x0f"}
    assert len({c[2:10] for c in chunks}) == 1                  # one message id
    assert sorted(c[10] for c in chunks) == list(range(expected))
    assert {c[11] for c in chunks} == {expected}
    joined = b"".join(c[12:] for c in sorted(chunks, key=lambda c: c[10]))
    payload = json.loads(zlib.decompress(joined))
    assert payload["level"] == 3 and payload["full_message"].endswith(noise)


def test_tcp_sends_json_ending_in_a_null_byte():
    with RawServer("tcp") as srv:
        assert SEND(cfg(f"tcp://127.0.0.1:{srv.port}"), Message("bad-dump", "Imported Mario"))
        raw = srv.wait()
    assert raw.endswith(b"\x00") and raw.count(b"\x00") == 1
    payload = json.loads(raw[:-1])
    assert payload["level"] == 4 and payload["_event"] == "bad-dump"
    assert "_platform" not in payload                         # empty values are left out


def test_a_control_character_never_ends_a_tcp_frame_early():
    with RawServer("tcp") as srv:
        SEND(cfg(f"tcp://127.0.0.1:{srv.port}"), Message("grab", "bad\x00title"))
        raw = srv.wait()
    assert raw.count(b"\x00") == 1 and json.loads(raw[:-1])["short_message"] == "bad\x00title"


def test_addresses_that_do_not_fit_are_refused():
    for bad, words in (("", "address"), ("ftp://graylog:12201", "udp://"),
                       ("graylog:12201", "udp://"),
                       ("udp://graylog:12201/gelf", "only a host and a port"),
                       ("tcp://graylog:99999", "port"), ("udp://:12201", "host name")):
        assert not SEND(cfg(bad), grab()), bad
        assert words in notify._last.reason, (bad, notify._last.reason)


def test_ports_default_to_12201():
    assert gelf._target(cfg("udp://graylog"))[0] == ("udp", "graylog", 12201)
    assert gelf._target(cfg("tcp://graylog:5555"))[0] == ("tcp", "graylog", 5555)


def test_http_errors_carry_the_status():
    with CaptureServer() as srv:
        srv.reply("POST", "/gelf", 400, "bad gelf")
        assert not SEND(cfg(srv.url), grab())
    assert "HTTP 400" in notify._last.reason


def test_a_closed_tcp_port_is_reported_without_raising():
    assert not SEND(cfg("tcp://127.0.0.1:9"), grab())
    assert "refused the connection" in notify._last.reason


def test_the_test_button_over_udp_says_there_is_no_receipt():
    with RawServer("udp") as srv:
        ok, detail = TEST(cfg(f"udp://127.0.0.1:{srv.port}"))
        payload = json.loads(zlib.decompress(srv.wait()))
    assert ok and "no delivery receipt" in detail
    assert payload["_event"] == "test" and payload["short_message"] == "ROMarr test notification"


def test_the_test_button_over_http_confirms_delivery():
    with CaptureServer() as srv:
        srv.reply("POST", "/gelf", 202, "")
        ok, detail = TEST(cfg(srv.url))
    assert ok and "_event:test" in detail


def test_the_test_button_explains_a_bad_address():
    ok, detail = TEST(cfg("graylog:12201"))
    assert not ok and detail.startswith("Start the address with")
