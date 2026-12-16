"""Exercise the actual plugin panel through Capability Directory."""
import os
from urllib.parse import urlsplit

import pytest

from romarr import ui


@pytest.mark.parametrize("recognized", [True, False])
def test_plugin_start_here_from_capability_directory(recognized):
    pw = pytest.importorskip("playwright.sync_api")
    plugin = {"id": "plugin:fixture", "slug": "fixture", "name": "Fixture plugin",
              "action": {"kind": "configure", "label": "Configure"}}
    detail = {"ok": True, "name": plugin["name"], "version": "1", "enabled": recognized,
              "capabilities": ["search", "metadata", "sync"] if recognized else ["<unrecognized>"],
              "fields": [{"key": "api_key", "type": "secret", "required": True, "set": False}] if recognized else []}
    methods = []

    def fixture(route):
        methods.append(route.request.method)
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(content_type="text/html", body=ui.page())
        if path == "/api/platforms":
            return route.fulfill(json=[])
        if path == "/api/v1/capabilities":
            return route.fulfill(json={"items": [plugin]})
        if path == "/api/v1/hub/plugin/detail":
            return route.fulfill(json=detail)
        if path.startswith("/api/"):
            return route.fulfill(json={})
        return route.abort()

    with pw.sync_playwright() as manager:
        executable = os.environ.get("ROMARR_TEST_CHROMIUM")
        if not executable and not os.path.isfile(manager.chromium.executable_path):
            pytest.skip("Chromium is not installed")
        browser = manager.chromium.launch(executable_path=executable)
        page = browser.new_page()
        page.route("**/*", fixture)
        page.goto("http://romarr.test/#capabilities")
        page.get_by_role("button", name="Configure", exact=True).click()
        guide = page.get_by_role("region", name="Start here")
        pw.expect(guide).to_be_visible()
        pw.expect(guide.locator("a")).to_have_count(0)
        if recognized:
            pw.expect(guide).to_contain_text("Fill in 1 required setting")
            pw.expect(guide).to_contain_text("writes metadata; it is not a preview")
            for label, target in (("Go to settings", "#pd-settings"), ("Go to Try it", "#pd-try"),
                                  ("Go to source sync", "#pd-sync-section")):
                guide.get_by_role("button", name=label).click()
                pw.expect(page.locator(target)).to_be_focused()
        else:
            pw.expect(guide).to_contain_text("Select Enable above")
            pw.expect(guide).to_contain_text("No in-app action is known")
            pw.expect(guide.get_by_role("button")).to_have_count(0)
        assert methods and set(methods) == {"GET"}
        browser.close()
