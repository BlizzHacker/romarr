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


@pytest.mark.parametrize("endpoint,method", [("", "launch"), ("wss://browser.invalid/", "connect"),
                                              ("https://browser.invalid/", "connect_over_cdp")])
def test_failed_navigation_preserves_baseline_cleanup(tmp_path, monkeypatch, endpoint, method):
    events = []

    def navigate(*args, **kwargs):
        events.append("navigate")
        raise TimeoutError("controlled navigation timeout")

    def close_context():
        events.append("context")
        raise RuntimeError("controlled close failure")

    context = SimpleNamespace(new_page=lambda: SimpleNamespace(goto=navigate), close=close_context)
    remote = SimpleNamespace(new_context=lambda **kwargs: context, close=lambda: events.append("browser"))

    def launch(*args, **kwargs):
        assert kwargs["timeout"] == browser.FETCH_CONNECT_MS
        return remote

    driver = SimpleNamespace(chromium=SimpleNamespace(**{method: launch}))
    monkeypatch.setattr(browser, "_playwright", lambda: lambda: nullcontext(driver))
    with pytest.raises(TimeoutError, match="controlled navigation timeout"):
        browser.fetch("https://fixture.invalid/", tmp_path, endpoint=endpoint)
    assert events == ["navigate", "browser"]


def test_success_keeps_baseline_context_then_browser_close(tmp_path, monkeypatch):
    events = []
    result = tmp_path / "synthetic.zip"
    page = SimpleNamespace(
        goto=lambda *a, **k: None,
        expect_download=lambda **k: nullcontext(SimpleNamespace(value=object())),
    )
    context = SimpleNamespace(new_page=lambda: page, close=lambda: events.append("context"))
    remote = SimpleNamespace(new_context=lambda **k: context, close=lambda: events.append("browser"))
    driver = SimpleNamespace(chromium=SimpleNamespace(connect=lambda *a, **k: remote))
    monkeypatch.setattr(browser, "_playwright", lambda: lambda: nullcontext(driver))
    monkeypatch.setattr(browser, "_refuse_if_challenged", lambda *a: None)
    monkeypatch.setattr(browser, "_click_target", lambda *a: SimpleNamespace(click=lambda: None))

    def keep(*args):
        events.append("keep")
        return result

    monkeypatch.setattr(browser, "_keep", keep)
    assert browser.fetch("https://fixture.invalid/", tmp_path,
                         endpoint="wss://browser.invalid/") == result
    assert events == ["keep", "context", "browser"]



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


@pytest.mark.parametrize(
    ("scheme", "message", "outcome"),
    [
        ("wss", "Timeout 10000ms exceeded", "connection timed out"),
        ("wss", "Timeout 10000ms exceeded: private-path?token=sample-only", "connection failed"),
        ("wss", "Timeout 30000ms exceeded", "connection failed"),
        ("https", "Timeout 10000ms exceeded", "connection failed"),
    ],
)
def test_plain_playwright_timeout_only_matches_exact_websocket_form(scheme, message, outcome):
    error_type = type("Error", (Exception,), {"__module__": "playwright._impl._errors"})

    def connect(address, *, timeout):
        assert timeout == browser.STATUS_CONNECT_MS
        raise error_type(message)

    driver = SimpleNamespace(chromium=SimpleNamespace(connect=connect, connect_over_cdp=connect))
    with pytest.raises(browser.Unavailable, match=outcome) as raised:
        browser._open(driver, f"{scheme}://fixture.invalid/private-path?token=sample-only",
                      timeout_ms=browser.STATUS_CONNECT_MS)
    assert all(word not in str(raised.value) for word in ("private-path", "sample-only"))
    assert raised.value.__suppress_context__
