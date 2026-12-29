"""Exercise the Conversion page and its HTTP routes against synthetic discs."""

from __future__ import annotations

import threading
from http.server import ThreadingHTTPServer

import pytest

from format_support import FakeService, make_cue_set, write
from romarr import conversion_api
from romarr.app import ROMarr, make_handler
from test_auth_http import get
from test_raw_cd_trial import raw_data_cd


@pytest.fixture
def conversion_server(tmp_path, monkeypatch):
    """Serve the real ROMarr UI and API; only the conversion engine is fake."""
    library = tmp_path / "library"
    source = library / "psx"
    source.mkdir(parents=True)
    ready, release = threading.Event(), threading.Event()

    def pause_conversion(_source, _output):
        ready.set()
        release.wait(10)

    fake = FakeService(on_create=pause_conversion)
    monkeypatch.setattr(conversion_api, "_client", lambda _service: fake)
    app = ROMarr({"ROMARR_DATA": str(tmp_path / "data" / "romarr.json"),
                  "LIBRARY_PATH": str(library), "ROMARR_API_KEY": "fixture-key"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    server_thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", source, ready, release
    finally:
        release.set()
        httpd.shutdown()
        httpd.server_close()
        server_thread.join(timeout=3)


def test_conversion_page_and_auth_routes(conversion_server):
    """The nav and renderer ship together, and the routes require auth."""
    base, source, _, _ = conversion_server
    code, _, headers = get(base + "/api/v1/login", method="POST",
                           body={"apikey": "fixture-key"})
    assert code == 200
    code, body, _ = get(base + "/", cookie=headers["Set-Cookie"].split(";")[0])
    assert code == 200
    assert b'href="#conversion"' in body
    assert b'RENDER.conversion=' in body
    assert b'id="fp-form"' in body
    for method, path, payload in [
        ("GET", "formats", None), ("GET", "runs", None),
        ("POST", "preview", {"directory": str(source)}),
        ("POST", "run", {"directory": str(source), "dry_run": False}),
        ("POST", "cleanup", {"run_id": "fixture", "authorize": True}),
    ]:
        assert get(base + "/api/v1/conversion/" + path,
                   method=method, body=payload)[0] == 401


@pytest.fixture
def conversion_page(conversion_server):
    """An authenticated browser using only the fixture's loopback server."""
    playwright = pytest.importorskip("playwright.sync_api")
    base, _, _, _ = conversion_server
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except playwright.Error as exc:
            if "Executable doesn't exist" not in str(exc):
                raise
            pytest.skip("Chromium is not installed for the Playwright browser test")
        try:
            ctx = browser.new_context()
            ctx.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith(base + "/") else route.abort())
            login = ctx.request.post(base + "/api/v1/login", data={"apikey": "fixture-key"})
            assert login.ok
            page = ctx.new_page()
            page.set_default_timeout(7000)
            actions = []
            page.on("request", lambda req: actions.append((req.url.rsplit("/", 1)[1], req.post_data_json))
                    if req.method == "POST" and "/api/v1/conversion/" in req.url else None)
            page.goto(base + "/#conversion")
            playwright.expect(page.get_by_role("heading", name="Plan a conversion")).to_be_visible()
            yield playwright, page, actions
        finally:
            browser.close()


def _preview_psx(page, source):
    """Run the real Conversion preview for the DuckStation CHD target."""
    page.get_by_label("Source folder").fill(str(source))
    page.get_by_label("Platform", exact=True).select_option("psx")
    page.get_by_label("Player", exact=True).select_option("duckstation")
    page.get_by_label("Target format").select_option("chd-cd")
    page.get_by_role("button", name="Preview conversion").click()


def test_ps1_conversion_preview_run_history_and_confirmed_cleanup(conversion_server, conversion_page):
    """Drive the shipped UI. Never touch media outside the test's temp folder."""
    _, source, ready, release = conversion_server
    playwright, page, actions = conversion_page
    first = make_cue_set(source, "Alpha")
    second = make_cue_set(source, "Beta")
    raw = write(source / "Raw.bin", raw_data_cd())
    _preview_psx(page, source)
    run = page.get_by_role("button", name="Run selected conversions")
    playwright.expect(run).to_be_disabled()
    assert first.exists() and second.exists() and not list(source.glob("*.chd"))
    page.get_by_role("button", name="Select all ready").click()
    playwright.expect(page.get_by_role("checkbox", name=f"Select {raw}")).not_to_be_checked()
    run.click()
    assert ready.wait(5)
    playwright.expect(page.get_by_text("Conversion request in progress.", exact=False)).to_be_visible()
    assert not list(source.glob("*.chd"))
    page.evaluate("location.hash = 'history'")
    playwright.expect(page.get_by_role("heading", name="Run history")).to_have_count(0)
    page.evaluate("location.hash = 'conversion'")
    playwright.expect(page.get_by_text("Conversion request in progress.", exact=False)).to_be_visible()
    playwright.expect(page.get_by_role("button", name="Preview conversion")).to_be_disabled()
    release.set()

    playwright.expect(page.get_by_text("Run finished: 2 verified.", exact=False)).to_be_visible()
    assert first.exists() and second.exists() and len(list(source.glob("*.chd"))) == 2
    cleanup = page.get_by_role("button", name="Remove selected originals")
    playwright.expect(cleanup).to_be_disabled()
    page.get_by_role("checkbox", name=f"Select originals for {first}").check()
    page.once("dialog", lambda dialog: dialog.dismiss())
    cleanup.click()
    assert first.exists() and second.exists()
    assert [name for name, _ in actions] == ["preview", "run"]

    page.once("dialog", lambda dialog: dialog.accept())
    cleanup.click()
    playwright.expect(page.get_by_text("Cleanup result: 1 removed.", exact=False)).to_be_visible()
    assert not first.exists()
    assert second.exists()
    assert len(list(source.glob("*.chd"))) == 2
    assert actions[-1][0] == "cleanup"
    assert actions[-1][1]["only"] == [str(first)]
    assert actions[-1][1]["authorize"] is True
    assert actions[1][1]["dry_run"] is False
    assert str(raw) not in actions[1][1]["only"] and raw.exists()
    page.reload()
    page.get_by_label("Recorded run").select_option(actions[-1][1]["run_id"])
    playwright.expect(page.get_by_text("Originals already cleaned up")).to_be_visible()


def test_raw_cd_trial_needs_confirmation_and_cannot_clean_up(conversion_server, conversion_page):
    """The real page requires an individual raw trial decision and retains it."""
    _, source, _, release = conversion_server
    playwright, page, actions = conversion_page
    first = write(source / "Alpha.img", raw_data_cd())
    second = write(source / "Beta.bin", raw_data_cd())
    release.set()
    _preview_psx(page, source)
    run = page.get_by_role("button", name="Run selected conversions")
    boxes = [page.get_by_role("checkbox", name=f"Select {path}") for path in (first, second)]
    for box in boxes:
        box.check()
    messages = []

    def decline_second(dialog):
        messages.append(dialog.message)
        if len(messages) == 1:
            dialog.accept()
        else:
            dialog.dismiss()

    page.on("dialog", decline_second)
    run.click()
    page.remove_listener("dialog", decline_second)
    assert len(messages) == 2
    assert str(first) in messages[0] and str(second) in messages[1]
    assert [name for name, _ in actions] == ["preview"]
    assert first.exists() and second.exists() and not list(source.glob("*.chd"))
    for box in boxes:
        playwright.expect(box).to_be_checked()
    playwright.expect(run).to_be_enabled()
    messages.clear()

    def accept_each(dialog):
        messages.append(dialog.message)
        dialog.accept()

    page.on("dialog", accept_each)
    run.click()
    page.remove_listener("dialog", accept_each)
    assert len(messages) == 2
    assert str(first) in messages[0] and str(second) in messages[1]
    playwright.expect(page.get_by_text("Run finished: 2 unverified.", exact=False)).to_be_visible()
    playwright.expect(page.get_by_text("cleanup must retain the image", exact=False)).to_have_count(2)
    assert [name for name, _ in actions] == ["preview", "run"]
    assert actions[1][1]["only"] == [str(first), str(second)]
    assert first.exists() and second.exists()
    assert {path.name for path in source.glob("*.chd")} == {"Alpha.chd", "Beta.chd"}
    playwright.expect(page.get_by_role("button", name="Remove selected originals")).to_have_count(0)
