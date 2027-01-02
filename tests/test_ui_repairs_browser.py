"""Exercise the Repairs page and the RetroAchievements compatibility switch in a browser."""
import json
from urllib.parse import urlsplit

import pytest

from romarr import repairs, ui

CASE = {
    "key": "snes:case", "title": "Final Fantasy Tactics Advance", "platform": "gba", "search_platform": "gba",
    "state": "open",
    "current_file": "/romm/library/roms/gba/Final Fantasy Tactics Advance (USA, Australia) (Rev 1).gba",
    "current_name": "Final Fantasy Tactics Advance (USA, Australia) (Rev 1).gba",
    "current_hash": "0123456789abcdef0123456789abcdef", "sources": ["romarr"], "history": [],
    "candidates": [{"name": "Final Fantasy Tactics Advance (Europe) (En,Fr,De,Es,It).gba",
                    "hash": "fedcba9876543210fedcba9876543210", "english": "explicit",
                    "patch_url": "", "bases": []}],
}


def _serve(page, *, enabled=True, cases=(CASE,), config=None, posts=None):
    state = {"cases": [dict(c) for c in cases], "config": dict(config or {})}

    def fixture(route):
        request, path = route.request, urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(content_type="text/html", body=ui.page(retroachievements=enabled))
        if path == "/api/platforms":
            return route.fulfill(json=[])
        if path == "/api/v1/repairs":
            # Each case's steps, as the server reads them from its History.
            shown = [{**c, "progress": c.get("progress") or repairs.progress(c.get("history", []), state=c["state"])}
                     for c in state["cases"]]
            body = ({"enabled": False, "cases": []} if not enabled else
                    {"enabled": True, "cases": shown, "retroachievements": "available",
                     "summary": {"files": 1}, "handoff": {}, "library_reading": state.get("reading", False)})
            return route.fulfill(json=body)
        if path == "/api/v1/repairs/repair" and request.method == "POST":
            if posts is not None:
                posts.append(json.loads(request.post_data))
            state["cases"] = [{**c, "state": "requested",
                               "history": [{"kind": "wanted", "at": "2026-12-28T12:00:00Z", "detail": ""}]}
                              for c in state["cases"]]
            return route.fulfill(json={"ok": True, "message": "Searching for the release."})
        if path == "/api/v1/config":
            if request.method == "PUT":
                state["config"].update(json.loads(request.post_data))
            return route.fulfill(json=state["config"])
        if path.startswith("/api/"):
            return route.fulfill(json={})
        return route.abort()

    page.route("**/*", fixture)
    return state


@pytest.mark.parametrize("width,height", [(1280, 800), (390, 844), (844, 390), (320, 640)])
def test_repairs_page_fits_and_keeps_its_actions(managed_chromium, width, height):
    pw, browser = managed_chromium
    page = browser.new_page(viewport={"width": width, "height": height})
    _serve(page)
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card).to_have_count(1)
    card.get_by_text("Import a Staged File Instead", exact=True).click()
    for name in ("Repair With This Release", "Import the Staged File"):
        button = card.get_by_role("button", name=name, exact=True)
        pw.expect(button).to_be_visible()
        box = button.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1, (name, width, box)
    steps = card.locator(".repair-step button")
    pw.expect(steps).to_have_count(5)
    for i in range(5):
        box = steps.nth(i).bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1, (i, width, box)
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 1, f"the page scrolls sideways by {overflow}px at {width}px"


def test_a_repair_finishes_without_a_reload(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    posts = []
    state = _serve(page, posts=posts)
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    card.get_by_role("button", name="Repair With This Release", exact=True).click()
    pw.expect(card.locator(".repair-step.is-active")).to_contain_text("Find")
    assert posts == [{"key": "snes:case", "hash": "fedcba9876543210fedcba9876543210"}]
    page.clock.run_for(8_500)
    pw.expect(card.locator(".repair-status")).to_contain_text("Find")
    pw.expect(card.locator(".repair-state")).to_have_text("In Progress")
    state["cases"] = []  # the replacement landed: the case is gone from the list
    page.clock.run_for(8_500)
    pw.expect(card.locator(".repair-status")).to_contain_text("Repaired.")
    pw.expect(card.get_by_role("button", name="Repair With This Release", exact=True)).to_be_disabled()
    page.clock.run_for(8_500)
    pw.expect(card).to_have_count(0)


def test_a_case_missing_from_an_incomplete_answer_is_not_called_repaired(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    card.get_by_role("button", name="Repair With This Release", exact=True).click()
    pw.expect(card.locator(".repair-step.is-active")).to_contain_text("Find")
    state["cases"], state["reading"] = [], True  # the library is being read again
    page.clock.run_for(8_500)
    page.clock.run_for(8_500)
    pw.expect(card.locator(".repair-status")).not_to_contain_text("Repaired.")
    pw.expect(card.get_by_role("button", name="Repair With This Release", exact=True)).to_be_enabled()
    state["reading"] = False
    page.clock.run_for(8_500)
    pw.expect(card.locator(".repair-status")).to_contain_text("Repaired.")


def test_returning_to_repairs_keeps_watching_a_running_repair(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    page.locator(".repair-case").get_by_role("button", name="Repair With This Release", exact=True).click()
    pw.expect(page.locator(".repair-step.is-active")).to_contain_text("Find")
    page.evaluate("location.hash='#calendar'")
    page.clock.run_for(1_000)
    page.evaluate("location.hash='#repairs'")
    card = page.locator(".repair-case")
    pw.expect(card.locator(".repair-state")).to_have_count(1)
    state["cases"] = []  # the repair lands while the user is back on the page
    page.clock.run_for(8_500)
    pw.expect(card.locator(".repair-status")).to_contain_text("Repaired.")


def test_with_the_switch_off_repairs_says_how_to_turn_it_on(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, enabled=False)
    page.goto("http://romarr.test/#repairs")
    pw.expect(page.locator("#page")).to_contain_text("Turn on RetroAchievements compatibility")
    pw.expect(page.get_by_role("link", name="Settings → Media Management")).to_be_visible()
    # The sidebar's groups can be collapsed, so check the link's own hidden flag.
    pw.expect(page.locator("#nav-repairs")).to_have_js_property("hidden", True)


def test_turning_the_switch_on_shows_repairs_in_the_sidebar(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, enabled=False, config={"retroachievements_compatibility": False})
    page.goto("http://romarr.test/#media")
    switch = page.get_by_label("RetroAchievements compatibility", exact=True)
    pw.expect(switch).not_to_be_checked()
    pw.expect(page.locator("#nav-repairs")).to_have_js_property("hidden", True)
    page.locator("details.ra-criteria > summary", has_text="Release Preferences").click()
    switch.check()
    page.locator("#s-save").click()
    pw.expect(page.locator("#nav-repairs")).to_have_js_property("hidden", False)


def test_a_late_release_lookup_does_not_replace_a_newer_one(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()

    def fixture(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(content_type="text/html", body=ui.page(retroachievements=True))
        if path == "/api/v1/retroachievements/releases":
            game = dict(p.split("=") for p in urlsplit(route.request.url).query.split("&"))["game"]
            name = {"1": "Old Platform Game (USA)", "2": "New Platform Game (USA)"}[game]
            return route.fulfill(json={"status": "available", "game_id": int(game), "title": name,
                                       "releases": [{"name": name, "hash": game * 32, "english": "explicit",
                                                     "patch_url": ""}]})
        if path.startswith("/api/"):
            return route.fulfill(json={})
        return route.abort()

    page.route("**/*", fixture)
    page.goto("http://romarr.test/#calendar")
    names = page.evaluate("""async () => {
      const box = document.createElement('div'), input = document.createElement('input');
      document.body.append(box, input);
      let release;
      const slow = new Promise(r => { release = r; });
      const first = raChooseRelease(box, input, 'snes', () => slow);
      await raChooseRelease(box, input, 'gba',
        async () => ({status: 'available', games: [{game_id: 2, title: 'New'}]}));
      release({status: 'available', games: [{game_id: 1, title: 'Old'}]});
      await first;
      await new Promise(r => setTimeout(r, 50));
      return [...box.querySelectorAll('option')].map(o => o.textContent);
    }""")
    assert any("New Platform Game" in n for n in names) and not any("Old Platform" in n for n in names), names


def test_a_platform_change_drops_a_picked_hash_even_mid_lookup(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()

    def fixture(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(content_type="text/html", body=ui.page(retroachievements=True))
        if path == "/api/v1/retroachievements/releases":
            return route.fulfill(json={"status": "available", "game_id": 1, "title": "Game",
                                       "releases": [{"name": "Game (USA)", "hash": "1" * 32,
                                                     "english": "explicit", "patch_url": ""}]})
        if path.startswith("/api/"):
            return route.fulfill(json={})
        return route.abort()

    page.route("**/*", fixture)
    page.goto("http://romarr.test/#calendar")
    left = page.evaluate("""async () => {
      const box = document.createElement('div'), input = document.createElement('input');
      document.body.append(box, input);
      await raChooseRelease(box, input, 'snes',
        async () => ({status: 'available', games: [{game_id: 1, title: 'Game'}]}));
      const pick = box.querySelector('select');
      pick.value = '1'.repeat(32);
      pick.onchange();
      const picked = input.value;
      raChooseRelease(box, input, 'snes', () => new Promise(() => {}));  // a lookup still running
      raForget(box, input);
      const cleared = input.value;
      const typed = document.createElement('input');
      typed.value = 'f'.repeat(32);
      raForget(document.createElement('div'), typed);
      // Picked, then edited by hand, even back to the same hash: the user's own now.
      const edited = [];
      for (const value of ['e'.repeat(32), '1'.repeat(32)]) {
        await raChooseRelease(box, input, 'snes',
          async () => ({status: 'available', games: [{game_id: 1, title: 'Game'}]}));
        const again = box.querySelector('select');
        again.value = '1'.repeat(32);
        again.onchange();
        input.value = value;
        input.dispatchEvent(new Event('input'));
        raForget(box, input);
        edited.push(input.value);
      }
      return [picked, cleared, typed.value, ...edited];
    }""")
    assert left[:3] == ["1" * 32, "", "f" * 32], left
    assert left[3:] == ["e" * 32, "1" * 32], "a hash edited by hand survives a platform change"


def test_show_releases_opens_interactive_search_for_the_case(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page)
    page.route("**/api/platforms", lambda route: route.fulfill(json=[{"slug": "gba", "name": "Game Boy Advance"}]))
    searched = []
    page.on("request", lambda r: searched.append(r.url) if "/api/v1/release?" in r.url else None)
    page.goto("http://romarr.test/#repairs")
    page.locator(".repair-case").get_by_role("button", name="Show Releases", exact=True).click()
    pw.expect(page.locator("#s-name")).to_have_value("Final Fantasy Tactics Advance")
    pw.expect(page.locator("#s-plat")).to_have_value("gba")
    page.wait_for_timeout(300)
    assert any("game=Final+Fantasy+Tactics+Advance" in u or "game=Final%20Fantasy%20Tactics%20Advance" in u
               for u in searched), searched


def test_show_releases_is_offered_when_criteria_hide_every_release(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, cases=({**CASE, "candidates": [], "hidden": 3},))
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card.get_by_role("button", name="Show Releases", exact=True)).to_be_visible()
    pw.expect(card.get_by_role("button", name="Repair With This Release", exact=True)).to_have_count(0)


def _search_page(page, platforms):
    page.route("**/api/platforms", lambda route: route.fulfill(json=platforms))
    searched = []
    page.on("request", lambda r: searched.append(r.url) if "/api/v1/release?" in r.url else None)
    return searched


def test_show_releases_searches_a_handoff_alias_under_its_platform(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, cases=({**CASE, "platform": "sfc", "search_platform": "snes"},))
    searched = _search_page(page, [{"slug": "snes", "name": "SNES"}])
    page.goto("http://romarr.test/#repairs")
    page.locator(".repair-case").get_by_role("button", name="Show Releases", exact=True).click()
    pw.expect(page.locator("#s-plat")).to_have_value("snes")
    page.wait_for_timeout(300)
    assert searched and all("platform=snes" in u for u in searched), searched


def test_show_releases_never_searches_every_platform_for_an_unknown_one(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, cases=({**CASE, "platform": "mystery", "search_platform": ""},))
    searched = _search_page(page, [{"slug": "snes", "name": "SNES"}])
    page.goto("http://romarr.test/#repairs")
    page.locator(".repair-case").get_by_role("button", name="Show Releases", exact=True).click()
    pw.expect(page.locator("#s-name")).to_have_value("Final Fantasy Tactics Advance")
    page.wait_for_timeout(300)
    assert searched == [], "no search across every platform"


def test_show_releases_with_downloads_off_shows_the_notice_without_an_error(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    _serve(page)
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card).to_have_count(1)
    page.evaluate("document.querySelector('#page').dataset.downloadsEnabled='0'")
    card.get_by_role("button", name="Show Releases", exact=True).click()
    pw.expect(page.locator("#page")).to_contain_text("Download Plugin Required")
    page.wait_for_timeout(200)
    assert errors == [], errors


def test_a_both_present_case_offers_to_remove_only_its_own_file(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, cases=({**CASE, "state": "both-present"},))
    posted = []
    page.on("request", lambda r: posted.append((r.url, r.post_data))
            if r.method == "POST" and "/api/v1/repairs/remove-copy" in r.url else None)
    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.message), dialog.accept()))
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    card.get_by_role("button", name="Remove the Unsupported Copy", exact=True).click()
    pw.expect(card.locator(".repair-status")).to_contain_text("Removed.")
    assert asked and CASE["current_name"] in asked[0], asked
    assert posted and '"key":"snes:case"' in posted[0][1].replace(" ", ""), posted


def test_an_open_case_has_no_remove_button(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page)
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card).to_have_count(1)
    pw.expect(card.get_by_role("button", name="Remove the Unsupported Copy", exact=True)).to_have_count(0)


def test_remove_is_offered_when_the_criteria_hide_every_release(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, cases=({**CASE, "state": "both-present", "candidates": [], "hidden": 2},))
    page.on("dialog", lambda dialog: dialog.accept())
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    card.get_by_role("button", name="Remove the Unsupported Copy", exact=True).click()
    pw.expect(card.locator(".repair-status")).to_contain_text("Removed.")


def test_a_case_that_becomes_both_present_gains_the_remove_button(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page, cases=({**CASE, "state": "requested"},))
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card.get_by_role("button", name="Remove the Unsupported Copy", exact=True)).to_have_count(0)
    state["cases"] = [{**CASE, "state": "both-present"}]
    page.clock.run_for(8_500)
    pw.expect(card.get_by_role("button", name="Remove the Unsupported Copy", exact=True)).to_have_count(1)


# -- the steps ------------------------------------------------------------------

FAILED_SEARCH = [  # newest first, as History lists them
    {"kind": "failed", "at": "2026-12-29T16:48:25Z", "release": "",
     "detail": "no usable release among 1 result(s); 1 is on the blocklist"},
    {"kind": "wanted", "at": "2026-12-29T16:42:32Z", "release": "",
     "detail": "replacement for /romm/library/roms/gba/x.gba; required RetroAchievements hashes: "
               "fedcba9876543210fedcba9876543210"},
]


def test_a_stopped_repair_opens_on_the_step_that_stopped_with_what_to_do(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, cases=({**CASE, "state": "requested", "history": FAILED_SEARCH},))
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card.locator(".repair-state")).to_have_text("Needs Attention")
    find = card.locator(".repair-step.is-failed button")
    pw.expect(find).to_contain_text("Find")
    pw.expect(find).to_have_attribute("aria-pressed", "true")
    status = card.locator(".repair-status")
    pw.expect(status).to_contain_text("none is a release this repair can use")
    pw.expect(status).to_contain_text("Show Releases lists what your sources return")
    # Another step opens its own text; selecting it again closes it.
    request = card.locator('[data-step="request"]')
    request.click()
    pw.expect(request).to_have_attribute("aria-pressed", "true")
    pw.expect(status).to_contain_text("Requested a replacement for x.gba")
    request.click()
    pw.expect(status).to_have_text("")
    assert page.evaluate("document.activeElement.dataset.step") == "request", "focus stays on the step"


def test_a_refused_repair_shows_on_the_request_step(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page)
    page.route("**/api/v1/repairs/repair", lambda route: route.fulfill(status=409, json={
        "ok": False, "error": "RetroAchievements' patch is made for another ROM. Nothing was downloaded."}))
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    card.get_by_role("button", name="Repair With This Release", exact=True).click()
    pw.expect(card.locator(".repair-step.is-failed")).to_contain_text("Request")
    pw.expect(card.locator(".repair-status")).to_contain_text("made for another ROM")
    pw.expect(card.locator(".repair-state")).to_have_text("Needs Attention")


def test_a_case_shows_its_cover_or_its_platform(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    _serve(page, cases=({**CASE, "cover": "/api/v1/library/cover?key=k"},
                        {**CASE, "key": "gba:other", "cover": ""}))
    page.goto("http://romarr.test/#repairs")
    arts = page.locator(".repair-art")
    pw.expect(arts).to_have_count(2)
    assert "/api/v1/library/cover?key=k" in arts.nth(0).evaluate("el => el.style.backgroundImage")
    pw.expect(arts.nth(0)).to_have_attribute("aria-label", "Cover of Final Fantasy Tactics Advance")
    pw.expect(arts.nth(1)).to_have_text("GBA")


def test_the_selected_step_follows_a_running_repair_until_one_is_picked(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    wanted = FAILED_SEARCH[1]
    state = _serve(page, cases=({**CASE, "state": "requested", "history": [wanted]},))
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card.locator('[data-step="find"]')).to_have_attribute("aria-pressed", "true")
    grabbed = {"kind": "grabbed", "at": "2026-12-29T16:43:00Z", "release": "FFTA (E)", "detail": ""}
    state["cases"] = [{**CASE, "state": "requested", "history": [grabbed, wanted]}]
    page.clock.run_for(8_500)
    pw.expect(card.locator('[data-step="download"]')).to_have_attribute("aria-pressed", "true")
    card.locator('[data-step="find"]').click()
    imported = {"kind": "imported", "at": "2026-12-29T16:44:00Z", "release": "FFTA (E)", "detail": "/r/FFTA (E).gba"}
    state["cases"] = [{**CASE, "state": "requested", "history": [imported, grabbed, wanted]}]
    page.clock.run_for(8_500)
    pw.expect(card.locator('[data-step="replace"]')).to_contain_text("Replacing")
    pw.expect(card.locator('[data-step="find"]')).to_have_attribute("aria-pressed", "true")


# -- filtering by status -------------------------------------------------------------

def test_the_list_filters_by_status_and_keeps_the_choice(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    stopped = {**CASE, "key": "gba:stopped", "title": "Stopped", "state": "requested", "history": FAILED_SEARCH}
    both = {**CASE, "key": "gba:both", "title": "Both", "state": "both-present"}
    _serve(page, cases=(CASE, stopped, both))
    page.goto("http://romarr.test/#repairs")
    chips = page.locator("#repair-filters [data-rview]")
    pw.expect(chips).to_have_text(["All3", "Needs Attention1", "Supported Copy Present1", "Open1"])
    cards = page.locator(".repair-case")
    page.locator('[data-rview="Needs Attention"]').click()
    pw.expect(page.locator('[data-rview="Needs Attention"]')).to_have_attribute("aria-pressed", "true")
    pw.expect(cards.filter(visible=True)).to_have_count(1)
    pw.expect(cards.filter(visible=True)).to_contain_text("Stopped")
    assert page.evaluate("document.activeElement.dataset.rview") == "Needs Attention", "focus stays on the chip"
    # Another page and back: the filter stays.
    page.evaluate("location.hash='#calendar'")
    page.evaluate("location.hash='#repairs'")
    pw.expect(page.locator('[data-rview="Needs Attention"]')).to_have_attribute("aria-pressed", "true")
    pw.expect(cards.filter(visible=True)).to_have_count(1)
    page.locator('[data-rview="all"]').click()
    pw.expect(cards.filter(visible=True)).to_have_count(3)


def test_a_filter_follows_a_repair_that_moves_on(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    posts = []
    state = _serve(page, posts=posts)
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    page.locator('[data-rview="Open"]').click()
    card = page.locator(".repair-case")
    card.get_by_role("button", name="Repair With This Release", exact=True).click()
    # The case is In Progress now, so the Open filter hides it and says why.
    pw.expect(card).to_be_hidden()
    pw.expect(page.locator('[data-rview="Open"]')).to_have_text("Open0")
    pw.expect(page.locator("#repair-filter-empty")).to_have_text('No cases are "Open" right now.')
    page.locator('[data-rview="In Progress"]').click()
    pw.expect(card).to_be_visible()
    state["cases"] = []
    page.clock.run_for(8_500)
    pw.expect(page.locator('[data-rview="Repaired"]')).to_have_text("Repaired1")


# -- #907 review ------------------------------------------------------------------

def test_the_checked_release_is_the_one_repaired_after_a_reorder(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    a = {"name": "Game (USA)", "hash": "a" * 32, "english": "explicit", "patch_url": "", "bases": []}
    b = {"name": "Game (Europe)", "hash": "b" * 32, "english": "region", "patch_url": "", "bases": []}
    state = _serve(page, cases=({**CASE, "state": "requested", "history": FAILED_SEARCH[1:], "candidates": [a, b]},))
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    card.get_by_text("Game (Europe)", exact=True).click()
    # The criteria change while the page is open: the next poll ranks Europe
    # first. The same poll brings a failed search, so its arrival is visible.
    state["cases"] = [{**state["cases"][0], "candidates": [b, a], "history": FAILED_SEARCH}]
    page.clock.run_for(8_500)
    pw.expect(card.locator(".repair-state")).to_have_text("Needs Attention")
    with page.expect_request("**/api/v1/repairs/repair") as sent:
        card.get_by_role("button", name="Repair With This Release", exact=True).click()
    assert json.loads(sent.value.post_data)["hash"] == "b" * 32


def test_a_refusal_stays_through_polls_until_the_repair_moves_on(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    wanted = FAILED_SEARCH[1]
    state = _serve(page, cases=({**CASE, "state": "requested", "history": [wanted]},))
    page.route("**/api/v1/repairs/repair", lambda route: route.fulfill(status=409, json={
        "ok": False, "error": "Another action on this case is already running."}))
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    card.get_by_role("button", name="Repair With This Release", exact=True).click()
    pw.expect(card.locator(".repair-state")).to_have_text("Needs Attention")
    page.clock.run_for(8_500)  # the server's steps are unchanged
    pw.expect(card.locator(".repair-state")).to_have_text("Needs Attention")
    pw.expect(card.locator(".repair-status")).to_contain_text("already running")
    grabbed = {"kind": "grabbed", "at": "2026-12-29T16:43:00Z", "release": "FFTA (E)", "detail": ""}
    state["cases"] = [{**state["cases"][0], "history": [grabbed, wanted]}]
    page.clock.run_for(8_500)  # now they have moved on
    pw.expect(card.locator(".repair-state")).to_have_text("In Progress")
    pw.expect(card.locator('[data-step="download"]')).to_have_attribute("aria-pressed", "true")


def test_a_poll_keeps_the_page_where_it_was_scrolled(managed_chromium):
    """Polls redraw the filter chips; a chip clicked earlier must not pull the page back to it."""
    pw, browser = managed_chromium
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    cases = [{**CASE, "key": f"gba:{n}", "title": f"Game {n}"} for n in range(12)]
    cases[0] = {**cases[0], "state": "requested", "history": FAILED_SEARCH[1:]}  # keeps the page polling
    _serve(page, cases=cases)
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    page.locator('[data-rview="all"]').click()  # the chip keeps focus, as after any click
    page.locator(".repair-case").last.scroll_into_view_if_needed()
    before = page.evaluate("scrollY")
    assert before > 1000, "the test needs the page scrolled well past the chips"
    for _ in range(3):
        page.clock.run_for(8_500)
        assert page.evaluate("scrollY") == before, "a poll moved the page"
    assert page.evaluate("document.activeElement.dataset.rview") == "all", "the chip keeps its focus"


def test_a_poll_keeps_an_expanded_record_open_and_a_step_focused(managed_chromium):
    """Polls draw every card's steps again; what the user opened or focused stays."""
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page, cases=({**CASE, "state": "requested", "history": FAILED_SEARCH},))
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    raw = card.locator(".repair-raw")
    raw.locator("summary").click()
    pw.expect(raw).to_have_attribute("open", "")
    page.clock.run_for(8_500)
    page.clock.run_for(8_500)
    pw.expect(raw).to_have_attribute("open", "")
    # A new attempt changes the step's record: the record is drawn again, still open.
    again = {**FAILED_SEARCH[0], "at": "2026-12-29T17:10:00Z", "detail": "no usable release among 3 result(s)"}
    state["cases"] = [{**CASE, "state": "requested", "history": [again, *FAILED_SEARCH]}]
    page.clock.run_for(8_500)
    pw.expect(raw.locator("code")).to_have_text("no usable release among 3 result(s)")
    pw.expect(raw).to_have_attribute("open", "")
    # A step picked by keyboard keeps its focus through a poll.
    card.locator('[data-step="request"]').focus()
    page.clock.run_for(8_500)
    assert page.evaluate("document.activeElement.dataset.step") == "request"


def test_a_step_picked_after_a_quiet_poll_shows_the_latest_record(managed_chromium):
    """A poll that changes only another step's text leaves the card as drawn, but not stale."""
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page, cases=({**CASE, "state": "requested", "history": FAILED_SEARCH},))
    page.clock.install()
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card.locator('[data-step="find"]')).to_have_attribute("aria-pressed", "true")
    wanted = {**FAILED_SEARCH[1], "detail": FAILED_SEARCH[1]["detail"].replace("x.gba", "y.gba")}
    state["cases"] = [{**CASE, "state": "requested", "history": [FAILED_SEARCH[0], wanted]}]
    page.clock.run_for(8_500)
    card.locator('[data-step="request"]').click()
    pw.expect(card.locator(".repair-status")).to_contain_text("y.gba")


SET_CASE = {
    **CASE, "key": "dc:set", "title": "Shenmue", "platform": "dc", "search_platform": "dc",
    "current_file": "/romm/library/roms/dc/Shenmue (USA)", "current_name": "Shenmue (USA)",
    "current_hash": "1" * 32,
    "current_discs": [{"disc": n, "name": f"Shenmue (USA) (Disc {n}).chd", "hash": str(n) * 32,
                       "supported": n == 2} for n in (1, 2, 3)],
    "candidates": [{"name": "Shenmue (Europe) (En,Fr,De,Es)", "hash": "a" * 32, "english": "explicit",
                    "patch_url": "", "bases": [],
                    "discs": [{"disc": n, "name": f"Shenmue (Europe) (En,Fr,De,Es) (Disc {n})",
                               "hash": c * 32} for n, c in ((1, "a"), (2, "b"), (3, "c"))]}],
}


def test_a_set_case_lists_its_discs_and_repairs_with_the_whole_set(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    posts = []
    _serve(page, cases=(SET_CASE,), posts=posts)
    page.goto("http://romarr.test/#repairs")
    card = page.locator(".repair-case")
    pw.expect(card.locator(".repair-discs li")).to_have_count(3)
    pw.expect(card.locator(".repair-discs li").nth(1)).to_contain_text("supported")
    pw.expect(card.locator(".repair-discs .repair-nomatch")).to_have_count(2)
    pw.expect(card.get_by_text("Current Folder", exact=True)).to_be_visible()
    pw.expect(card.locator(".repair-candidate")).to_contain_text("3 discs")
    pw.expect(card.get_by_text("Import a Staged File Instead", exact=True)).to_have_count(0)
    card.get_by_role("button", name="Repair With This Release", exact=True).click()
    pw.expect(card.locator(".repair-state")).not_to_have_text("Open")
    assert posts == [{"key": "dc:set", "hash": "a" * 32}]
