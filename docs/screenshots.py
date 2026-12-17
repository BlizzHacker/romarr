"""Screenshot the live ROMarr UI for the README. Run from the repo root."""
import argparse
import getpass
import time
from urllib.parse import urlsplit

OUT = "docs/img"

PAGES = [
    ("library", "library.png", 2.5),
    ("search", "interactive-search-live.png", 0),   # search run below
    ("lists", "lists.png", 1.5),
    ("collections", "collections.png", 1.5),
    ("stats", "stats.png", 1.5),
    ("tasks", "tasks.png", 1.5),
    ("logs", "logs.png", 3),
]


def _origin(url):
    parsed = urlsplit(url)
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname, port


def _base_url(value):
    """Require authenticated HTTPS except for explicit loopback development."""
    parsed = urlsplit(value)
    if (not parsed.hostname or "\\" in value or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and not
                (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("Use an HTTPS origin or an explicit loopback development origin")
    _origin(value)  # reject an invalid port
    return value.rstrip("/")


def _login(page, base, password):
    # Compare serialized origins and use that spelling for the navigation wait.
    base = page.evaluate("(url) => new URL(url).origin", base)
    expected = _origin(base)
    page.goto(base + "/login")
    if _origin(page.url) != expected:
        raise RuntimeError("Login navigated away from the configured origin")
    page.fill("#password", password)
    page.click("#go")
    page.wait_for_url(base + "/**")
    if _origin(page.url) != expected:
        raise RuntimeError("Login navigated away from the configured origin")
    return base


def main():
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", type=_base_url, help="ROMarr HTTPS origin")
    base = parser.parse_args().base_url
    password = getpass.getpass("ROMarr password: ")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900},
                                device_scale_factor=2)
        base = _login(page, base, password)
        time.sleep(2)

        for name, filename, wait in PAGES:
            page.goto(f"{base}/#{name}")
            page.evaluate(f"go && go('{name}')")
            time.sleep(wait or 1)
            if name == "search":
                page.fill("#s-name", "Super Metroid")
                page.select_option("#s-plat", "snes")
                page.click("#s-go")
                # A real search against live indexers takes a moment.
                page.wait_for_selector("#s-out table", timeout=90000)
                time.sleep(1)
            page.screenshot(path=f"{OUT}/{filename}")
            print("shot", filename)

        browser.close()


if __name__ == "__main__":
    main()
