"""Validate the developer screenshot helper without connecting to any host."""
from pathlib import Path
import runpy
from unittest.mock import Mock

import pytest

helper = runpy.run_path(str(Path(__file__).resolve().parents[1] / "docs/screenshots.py"))
base_url = helper["_base_url"]
login = helper["_login"]


@pytest.mark.parametrize("url", ["https://romarr.example", "https://romarr.example:7878/",
                                 "http://localhost:7878", "http://127.0.0.1:7878",
                                 "http://[::1]:7878"])
def test_screenshot_helper_accepts_secure_or_loopback_origin(url):
    assert base_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://192.0.2.1:7878", "http://romarr.example",
                                 "https://user:password@romarr.example", "https://example/path",
                                 "https://example?query", "https://example#fragment",
                                 "https://example:bad", r"https://example\path"])
def test_screenshot_helper_refuses_insecure_or_ambiguous_origin(url):
    with pytest.raises(ValueError):
        base_url(url)



def test_screenshot_helper_uses_the_browser_serialized_origin():
    raw = "https://bücher.example:443"
    canonical = "https://xn--bcher-kva.example"
    page = Mock(url=canonical + "/login")
    page.evaluate.return_value = canonical

    assert login(page, base_url(raw), "test-password") == canonical

    page.evaluate.assert_called_once_with("(url) => new URL(url).origin", raw)
    page.goto.assert_called_once_with(canonical + "/login")
    page.fill.assert_called_once_with("#password", "test-password")
    page.wait_for_url.assert_called_once_with(canonical + "/**")


@pytest.mark.parametrize("redirect", [
    "http://xn--bcher-kva.example/login",
    "https://example.invalid/login",
    "https://xn--bcher-kva.example:0/login",
    "https://xn--bcher-kva.example:8443/login",
])
def test_screenshot_helper_refuses_to_send_a_password_after_an_origin_change(redirect):
    page = Mock(url=redirect)
    page.evaluate.return_value = "https://xn--bcher-kva.example"

    with pytest.raises(RuntimeError, match="away from the configured origin"):
        login(page, "https://bücher.example", "test-password")

    page.fill.assert_not_called()
