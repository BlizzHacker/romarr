"""Exercise the live Logs renderer with the real page and LogRing API contract."""

import re
from urllib.parse import parse_qs, urlsplit

import pytest

from romarr import ui
from romarr.ops import LogRing


def _serve(page):
    """Serve the real HTML and an isolated in-memory ring (no live services)."""
    ring = LogRing()
    for level, name, message in (
        ("DEBUG", "romarr.scheduler", "debug only"),
        ("INFO", "romarr.library", "Library ready."),
        ("INFO", "romarr.downloaders", "Queue refreshed."),
        ("ERROR", "romarr.clients", "Client unavailable.\nTraceback: synthetic detail"),
        ("CRITICAL", "fixture.external", "Failure <script>literal</script>"),
    ):
        ring.add(level, name, message, "2026-12-30T12:00:00+00:00")
    state = {"ring": ring, "status": 200, "requests": []}

    def fixture(route):
        parsed = urlsplit(route.request.url)
        if parsed.path == "/":
            return route.fulfill(content_type="text/html", body=ui.page())
        if parsed.path == "/api/platforms":
            return route.fulfill(json=[])
        if parsed.path == "/api/v1/log/tail":
            query = parse_qs(parsed.query, keep_blank_values=True)
            since = int(query.get("since", ["0"])[0])
            level = query.get("level", [""])[0]
            limit = int(query.get("limit", ["200"])[0])
            state["requests"].append((since, level, limit))
            if state["status"] != 200:
                return route.fulfill(status=state["status"], json={"error": "fixture failure"})
            return route.fulfill(json=state["ring"].tail(since, level, limit))
        if parsed.path.startswith("/api/"):
            return route.fulfill(json={})
        return route.abort()

    page.route("**/*", fixture)
    return state


def _pick_log_filter(page, label, value):
    page.get_by_role("combobox", name=label, exact=True).click()
    page.locator(f'.logs-filters .rp-selector.open .rp-opt[data-value="{value}"]').click()


@pytest.mark.parametrize(
    "width,height,touch",
    [(1440, 900, False), (768, 1024, True), (1024, 768, True), (834, 1194, True), (390, 844, True), (320, 640, True)],
)
def test_logs_layout_and_source_filter(managed_chromium, width, height, touch):
    """The table fills the viewport with compact desktop rows and taller touch rows."""
    pw, browser = managed_chromium
    page = browser.new_page(viewport={"width": width, "height": height}, has_touch=touch, is_mobile=touch)
    _serve(page)
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    pw.expect(page.get_by_role("heading", name="Live Log", exact=True)).to_be_visible()
    pw.expect(page.locator("#lg-search")).to_have_css("padding-inline-start", "36px")
    pw.expect(page.locator("#lg-status.pill .dot.up")).to_be_visible()
    table = page.get_by_role("table", name="Log messages")
    pw.expect(table.get_by_role("columnheader")).to_have_count(4)
    pw.expect(table.get_by_role("columnheader", name="Timestamp")).to_have_count(1)
    pw.expect(table.get_by_role("cell")).to_have_count(16)
    pw.expect(page.locator("#lg-level")).to_have_value("INFO")
    pw.expect(page.locator(".logs-row")).to_have_count(4)
    pw.expect(page.locator("#lg-count")).to_be_hidden()
    pw.expect(page.locator(".logs-level", has_text="CRITICAL")).to_have_count(1)
    sizes = page.evaluate("""() => {
      const box = s => document.querySelector(s).getBoundingClientRect();
      return {overflow:document.documentElement.scrollWidth-innerWidth,
        heights:[...new Set([...document.querySelectorAll('.logs-row')].map(e=>e.offsetHeight))],
        headerHeight:document.querySelector('.logs-columns').offsetHeight,
        messageFont:getComputedStyle(document.querySelector('.logs-message-text')).fontSize,
        sourceFont:getComputedStyle(document.querySelector('.logs-source')).fontSize,
        pause:box('#lg-pause').y,copy:box('#lg-copy').y,table:box('#lg-out').height,
        bottom:box('#lg-out').bottom,columns:box('.logs-columns').width};
    }""")
    assert sizes["overflow"] <= 1, sizes
    assert sizes["heights"] == [38 if touch else 26], sizes
    assert sizes["headerHeight"] == (36 if touch else 26), sizes
    assert sizes["messageFont"] == ("13px" if touch else "10px"), sizes
    assert sizes["sourceFont"] == ("12px" if touch else "9px"), sizes
    assert abs(sizes["pause"] - sizes["copy"]) < 1, sizes
    assert sizes["table"] >= 180, sizes
    _pick_log_filter(page, "Source", "Download Clients")
    pw.expect(page.locator(".logs-row")).to_have_count(2)
    pw.expect(page.locator("#lg-count")).to_be_hidden()
    page.fill("#lg-search", "romarr.clients")
    pw.expect(page.locator(".logs-row")).to_have_count(1)
    pw.expect(page.locator("#lg-count")).to_have_text("1 matching entry")
    row = page.locator(".logs-row")
    row.click()
    disclosure = row.get_by_role("button", name="Hide log details")
    pw.expect(disclosure).to_have_attribute("aria-expanded", "true")
    pw.expect(page.locator(".logs-detail:visible")).to_contain_text("Traceback: synthetic detail")
    pw.expect(page.locator(".logs-detail:visible")).to_contain_text("romarr.clients")
    detail = page.locator(".logs-detail:visible")
    assert detail.evaluate(
        """el => [...el.querySelectorAll('.logs-detail-label,.logs-detail-text,.logs-raw-source')]
          .every(node => getComputedStyle(node).fontSize ===
            getComputedStyle(document.querySelector('.logs-open .logs-message-text')).fontSize)"""
    )
    disclosure.press("Enter")
    pw.expect(row.get_by_role("button", name="Show log details")).to_have_attribute("aria-expanded", "false")
    page.fill("#lg-search", "no matching record")
    pw.expect(page.locator(".logs-empty")).to_have_text("No log records match the selected filters.")
    assert abs(page.locator("#lg-out").bounding_box()["height"] - sizes["table"]) < 2
    page.close()


def test_logs_preferences_pause_resume_and_navigation(managed_chromium):
    """Keep display preferences; stop polling on pause and on another page."""
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    page.clock.install()
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    page.locator("#lg-follow").uncheck()
    page.locator("#lg-utc").check()
    _pick_log_filter(page, "Source", "Download Clients")
    level_picker = page.get_by_role("combobox", name="Log Level", exact=True)
    level_picker.fill("unmatched level")
    pw.expect(page.get_by_text("Nothing matches. Try fewer words or clear a filter.", exact=True)).to_be_visible()
    level_picker.fill("Errors")
    level_picker.press("ArrowDown")
    pw.expect(level_picker).to_have_attribute("aria-expanded", "true")
    option = page.get_by_role("option", name="Errors only")
    pw.expect(level_picker).to_have_attribute("aria-activedescendant", option.get_attribute("id"))
    level_picker.press("Enter")
    pw.expect(level_picker).to_have_attribute("aria-expanded", "false")
    pw.expect(level_picker).to_have_value("Errors only")
    pw.expect(page.locator(".logs-row")).to_have_count(1)
    page.locator("#lg-pause").click()
    pw.expect(page.locator("#lg-status")).to_have_text("Paused")
    pw.expect(page.locator("#lg-status .dot.up")).to_have_count(0)
    pw.expect(page.get_by_role("button", name="Resume Live", exact=True)).to_be_visible()
    pw.expect(page.locator("#lg-status-note")).to_have_text(re.compile(r"^Paused at \d{2}:\d{2}:\d{2} UTC$"))
    before = len(state["requests"])
    state["ring"].add("ERROR", "romarr.clients", "New error")
    page.clock.run_for(6400)
    assert len(state["requests"]) == before
    pw.expect(page.locator(".logs-row")).to_have_count(1)
    page.locator("#lg-pause").click()
    pw.expect(page.locator(".logs-row")).to_have_count(2)
    page.fill("#lg-search", "New error")
    pw.expect(page.locator(".logs-row")).to_have_count(1)
    page.evaluate("location.hash='#tasks'")
    pw.expect(page.locator("#lg-out")).to_have_count(0)
    before = len(state["requests"])
    page.clock.run_for(6400)
    assert len(state["requests"]) == before
    page.evaluate("location.hash='#logs'")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    pw.expect(page.locator("#lg-level")).to_have_value("ERROR")
    pw.expect(page.locator("#lg-source")).to_have_value("Download Clients")
    pw.expect(page.locator("#lg-utc")).to_be_checked()
    pw.expect(page.locator("#lg-follow")).not_to_be_checked()
    pw.expect(page.locator("#lg-search")).to_have_value("")
    pw.expect(page.locator("#lg-pause")).to_have_text("Pause Live")
    page.get_by_role("button", name="Reset Filters", exact=True).click()
    pw.expect(page.get_by_role("combobox", name="Log Level", exact=True)).to_have_value("Info and up")
    pw.expect(page.get_by_role("combobox", name="Source", exact=True)).to_have_value("All Sources")
    page.close()


def test_open_source_picker_refreshes_after_polling(managed_chromium):
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    page.clock.install()
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    picker = page.get_by_role("combobox", name="Source", exact=True)
    picker.fill("Health")
    pw.expect(page.get_by_role("option", name="Health")).to_have_count(0)
    state["ring"].add("INFO", "romarr.health", "Health check completed")
    page.clock.run_for(2200)
    pw.expect(picker).to_have_value("Health")
    pw.expect(page.get_by_role("option", name="Health")).to_be_visible()
    picker.press("Enter")
    pw.expect(page.locator("#lg-source")).to_have_value("Health")
    pw.expect(page.locator(".logs-row")).to_have_count(1)
    page.close()


def test_logs_reconnect_and_restart(managed_chromium):
    """Treat failures as stale and recover an observed lower sequence cursor."""
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    page.clock.install()
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    state["status"] = 503
    page.clock.run_for(2200)
    pw.expect(page.locator("#lg-status")).to_have_text("Reconnecting")
    pw.expect(page.locator("#lg-status.pill .dot.warn")).to_be_visible()
    pw.expect(page.locator("#lg-status-note")).to_have_text(re.compile(r"^Last refreshed \d{2}:\d{2}:\d{2}$"))
    pw.expect(page.locator(".logs-row")).to_have_count(4)
    state["status"] = 200
    state["ring"] = LogRing()
    state["ring"].add("INFO", "romarr.app", "Restarted")
    page.clock.run_for(4400)
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    pw.expect(page.locator(".logs-row")).to_have_count(1)
    pw.expect(page.locator(".logs-row")).to_contain_text("Restarted")
    page.close()


def test_logs_navigation_cancels_polling():
    """Keep cleanup on the shared navigation lifecycle."""
    source = ui.JS[ui.JS.index("function go(pageSpec)"):]
    source = source[:source.index("addEventListener('hashchange'")]
    assert "RENDER._logsDispose?.()" in source
    assert "RENDER._logsDispose=()=>{" in ui.JS
    assert "clearInterval(LOG_TIMER)" in ui.JS
    assert "LOG_ABORT?.abort()" in ui.JS

def test_logs_copy_preserves_raw_source_and_message(managed_chromium):
    """Never render a log as HTML; offer a selectable copy fallback on HTTP."""
    pw, browser = managed_chromium
    page = browser.new_page(timezone_id="America/Los_Angeles")
    _serve(page)
    page.add_init_script("document.execCommand = () => false")
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    pw.expect(page.locator(".logs-row", has_text="Failure <script>literal</script>")).to_have_count(1)
    assert page.locator("#lg-rows script").count() == 0
    _pick_log_filter(page, "Source", "Download Clients")
    page.locator("#lg-copy").click()
    fallback = page.locator("#lg-feedback textarea")
    pw.expect(fallback).to_be_visible()
    copied = fallback.input_value()
    assert copied == (
        "2026-12-30T04:00:00-08:00 | INFO | romarr.downloaders | Queue refreshed.\n"
        "2026-12-30T04:00:00-08:00 | ERROR | romarr.clients | Client unavailable.\n"
        "    Traceback: synthetic detail"
    )
    page.locator("#lg-utc").check()
    page.locator("#lg-copy").click()
    assert fallback.input_value() == copied.replace("04:00:00-08:00", "12:00:00Z")
    pw.expect(fallback).to_be_focused()
    page.evaluate("document.execCommand = () => true")
    page.locator("#lg-copy").click()
    pw.expect(fallback).to_have_count(0)
    pw.expect(page.locator("#lg-copy")).to_be_focused()
    page.close()


def test_logs_authorization_failure_is_not_live(managed_chromium):
    """An unauthorized response must not masquerade as live logs."""
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    state["status"] = 401
    page.clock.install()
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Sign in required")
    pw.expect(page.locator(".logs-empty")).to_have_text("Logs unavailable.")
    before = len(state["requests"])
    page.clock.run_for(6400)
    assert len(state["requests"]) == before
    page.close()



def test_logs_preserve_visible_record_after_buffer_eviction(managed_chromium):
    """A reader with Follow off keeps the same surviving row at its offset."""
    pw, browser = managed_chromium
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    state = _serve(page)
    ring = state["ring"] = LogRing()
    for n in range(200):
        ring.add("INFO", "romarr.app", f"Fixture {n}")
    page.clock.install()
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator(".logs-row")).to_have_count(200)
    page.locator("#lg-follow").uncheck()
    for batch in range(4):
        for n in range(200):
            ring.add("INFO", "romarr.app", f"Fixture {batch}-{n}")
        page.clock.run_for(2200)
        pw.expect(page.locator(".logs-row")).to_have_count(400 + batch * 200)
    page.locator("#lg-out").evaluate("(el) => { el.scrollTop = 7000; }")
    before = page.evaluate("""() => {
      const box = document.querySelector('#lg-out').getBoundingClientRect();
      const threshold = document.querySelector('.logs-columns').getBoundingClientRect().bottom;
      const entry = [...document.querySelectorAll('.logs-entry')].find(e=>e.getBoundingClientRect().bottom>threshold);
      return {id:entry.firstElementChild.dataset.seq,offset:entry.getBoundingClientRect().top-box.top};
    }""")
    for n in range(100):
        ring.add("INFO", "romarr.app", f"Eviction fixture {n}")
    page.clock.run_for(2200)
    pw.expect(page.locator(".logs-row[data-seq='1100']")).to_have_count(1)
    pw.expect(page.locator(".logs-row")).to_have_count(1000)
    after = page.evaluate("""id => {
      const row=document.querySelector('.logs-row[data-seq="'+id+'"]');
      return row.getBoundingClientRect().top-document.querySelector('#lg-out').getBoundingClientRect().top;
    }""", before["id"])
    assert abs(after - before["offset"]) <= 1
    page.close()


def test_logs_resume_loads_retained_buffer(managed_chromium):
    """Keep initial load at 200 and refresh the retained buffer when polling resumes."""
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    ring = state["ring"] = LogRing()
    for n in range(350):
        ring.add("INFO", "romarr.app", f"Initial {n}")
    page.clock.install()
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator(".logs-row")).to_have_count(200)
    assert state["requests"][-1] == (0, "INFO", 200)
    page.locator("#lg-pause").click()
    for n in range(350):
        ring.add("INFO", "romarr.app", f"Burst {n}")
    page.clock.run_for(4400)
    page.locator("#lg-pause").click()
    pw.expect(page.locator(".logs-row")).to_have_count(700)
    assert state["requests"][-1] == (0, "INFO", 1000)
    pw.expect(page.locator(".logs-row[data-seq='351']")).to_contain_text("Burst 0")
    pw.expect(page.locator(".logs-row[data-seq='700']")).to_contain_text("Burst 349")
    page.close()


def test_logs_resume_recovers_from_reused_sequence_numbers(managed_chromium):
    """Discard the old server's rows even when its replacement is already ahead."""
    pw, browser = managed_chromium
    page = browser.new_page()
    state = _serve(page)
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator(".logs-row")).to_have_count(4)
    page.locator("#lg-pause").click()
    ring = state["ring"] = LogRing()
    for i in range(12):
        ring.add("INFO", "romarr.app", f"Replacement server {i}")
    page.locator("#lg-pause").click()
    pw.expect(page.locator(".logs-row")).to_have_count(12)
    pw.expect(page.locator(".logs-row[data-seq='2']")).to_contain_text("Replacement server 1")
    pw.expect(page.get_by_text("Library ready.", exact=True)).to_have_count(0)
    assert state["requests"][-1] == (0, "INFO", 1000)
    page.close()


def test_logs_short_viewport_handoff_to_sticky_table(managed_chromium):
    """Page scrolling can reveal the table below the top bar on a short screen."""
    pw, browser = managed_chromium
    page = browser.new_page(viewport={"width": 390, "height": 480})
    state = _serve(page)
    for i in range(40):
        state["ring"].add("INFO", "romarr.app", f"Sample record {i}", "2026-12-30T12:00:00+00:00")
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    page.locator("#lg-follow").uncheck()
    page.wait_for_function("document.querySelector('#lg-out').style.getPropertyValue('--logs-viewport-inset')")
    result = page.evaluate("""() => {
        const table = document.querySelector('#lg-out');
        const topBar = document.querySelector('#top');
        const header = table.querySelector('.logs-columns');
        window.scrollTo(0, document.documentElement.scrollHeight);
        const top = topBar.getBoundingClientRect().bottom;
        const before = header.getBoundingClientRect().top;
        table.scrollTop = 100;
        const after = header.getBoundingClientRect().top;
        return { top, before, after, pageScroll: window.scrollY, tableScroll: table.scrollTop };
    }""")
    assert result["pageScroll"] > 0
    assert result["tableScroll"] == 100
    assert abs(result["top"] - result["before"]) <= 3, result
    assert result["before"] == result["after"]
    page.close()


@pytest.mark.parametrize("newest_first", [False, True])
def test_logs_sort_and_follow_leave_reader_in_place(managed_chromium, newest_first):
    """Follow yields while reading, then resumes at the newest end in either order."""
    pw, browser = managed_chromium
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    state = _serve(page)
    for i in range(50):
        state["ring"].add("INFO", "romarr.app", f"Sample record {i}", f"2026-12-30T12:01:{i:02d}Z")
    state["ring"].add("INFO", "romarr.app", "Earlier timestamp, later arrival", "2026-12-30T11:59:59Z")
    page.clock.install()
    page.goto("http://romarr.test/#logs")
    pw.expect(page.locator("#lg-status")).to_have_text("Live")
    table = page.locator("#lg-out")
    rows = page.locator(".logs-row")
    follow = page.locator("#lg-follow")
    timestamp = page.get_by_role("columnheader", name="Timestamp")
    if newest_first:
        timestamp.get_by_role("button").press("Enter")
    pw.expect(timestamp).to_have_attribute("aria-sort", "descending" if newest_first else "ascending")
    assert page.locator(".logs-columns button").count() == 1
    newest_row = rows.first if newest_first else rows.last
    oldest_row = rows.last if newest_first else rows.first
    pw.expect(newest_row).to_contain_text("Sample record 49")
    pw.expect(oldest_row).to_contain_text("Earlier timestamp, later arrival")
    pw.expect(follow).to_be_checked()
    latest_distance = "el => el.scrollTop" if newest_first else "el => el.scrollHeight - el.clientHeight - el.scrollTop"
    assert table.evaluate(latest_distance) <= 2

    table.evaluate(
        "(el, dy) => el.scrollBy({top: dy, behavior: 'instant'})",
        320 if newest_first else -320,
    )
    page.clock.run_for(32)
    assert table.evaluate(latest_distance) > 40
    anchor = """() => {
        const header = document.querySelector('.logs-columns').getBoundingClientRect();
        const row = [...document.querySelectorAll('.logs-row')].find(el => el.getBoundingClientRect().bottom > header.bottom);
        return [row.dataset.seq, Math.round(row.getBoundingClientRect().top - header.bottom)];
    }"""
    before = page.evaluate(anchor)
    state["ring"].add("INFO", "romarr.app", "New record while reading", "2026-12-30T12:02:00Z")
    page.clock.run_for(2200)
    pw.expect(newest_row).to_contain_text("New record while reading")
    pw.expect(follow).to_be_checked()
    after = page.evaluate(anchor)
    assert after[0] == before[0] and abs(after[1] - before[1]) <= 1

    table.evaluate("(el, newestFirst) => el.scrollTop = newestFirst ? 0 : el.scrollHeight", newest_first)
    assert table.evaluate(latest_distance) <= 2
    state["ring"].add("INFO", "romarr.app", "New record at live end", "2026-12-30T12:02:01Z")
    page.clock.run_for(2200)
    pw.expect(newest_row).to_contain_text("New record at live end")
    assert table.evaluate(latest_distance) <= 2
    pw.expect(follow).to_be_checked()
    if newest_first:
        page.reload()
        pw.expect(timestamp).to_have_attribute("aria-sort", "descending")
    page.close()
