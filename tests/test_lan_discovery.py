"""Exercise the Bonjour registration contract without joining real multicast."""

from ipaddress import IPv4Address
from types import SimpleNamespace

import pytest

from romarr import app, lan_discovery

ENV = {"ROMARR_MDNS": "1", "ROMARR_MDNS_ADDRESS": "192.168.77.3"}
LISTENER = ("0.0.0.0", 38681)


class Probe:
    """Record provider calls, substituting for the socket-owning Zeroconf class."""

    def __init__(self, events, kwargs, *, fail=False):
        self.events = events
        self.fail = fail
        events.append(("constructor", kwargs))

    def register_service(self, info, **kwargs):
        self.events.append(("register", info, kwargs))
        if self.fail:
            raise OSError("provider-detail-not-to-be-shown")

    def unregister_service(self, info):
        self.events.append(("unregister", info))

    def close(self):
        self.events.append(("close",))


def replace_provider(monkeypatch, *, fail=False, real_info=None):
    """Swap in the test-only provider; no live sockets are created."""
    events = []

    def info(*args, **kwargs):
        if real_info is not None:
            return real_info(*args, **kwargs)
        result = (args, kwargs)
        events.append(("info", result))
        return result

    monkeypatch.setattr(lan_discovery, "_backend", lambda: (
        lambda **kwargs: Probe(events, kwargs, fail=fail), info, "ipv4"))
    return events


def test_default_is_off_and_does_not_import_provider(monkeypatch):
    """Missing enable flag has no multicast side effect."""
    events = replace_provider(monkeypatch)
    assert lan_discovery.advertise({}, LISTENER, scheme="http", authenticated=True) is None
    assert lan_discovery.advertise({**ENV, "ROMARR_MDNS": "0"}, LISTENER,
                                   scheme="http", authenticated=True) is None
    assert events == []


@pytest.mark.parametrize("address", ["", "romarr.example.com", "127.0.0.1",
                                     "::1", "100.64.0.1", "8.8.8.8", "224.0.0.251", "169.254.1.2"])
def test_does_not_advertise_other_address_scopes(monkeypatch, address):
    """Only an explicitly configured private IPv4 interface can be shared."""
    events = replace_provider(monkeypatch)
    assert lan_discovery.advertise({**ENV, "ROMARR_MDNS_ADDRESS": address}, LISTENER,
                                   scheme="http", authenticated=True) is None
    assert events == []


@pytest.mark.parametrize("listener,scheme,authenticated,tls_requested", [
    (("127.0.0.1", 6868), "http", True, False),
    (("192.168.77.29", 6868), "http", True, False),
    (("0.0.0.0", 0), "http", True, False),
    (LISTENER, "http", False, False),
    (LISTENER, "http", True, True),
    (LISTENER, "ftp", True, False),
])
def test_rejects_unreachable_unauthenticated_or_downgraded_listener(
        monkeypatch, listener, scheme, authenticated, tls_requested):
    """An invalid listener never imports or activates the multicast provider."""
    events = replace_provider(monkeypatch)
    assert lan_discovery.advertise(ENV, listener, scheme=scheme, authenticated=authenticated,
                                   tls_requested=tls_requested) is None
    assert events == []


def test_private_discovery_record_contains_no_secrets(monkeypatch):
    """The wire record announces exactly one IPv4 listener, then withdraws."""
    events = replace_provider(monkeypatch)
    env = {**ENV, "ROMARR_PASSWORD": "fake-password", "ROMARR_API_KEY": "fake-key",
           "ROMM_API_KEY": "private-romm", "HOSTNAME": "private-hostname",
           "ROMARR_DATA": "/private/library"}
    service = lan_discovery.advertise(env, LISTENER, scheme="https", authenticated=True,
                                      tls_requested=True)
    assert service is not None
    args, definition = events[0][1]
    assert args == (lan_discovery.SERVICE_TYPE, "ROMarr-c0a84d03-38681._romarr._tcp.local.")
    assert definition == {
        "addresses": [IPv4Address(ENV["ROMARR_MDNS_ADDRESS"]).packed],
        "port": 38681,
        "properties": {"scheme": "https", "path": "/"},
        "server": "romarr-c0a84d03.local.",
        "host_ttl": 120,
        "other_ttl": 120,
    }
    assert events[1] == ("constructor", {"interfaces": ["192.168.77.3"], "ip_version": "ipv4"})
    assert events[2] == ("register", service.info, {"ttl": 120, "allow_name_change": True})
    service.close()
    service.close()
    assert events[-2:] == [("unregister", service.info), ("close",)]


def test_provider_failure_does_not_interrupt_application(monkeypatch, caplog):
    """Missing dependencies or multicast bind errors do not affect ROMarr HTTP."""
    events = replace_provider(monkeypatch, fail=True)
    assert lan_discovery.advertise(ENV, LISTENER, scheme="http", authenticated=True) is None
    assert events[-1] == ("close",)
    assert "provider-detail-not-to-be-shown" not in caplog.text

    def not_installed():
        raise ImportError

    monkeypatch.setattr(lan_discovery, "_backend", not_installed)
    assert lan_discovery.advertise(ENV, LISTENER, scheme="http", authenticated=True) is None
    assert "requirements-mdns.txt" in caplog.text


def test_server_binds_first_and_withdraws_before_server_close(monkeypatch):
    """Exercise the production entry point's lifecycle without HTTP/mDNS sockets."""
    events = []
    service = SimpleNamespace(
        store=SimpleNamespace(recover_seerr_dispatches=lambda: None, close=lambda: None),
        load_dats_in_background=lambda: False, auth=SimpleNamespace(enabled=True),
        claimed=True, library="/fixture",
        discord_bot=SimpleNamespace(start=lambda: events.append("bot_start"),
                                    stop=lambda: events.append("bot_stop")),
    )

    class FakeHTTP:
        def __init__(self, target, handler):
            events.append(("bind", target, handler))
            # The OS chose the live port, independently of the requested port.
            self.server_address = LISTENER

        def serve_forever(self):
            events.append("serve")

        def server_close(self):
            events.append("http_close")

    def advertise(env, listener, **kwargs):
        events.append(("advertise", env, listener, kwargs))
        return SimpleNamespace(close=lambda: events.append("withdraw"))

    monkeypatch.setattr(app, "ROMarr", lambda *_args, **_kwargs: service)
    monkeypatch.setattr(app, "make_handler", lambda _service: "handler")
    monkeypatch.setattr(app, "ThreadingHTTPServer", FakeHTTP)
    monkeypatch.setattr(lan_discovery, "advertise", advertise)
    monkeypatch.setattr("signal.signal", lambda *_: None)
    env = {**ENV, "ROMARR_HOST": "0.0.0.0"}
    app.serve(0, env)
    assert events == [
        ("bind", ("0.0.0.0", 0), "handler"),
        ("advertise", env, LISTENER, {"scheme": "http", "authenticated": True, "tls_requested": False}),
        "bot_start", "serve", "withdraw", "bot_stop", "http_close",
    ]


def test_real_optional_provider_serializes_the_record_without_sockets(monkeypatch):
    """Validate the real library's TXT and name encoding, not its network layer."""
    zeroconf = pytest.importorskip("zeroconf")
    events = replace_provider(monkeypatch, real_info=zeroconf.ServiceInfo)
    service = lan_discovery.advertise(ENV, LISTENER, scheme="https", authenticated=True)
    assert service is not None
    assert service.info.parsed_addresses() == [ENV["ROMARR_MDNS_ADDRESS"]]
    assert service.info.properties == {b"scheme": b"https", b"path": b"/"}
    assert service.info.port == LISTENER[1]
    assert events[0] == ("constructor", {"interfaces": [ENV["ROMARR_MDNS_ADDRESS"]], "ip_version": "ipv4"})
    service.close()
