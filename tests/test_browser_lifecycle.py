from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from romarr import browser


@pytest.mark.parametrize(
    ("endpoint", "method"),
    [("", "launch"), ("wss://browser.invalid/", "connect"),
     ("https://browser.invalid/", "connect_over_cdp")],
)
def test_status_gives_each_transport_a_bounded_connection_timeout(monkeypatch, endpoint, method):
    events = []

    def connect(*args, **kwargs):
        events.append((args, kwargs))
        return SimpleNamespace(version="1.2.3", close=lambda: events.append("close"))

    driver = SimpleNamespace(chromium=SimpleNamespace(**{method: connect}))
    monkeypatch.setattr(browser, "_playwright", lambda: lambda: nullcontext(driver))
    available, detail = browser.availability(endpoint)
    assert available and detail.endswith("chromium 1.2.3")
    assert events[0][0] == ((endpoint,) if endpoint else ())
    assert events[0][1]["timeout"] == browser.STATUS_CONNECT_MS
    assert events[1:] == ["close"]


def test_failed_navigation_closes_context_first_without_hiding_original_error(tmp_path, monkeypatch):
    events = []

    def navigate(*args, **kwargs):
        events.append("navigate")
        raise TimeoutError("controlled navigation timeout")

    def close_context():
        events.append("context")
        raise RuntimeError("controlled close failure")

    context = SimpleNamespace(new_page=lambda: SimpleNamespace(goto=navigate), close=close_context)
    remote = SimpleNamespace(new_context=lambda **kwargs: context, close=lambda: events.append("browser"))

    def launch(**kwargs):
        assert kwargs["timeout"] == browser.FETCH_CONNECT_MS
        return remote

    driver = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    monkeypatch.setattr(browser, "_playwright", lambda: lambda: nullcontext(driver))
    with pytest.raises(TimeoutError, match="controlled navigation timeout"):
        browser.fetch("https://fixture.invalid/", tmp_path)
    assert events == ["navigate", "context", "browser"]



@pytest.mark.parametrize(
    ("endpoint", "method", "error", "expected"),
    [
        ("wss://localhost/private-path?token=sample-only", "connect",
         TimeoutError, "Playwright WebSocket connection timed out"),
        ("https://example.invalid/private-path?token=sample-only", "connect_over_cdp",
         RuntimeError, "Chromium CDP connection failed"),
    ],
)
def test_remote_connection_errors_hide_endpoint_from_status_and_downloads(
    tmp_path, monkeypatch, endpoint, method, error, expected,
):
    def connect(address, **kwargs):
        assert address == endpoint
        raise error(f"Controlled failure for {address}")

    driver = SimpleNamespace(chromium=SimpleNamespace(**{method: connect}))
    monkeypatch.setattr(browser, "_playwright", lambda: lambda: nullcontext(driver))

    ok, status = browser.availability(endpoint)
    assert not ok and expected in status
    assert "private-path" not in status and "sample-only" not in status
    with pytest.raises(browser.Unavailable, match=expected) as raised:
        browser.fetch("https://fixture.invalid/", tmp_path, endpoint=endpoint)
    assert "private-path" not in str(raised.value)
    assert "sample-only" not in str(raised.value)
    assert raised.value.__suppress_context__
