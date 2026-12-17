"""Real-browser regression coverage for the Library platform selector."""
from urllib.parse import parse_qs, urlsplit

from romarr import ui


def test_library_platform_dropdown_uses_natural_display_label_order(
        managed_chromium):
    platforms = [
        {"platform": "Zeta", "count": 90},
        {"platform": "Atari - 10", "count": 70},
        {"platform": "atari - 7800", "count": 30},
        {"platform": "Atari - 2", "count": 20},
        {"platform": "Atari - 2600", "count": 10},
        {"platform": "Atari - ST", "count": 5},
    ]
    requests = []

    def fixture(route):
        url = urlsplit(route.request.url)
        if url.path == "/":
            return route.fulfill(content_type="text/html", body=ui.page())
        if url.path == "/api/v1/game" and "offset" in url.query:
            platform = parse_qs(url.query).get("platform", [""])[0]
            requests.append(platform)
            return route.fulfill(json={
                "platforms": platforms,
                "selected_platform": platform,
                "grand_total": sum(row["count"] for row in platforms),
                "items": [],
                "total": 0,
            })
        if url.path == "/api/platforms":
            return route.fulfill(json=[])
        if url.path.startswith("/api/"):
            return route.fulfill(json={})
        return route.abort()

    pw, browser = managed_chromium
    page = browser.new_page()
    try:
        page.route("**/*", fixture)
        page.goto("http://romarr.test/#library")
        selector = page.get_by_role("combobox", name="All platforms")
        pw.expect(selector.locator("option")).to_have_text([
            "All platforms", "Atari - 2 (20)", "Atari - 10 (70)",
            "Atari - 2600 (10)", "atari - 7800 (30)", "Atari - ST (5)",
            "Zeta (90)",
        ])
        chips = page.locator(".library-platforms [data-plat]")
        assert chips.evaluate_all("(buttons) => buttons.map(b => b.dataset.plat)") == [
            "", *(row["platform"] for row in platforms),
        ]
        selector.select_option("atari - 7800")
        pw.expect(selector).to_have_value("atari - 7800")
        pw.expect(page.locator('[data-plat="atari - 7800"]')).not_to_have_class(
            "btn ghost")
        assert requests[-1] == "atari - 7800"
        selector.select_option("")
        pw.expect(selector).to_have_value("")
        pw.expect(page.locator('[data-plat=""]')).not_to_have_class("btn ghost")
        assert requests[-1] == ""
    finally:
        page.close()
