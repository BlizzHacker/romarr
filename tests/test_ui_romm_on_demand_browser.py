"""Browser contract for the local On-Demand and Argosy action placement."""
import os
from urllib.parse import parse_qs, urlsplit

import pytest

from romarr import ui


@pytest.mark.parametrize(("scheme", "eligible", "companion"), [
    ("http", False, "enabled"),
    ("https", False, None),
    ("https", False, "installed"),
    ("https", True, "enabled"),
])
def test_game_local_on_demand_action_beside_argosy(scheme, eligible, companion):
    pw = pytest.importorskip("playwright.sync_api")
    requests = []
    discovery = []

    def fixture(route):
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if path == "/":
            return route.fulfill(content_type="text/html", body=ui.page())
        if path == "/api/platforms":
            return route.fulfill(json=[])
        if path == "/api/v1/ecosystem":
            return route.fulfill(json={"categories": {"Companions": [
                {"name": "Argosy Launcher", "repo": "https://example.test/argosy", "blurb": "Android companion"}]}})
        if path == "/api/v1/hub/host-companion":
            discovery.append(route.request.method)
            if companion is None:
                return route.fulfill(status=404, json={})
            return route.fulfill(json={"adapter_id": "romm-on-demand", "status": companion})
        if path == "/api/v1/game/detail":
            return route.fulfill(json={"title": "Fixture", "item": {"id": "17"}, "library_id": "owned-romm",
                                       "in_library": True, "romm_url": "https://example.test/rom/17"})
        if path == "/api/v1/systems/romm-on-demand":
            method = route.request.method
            requests.append(method)
            if method == "POST":
                assert route.request.post_data_json == {"game_id": "17", "library_id": "owned-romm"}
                assert route.request.headers["x-romarr-request"] == "1"
                return route.fulfill(status=202, json={"job_id": "fixture-job"})
            query = parse_qs(parsed.query)
            assert query["game_id"] == ["17"] and query["library_id"] == ["owned-romm"]
            if "job_id" in query:
                assert query["job_id"] == ["fixture-job"]
                return route.fulfill(json={"state": "finished"})
            return route.fulfill(status=200 if eligible else 404, json={"state": "idle"})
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
        game_route = f"{scheme}://127.0.0.1:18443/#game/snes/17"
        if scheme == "https":
            with page.expect_response("**/api/v1/systems/romm-on-demand?*") as availability:
                page.goto(game_route)
            assert availability.value.status == (200 if eligible else 404)
        else:
            page.goto(game_route)
        argosy = page.get_by_role("button", name="Argosy Launcher setup")
        pw.expect(argosy).to_be_visible()
        action = page.get_by_role("button", name="On-Demand: Download & Play")
        if eligible:
            pw.expect(action).to_be_visible()
            pw.expect(action).to_have_count(1)
            assert argosy.evaluate("(b) => b.parentElement.querySelector('#game-romm-demand button') !== null")
            action.click()
            pw.expect(page.get_by_role("status").filter(has_text="Local game closed.")).to_be_visible()
            assert requests == ["GET", "POST", "GET"]
        elif scheme == "https":
            pw.expect(action).to_be_hidden()
            assert requests == ["GET"]
        else:
            pw.expect(action).to_be_hidden()
            assert requests == []

        page.evaluate("location.hash = 'ecosystem'")
        pw.expect(page.get_by_role("heading", name="Argosy Launcher")).to_be_visible()
        navigation = page.get_by_role("button", name="Find a game for local On-Demand")
        assert discovery == (["GET"] if scheme == "https" else [])
        if scheme == "https" and companion == "enabled":
            pw.expect(navigation).to_be_visible()
            assert navigation.evaluate("(b) => b.closest('.pcard').querySelector('h4').textContent === 'Argosy Launcher'")
            navigation.click()
            assert page.evaluate("location.hash") == "#library"
        else:
            pw.expect(navigation).to_have_count(0)
        browser.close()
