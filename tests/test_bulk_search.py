"""Bulk "Retry failed" (Queue) and "Search failed / selected" (Wanted)."""

import http.client
import json
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest

from romarr import ui
from romarr.app import QueueItem, ROMarr, make_handler
from romarr.bulk_search import BulkSearch
from romarr.store import SeerrRequest, Store

KEY = "bulk-search-key"


@pytest.fixture
def service(tmp_path):
    """A ROMarr whose bulk searches do not pause between games."""
    s = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": KEY})
    s.bulk_search.pause = 0
    yield s
    s.close()


def failed(game, platform="snes", **extra):
    """A failed queue row."""
    return QueueItem(game, platform, extra.pop("release", ""), 0, "failed", "no luck", **extra)


def record_requests(monkeypatch, service, result=None):
    """Replace the search with one that notes what was asked."""
    asked = []

    def request(game, platform, external_request_id=""):
        asked.append((game, platform, external_request_id))
        return dict(result or {"ok": True})

    monkeypatch.setattr(service, "request", request)
    return asked


def finish(service):
    """Wait for the running job and return its final status."""
    assert service.bulk_search.join(10), "the job did not finish"
    return service.bulk_search.status()


# -- the worker --------------------------------------------------------------

def test_one_job_at_a_time_and_stop_ends_it_after_the_current_game():
    started, go_on = threading.Event(), threading.Event()
    ran = []

    def step(item):
        ran.append(item["game"])
        started.set()
        go_on.wait(10)
        return "grabbed"

    job = BulkSearch(pause=0)
    games = [{"game": "A", "platform": "snes"}, {"game": "B", "platform": "snes"}]
    assert job.start("queue-failed", games, step)
    assert started.wait(10)
    assert job.status()["current"] == {"game": "A", "platform": "snes"}
    assert not job.start("queue-failed", games, step)
    assert job.cancel()
    go_on.set()
    assert job.join(10)
    status = job.status()
    assert ran == ["A"]
    assert (status["running"], status["cancelled"], status["done"], status["total"]) == (False, True, 1, 2)
    assert not job.cancel()


def test_one_broken_game_does_not_end_the_job():
    def step(item):
        if item["game"] == "A":
            raise RuntimeError("boom")
        return "grabbed"

    job = BulkSearch(pause=0)
    job.start("queue-failed", [{"game": "A", "platform": ""}, {"game": "B", "platform": ""}], step)
    assert job.join(10)
    status = job.status()
    assert (status["done"], status["grabbed"], status["not_found"]) == (2, 1, 1)


def test_it_pauses_between_searches_but_not_after_a_skip_or_the_last(monkeypatch):
    job = BulkSearch(pause=7)
    waits = []

    class Stop(threading.Event):
        def wait(self, timeout=None):
            waits.append(timeout)
            return False

    monkeypatch.setattr("romarr.bulk_search.threading.Event", Stop)
    outcomes = {"A": "skipped", "B": "grabbed", "C": "not_found"}
    monkeypatch.setattr("romarr.bulk_search.threading.Thread", InlineThread)
    job.start("queue-failed", [{"game": g, "platform": ""} for g in "ABC"],
              lambda item: outcomes[item["game"]])
    assert waits == [7]


class InlineThread:
    """Runs its target in start()."""

    def __init__(self, target, args=(), **_kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)

    def is_alive(self):
        return False


# -- Queue -------------------------------------------------------------------

def test_retry_failed_searches_each_game_once_and_retries_imports(service, monkeypatch):
    asked = record_requests(monkeypatch, service)
    service.queue = [failed("Chrono Trigger"), failed("chrono trigger", release="Old"),
                     failed("Metroid", "nes"),
                     QueueItem("Zelda", "nes", "Zelda", 1, "import-failed"),
                     QueueItem("Kirby", "gb", "Kirby", 1, "grabbed")]
    out = service.start_bulk_search("queue-failed")
    assert (out["ok"], out["searching"], out["imports_retried"]) == (True, 2, 1)
    status = finish(service)
    assert asked == [("Chrono Trigger", "snes", ""), ("Metroid", "nes", "")]
    assert (status["total"], status["grabbed"]) == (2, 2)
    assert [(q.game, q.state) for q in service.queue] == [("Zelda", "grabbed"), ("Kirby", "grabbed")]


def test_only_failed_imports_need_no_search(service, monkeypatch):
    asked = record_requests(monkeypatch, service)
    service.queue = [QueueItem("Zelda", "nes", "Zelda", 1, "import-failed")]
    out = service.start_bulk_search("queue-failed")
    assert out["ok"] and out["searching"] == 0 and out["imports_retried"] == 1
    assert not service.bulk_search.status()["running"] and asked == []


def test_nothing_failed_is_said_plainly(service):
    out = service.start_bulk_search("queue-failed")
    assert not out["ok"] and "Nothing" in out["error"]


def test_a_game_already_downloading_is_skipped_and_keeps_its_row(service, monkeypatch):
    asked = record_requests(monkeypatch, service)
    service.queue = [failed("Chrono Trigger"),
                     QueueItem("Chrono Trigger", "snes", "CT (USA)", 3, "grabbed")]
    service.start_bulk_search("queue-failed")
    assert finish(service)["skipped"] == 1
    assert asked == [] and len(service.queue) == 2


def test_a_row_that_cannot_be_searched_is_kept(service, monkeypatch):
    asked = record_requests(monkeypatch, service)
    service.queue = [failed("Mystery", "no-such-platform")]
    service.start_bulk_search("queue-failed")
    assert finish(service)["not_found"] == 1
    assert asked == [] and [q.game for q in service.queue] == ["Mystery"]


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "single"])
@pytest.mark.parametrize("handling", [True, False], ids=["blocklist-on", "blocklist-off"])
def test_a_bad_release_is_blocklisted_before_the_new_search(service, monkeypatch, bulk, handling):
    service.store.settings["blocklist_failed_downloads"] = handling
    blocked = []
    monkeypatch.setattr(service, "request", lambda *a, **kw: blocked.extend(
        row["id"] for row in service.store.list_items("blocklist")) or {"ok": True})
    row = failed("Chrono Trigger", release="CT (Bad)", release_id="abc123", release_fault=True)
    service.queue = [row, failed("Metroid", "nes", release="M", release_id="fine")]
    if bulk:
        service.start_bulk_search("queue-failed")
        finish(service)
    else:
        service.queue_action(-1, "retry", row.id)
    assert set(blocked) == ({"abc123"} if handling else set())


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "single"])
@pytest.mark.parametrize("status, carried", [("failed", "req-1"), ("cancelled", "")])
def test_an_outside_request_follows_its_retry_unless_cancelled(
        service, monkeypatch, bulk, status, carried):
    asked = record_requests(monkeypatch, service)
    service.store.put_seerr_request(SeerrRequest(
        external_request_id="req-1", name="Chrono Trigger", game="Chrono Trigger", platform="snes", status=status))
    row = failed("Chrono Trigger", external_request_id="req-1")
    service.queue = [row]
    if bulk:
        service.start_bulk_search("queue-failed")
        finish(service)
    else:
        service.queue_action(-1, "retry", row.id)
    assert asked == [("Chrono Trigger", "snes", carried)]


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "single"])
def test_a_refusal_that_left_no_row_puts_the_old_one_back(service, monkeypatch, bulk):
    record_requests(monkeypatch, service, {"ok": False, "error": "Torrent privacy is unknown."})
    row = failed("Chrono Trigger")
    service.queue = [row]
    if bulk:
        service.start_bulk_search("queue-failed")
        assert finish(service)["not_found"] == 1
    else:
        service.queue_action(-1, "retry", row.id)
    assert [(q.id, q.state, q.detail) for q in service.queue] == [
        (row.id, "failed", "Torrent privacy is unknown.")]


def outside_request(service, name):
    """An outside request for Chrono Trigger that failed."""
    service.store.put_seerr_request(SeerrRequest(
        external_request_id=name, name="Chrono Trigger", game="Chrono Trigger",
        platform="snes", status="failed"))


def test_a_refused_retry_keeps_its_row_beside_another_requests_row(service, monkeypatch):
    record_requests(monkeypatch, service, {"ok": False, "error": "busy"})
    for name in ("req-a", "req-b"):
        outside_request(service, name)
    service.queue = [failed("Chrono Trigger", external_request_id="req-a"),
                     failed("Chrono Trigger", external_request_id="req-b")]
    service.start_bulk_search("queue-failed")
    finish(service)
    assert sorted(q.external_request_id for q in service.queue) == ["req-a", "req-b"]


def test_a_restored_row_still_answers_the_request_its_retry_carried(service, monkeypatch):
    asked = record_requests(monkeypatch, service, {"ok": False, "error": "busy"})
    outside_request(service, "req-a")
    service.queue = [failed("Chrono Trigger"),
                     failed("Chrono Trigger", external_request_id="req-a")]
    service.start_bulk_search("queue-failed")
    finish(service)
    assert [q.external_request_id for q in service.queue] == ["req-a"]
    service.start_bulk_search("queue-failed")
    finish(service)
    assert [request for _game, _platform, request in asked] == ["req-a", "req-a"]


def test_a_new_failure_under_an_older_rows_id_is_not_doubled(service, monkeypatch):
    old, retried = failed("Chrono Trigger"), failed("Chrono Trigger", release="CT (Bad)")
    service.queue = [old, retried]

    def request(game, platform, external_request_id=""):
        """Find nothing, and record it as the real search does."""
        service.store.enqueue_search_failure(failed(game, platform))
        return {"ok": False, "error": "no usable release"}

    monkeypatch.setattr(service, "request", request)
    service.queue_action(-1, "retry", retried.id)
    assert [q.id for q in service.queue] == [old.id]


def test_a_restart_during_a_retry_fails_its_request(service, monkeypatch):
    """Nothing resumes the search, so the peer must not wait on it for ever."""
    outside_request(service, "req-a")
    row = failed("Chrono Trigger", external_request_id="req-a")
    service.queue = [row]
    seen = []

    def request(game, platform, external_request_id=""):
        """Start ROMarr again from what is on disk at this moment."""
        again = Store(service.store.path)
        seen.append(again.get_seerr_request("req-a").status)
        again.recover_seerr_dispatches()
        seen.append(again.get_seerr_request("req-a").status)
        again.close()
        return {"ok": True}

    monkeypatch.setattr(service, "request", request)
    service.queue_action(-1, "retry", row.id)
    assert seen == ["searching", "failed"]


def test_a_request_cancelled_during_its_retry_stays_cancelled(service, monkeypatch):
    outside_request(service, "req-a")
    row = failed("Chrono Trigger", external_request_id="req-a")
    service.queue = [row]

    def search(*_args, **_options):
        """The peer cancels while the indexers are asked, and nothing is found."""
        assert service.store.cancel_seerr_request("req-a") == "cancelled"
        return []

    monkeypatch.setattr(service, "_search_releases", search)
    assert not service.queue_action(-1, "retry", row.id)["ok"]
    assert service.store.get_seerr_request("req-a").status == "cancelled"


def test_a_start_that_loses_to_another_changes_no_import(service, monkeypatch):
    service.queue = [failed("Chrono Trigger"),
                     QueueItem("Zelda", "nes", "Zelda", 1, "import-failed")]
    monkeypatch.setattr(service.bulk_search, "start", lambda *_args: False)
    assert not service.start_bulk_search("queue-failed")["ok"]
    assert [q.state for q in service.queue] == ["failed", "import-failed"]


def test_a_crashed_search_keeps_the_row(service, monkeypatch):
    def boom(*_a, **_kw):
        raise RuntimeError("indexer exploded")

    monkeypatch.setattr(service, "request", boom)
    service.queue = [failed("Chrono Trigger")]
    service.start_bulk_search("queue-failed")
    assert finish(service)["not_found"] == 1
    assert [q.game for q in service.queue] == ["Chrono Trigger"]
    assert not service._automatic_grab_reservations


# -- Wanted ------------------------------------------------------------------

def test_search_failed_takes_monitored_games_with_a_failed_attempt(service, monkeypatch):
    asked = record_requests(monkeypatch, service)
    service.store.want("Tried", "snes")
    service.store.note_failure("Tried", "snes", "no luck")
    service.store.want("Fresh", "snes")
    service.store.want("Wish", "snes", monitored=False)
    service.store.note_failure("Wish", "snes", "no luck")
    out = service.start_bulk_search("wanted-failed")
    assert out["searching"] == 1
    finish(service)
    assert asked == [("Tried", "snes", "")]
    tried = next(w for w in service.store.wanted if w.game == "Tried")
    assert tried.searched_at, "the backoff clock starts at this search"


def test_search_selected_takes_only_entries_on_wanted(service, monkeypatch):
    asked = record_requests(monkeypatch, service)
    service.store.want("One", "snes")
    service.store.want("Wish", "gba", monitored=False)
    service.store.want("Other", "snes")
    out = service.start_bulk_search("wanted-selected", [
        {"game": "one", "platform": "snes"}, {"game": "One", "platform": "snes"},
        {"game": "Wish", "platform": "gba"}, {"game": "Never asked for", "platform": "snes"}, "junk"])
    assert out["searching"] == 2
    finish(service)
    assert asked == [("One", "snes", ""), ("Wish", "gba", "")]


def test_downloads_off_or_a_bad_scope_starts_nothing(service, monkeypatch):
    service.queue = [failed("Chrono Trigger")]
    assert not service.start_bulk_search("everything")["ok"]
    monkeypatch.setattr(service, "downloads_allowed", lambda: False)
    assert not service.start_bulk_search("queue-failed")["ok"]
    assert len(service.queue) == 1


# -- HTTP and pages ----------------------------------------------------------

def test_the_api_starts_reports_and_stops(service, monkeypatch):
    record_requests(monkeypatch, service)
    service.queue = [failed("Chrono Trigger")]
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        conn.request(method, path, json.dumps(body) if body is not None else None,
                     {"Content-Type": "application/json", "X-Api-Key": KEY})
        answer = conn.getresponse()
        data = json.loads(answer.read())
        conn.close()
        return answer.status, data

    try:
        assert call("POST", "/api/v1/search/bulk", {"scope": "wat"})[0] == 400
        code, out = call("POST", "/api/v1/search/bulk", {"scope": "queue-failed"})
        assert code == 200 and out["searching"] == 1
        finish(service)
        code, status = call("GET", "/api/v1/search/bulk")
        assert code == 200 and status["grabbed"] == 1 and not status["running"]
        assert call("POST", "/api/v1/search/bulk/cancel", {}) == (200, {"ok": True, "stopping": False})
    finally:
        server.shutdown()
        server.server_close()


def test_both_pages_offer_the_buttons():
    js = ui.JS
    queue = js[js.index("RENDER.queue=async()=>{"):js.index("RENDER.history=async()=>{")]
    assert 'id="q-retryfail"' in queue and 'id="bulk-search"' in queue
    missing = js[js.index("RENDER.missing=async()=>{"):js.index("function giveawayRows")]
    assert 'id="w-failed"' in missing and 'id="w-bulk-search"' in missing
    assert 'id="bulk-search"' in missing


def test_progress_is_drawn_escaped_and_the_page_redrawn_at_the_end():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to drive the progress line")
    js = ui.JS
    helper = js[js.index("let bulkSearchRun="):js.index("RENDER.queue=async()=>{")]
    script = r"""
      const assert=require('node:assert/strict');
      let activePage='queue',pageVersion=1; const toasts=[],went=[],later=[];
      const box={innerHTML:''},stop={},start={disabled:false,dataset:{}};
      const $=s=>s==='#bulk-search'?box:s==='#bulk-stop'?stop:null;
      const document={querySelectorAll:s=>s==='[data-bulkstart]'?[start]:[]};
      const esc=s=>String(s).replace(/</g,'&lt;'), toast=m=>toasts.push(m), go=p=>went.push(p);
      const refreshCounts=()=>{}, setTimeout=f=>later.push(f), clearTimeout=()=>{};
      const answers=[{running:true,total:3,done:1,grabbed:1,not_found:0,skipped:0,current:{game:'<b>',platform:'snes'}},
        {running:false,total:3,done:3,message:'Searched 3'}];
      const j=async()=>answers.shift();
    """ + helper + r"""
      (async()=>{
        await showBulkSearch('queue');
        assert.ok(box.innerHTML.includes('2 of 3')&&box.innerHTML.includes('&lt;b>'));
        assert.equal(start.disabled,true);
        await later.shift()();
        assert.deepEqual(toasts,['Searched 3']); assert.deepEqual(went,['queue']);
        assert.equal(start.disabled,false); assert.equal(later.length,0);
        // Search All is still running its own command: idle status leaves it off.
        start.disabled=true; start.dataset.pending='1'; answers.push({running:false});
        await showBulkSearch('queue');
        assert.equal(start.disabled,true);
        console.log('checks finished');
      })().catch(e=>{console.error(e);process.exit(1);});
    """
    result = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            encoding="utf-8", timeout=20, check=False)
    assert result.returncode == 0 and "checks finished" in result.stdout, result.stderr


def test_ticks_are_cleared_only_once_the_search_has_started():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to drive the button")
    js = ui.JS
    start = js[js.index("async function startBulkSearch("):js.index("async function showBulkSearch(")]
    handler = js[js.index("if(searchPicked) searchPicked.onclick"):js.index(
        "if(typeof showBulkSearch==='function') showBulkSearch('missing');")]
    script = r"""
      const assert=require('node:assert/strict');
      const box=game=>({checked:true,dataset:{game,platform:'snes'}});
      const selBoxes=[box('A'),box('B')], searchPicked={}; let lastSelIdx=0, shown=0;
      const syncSel=()=>{}, samePage=()=>()=>true, showBulkSearch=()=>{shown++;}, go=()=>{};
      const j=async()=>answers.shift(), outcome=async p=>{const r=await p; return r&&r.ok?r:null;};
      const answers=[{ok:false,error:'A bulk search is already running.'},{ok:true,searching:2}];
    """ + start + handler + r"""
      (async()=>{
        await searchPicked.onclick();
        assert.ok(selBoxes.every(b=>b.checked)); assert.equal(shown,0);
        await searchPicked.onclick();
        assert.ok(selBoxes.every(b=>!b.checked)); assert.equal(shown,1);
        console.log('checks finished');
      })().catch(e=>{console.error(e);process.exit(1);});
    """
    result = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            encoding="utf-8", timeout=20, check=False)
    assert result.returncode == 0 and "checks finished" in result.stdout, result.stderr
