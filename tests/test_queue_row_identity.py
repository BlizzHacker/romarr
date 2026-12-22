"""Queue actions change exactly the row they were asked about."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr import ui
from romarr.app import QueueItem, ROMarr, make_handler
from romarr.store import Store


def svc(tmp_path):
    return ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})


class WatchedLock:
    """A re-entrant lock that says when another thread is about to wait for it."""

    def __init__(self):
        self._lock = threading.RLock()
        self._owner = threading.get_ident()
        self.reached = threading.Event()

    def __enter__(self):
        if threading.get_ident() != self._owner:
            self.reached.set()
        return self._lock.__enter__()

    def __exit__(self, *exc):
        return self._lock.__exit__(*exc)


@pytest.mark.parametrize("act", [
    lambda s: s.queue_action(0, "remove"),
    lambda s: s.queue_action(0, "retry"),
    lambda s: s.clear_queue("failed"),
    lambda s: s.clear_old_imported(),
], ids=["remove", "retry", "clear", "clear-old-imported"])
def test_a_grab_recorded_while_rows_are_removed_keeps_its_row(tmp_path, monkeypatch, act):
    """The removal waits for the store while a grab adds its row."""
    s = svc(tmp_path)
    s.store.settings["auto_clear_imported_queue_hours"] = 1
    monkeypatch.setattr(s, "request", lambda game, platform: {"ok": True})
    s.queue = [QueueItem("Super Metroid", "snes", "", 0, "failed"),
               QueueItem("Mega Man X", "snes", "", 0, "imported",
                         at="2020-01-01T00:00:00+00:00")]
    lock = s.store._lock = WatchedLock()
    remover = threading.Thread(target=act, args=(s,))
    with lock:
        remover.start()
        assert lock.reached.wait(10)
        s.store.enqueue(QueueItem("Space Hunter", "snes", "Space Hunter (USA)", 5, "grabbed"))
    remover.join(10)
    assert not remover.is_alive()
    games = [row.game for row in s.queue]
    assert "Space Hunter" in games
    assert len(games) == 2, "the row it was asked to remove is gone"


def before_removal(monkeypatch, store, happens):
    """Do something after an action has picked its row and before it removes it."""
    remove = store.remove_queue_rows

    def interrupted(unwanted):
        monkeypatch.setattr(store, "remove_queue_rows", remove)
        happens()
        return remove(unwanted)

    monkeypatch.setattr(store, "remove_queue_rows", interrupted)


def test_a_row_already_removed_is_not_requested_again(tmp_path, monkeypatch):
    """Retry on a row something else just dealt with does not request it twice."""
    s = svc(tmp_path)
    s.queue = [failed("Super Metroid")]
    asked = []
    monkeypatch.setattr(s, "request", lambda game, platform: asked.append(game) or {"ok": True})
    before_removal(monkeypatch, s.store, lambda: s.store.set_queue([]))
    assert s.queue_action(0, "retry") == {"ok": False, "error": "no such queue item"}
    assert asked == []


@pytest.mark.parametrize("action", ["remove", "retry"])
def test_an_action_still_lands_when_its_search_fails_again_first(tmp_path, monkeypatch, action):
    """The newer failure is another object with the same id: the same row to the user."""
    s = svc(tmp_path)
    monkeypatch.setattr(s, "request", lambda game, platform: {"ok": True})
    row = s.store.enqueue_search_failure(failed("Super Metroid"))
    before_removal(monkeypatch, s.store,
                   lambda: s.store.enqueue_search_failure(failed("Super Metroid")))
    assert s.queue_action(-1, action, row.id)["ok"]
    assert s.queue == []


@pytest.mark.parametrize("allowed, platform", [(False, "snes"), (True, "no-such-platform")],
                         ids=["downloads-off", "unknown-platform"])
def test_a_retry_that_cannot_run_keeps_its_row(tmp_path, monkeypatch, allowed, platform):
    s = svc(tmp_path)
    monkeypatch.setattr(s, "downloads_allowed", lambda: allowed)
    row = QueueItem("Super Metroid", platform, "", 0, "failed")
    s.store.enqueue(row)
    out = s.queue_action(-1, "retry", row.id)
    assert not out["ok"] and out["error"] != "no such queue item"
    assert [kept.id for kept in Store(tmp_path / "s.json").queue] == [row.id]


def test_an_import_retry_on_a_row_that_has_gone_says_so(tmp_path, monkeypatch):
    s = svc(tmp_path)
    row = QueueItem("Super Metroid", "snes", "Super Metroid (USA)", 1, "import-failed")
    s.store.enqueue(row)
    find = s.store.queue_row

    def found_then_removed(row_id="", index=-1):
        monkeypatch.setattr(s.store, "queue_row", find)
        item = find(row_id, index)
        s.store.set_queue([])
        return item

    monkeypatch.setattr(s.store, "queue_row", found_then_removed)
    assert s.queue_action(-1, "retry", row.id) == {"ok": False, "error": "no such queue item"}


def failed(game):
    return QueueItem(game, "snes", "", 0, "failed")


@pytest.fixture
def api(tmp_path, monkeypatch):
    """A running service and a POST helper for its queue routes."""
    service = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "testkey"})
    monkeypatch.setattr(service, "downloads_allowed", lambda: True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/api/v1/queue"
    headers = {"X-Api-Key": "testkey"}

    def call(path="", body=None):
        if body is None:
            return requests.get(base + path, headers=headers, timeout=10).json()
        return requests.post(base + path, json=body, headers=headers, timeout=10).json()

    yield service, call
    server.shutdown()
    server.server_close()


def test_an_action_reaches_the_row_that_was_clicked_after_the_queue_moved(api):
    """A sweep drops an earlier row between drawing the page and the click."""
    service, call = api
    service.queue = [failed("Super Metroid"), failed("Mega Man X"), failed("Space Hunter")]
    clicked = call()["items"][1]
    service.queue_action(0, "remove")
    assert call("/action", {"id": clicked["id"], "action": "remove"})["ok"]
    assert [row["game"] for row in call()["items"]] == ["Space Hunter"]


def test_an_id_that_is_gone_never_falls_back_to_a_position(api):
    service, call = api
    service.queue = [failed("Super Metroid")]
    for path, extra in (("/action", {"action": "remove"}), ("/import-plan", {})):
        out = call(path, {"id": "gone", "index": 0, **extra})
        assert out["error"] == "no such queue item"
    assert call("/import-plan?id=gone&index=0")["error"] == "no such queue item"
    # The position is not even read when there is an id.
    assert call("/import-plan?id=gone&index=x")["error"] == "no such queue item"
    assert call("/action", {"id": "gone", "index": None, "action": "remove"})["error"] == "no such queue item"
    assert len(service.queue) == 1


def test_clients_that_send_a_position_still_work(api):
    """A page left open across the update, and scripts written before ids."""
    service, call = api
    service.queue = [failed("Super Metroid"), failed("Mega Man X")]
    assert call("/action", {"index": 1, "action": "remove"})["ok"]
    assert [row.game for row in service.queue] == ["Super Metroid"]
    assert not call("/action", {"index": 5, "action": "remove"})["ok"]
    assert not call("/action", {"action": "remove"})["ok"]


def test_a_search_that_fails_again_keeps_the_rows_id(tmp_path):
    """The newer failure takes the old row's place, so a click on it still lands."""
    s = svc(tmp_path)
    first = s.store.enqueue_search_failure(failed("Super Metroid"))
    second = s.store.enqueue_search_failure(failed("Super Metroid"))
    assert [row.id for row in s.queue] == [first.id] == [second.id]


def test_a_state_file_from_before_ids_loads_whole_and_keeps_them(tmp_path):
    """Updating gives every stored row an id and changes nothing else."""
    path = tmp_path / "s.json"
    old = Store(path, None)
    old.enqueue(QueueItem("Super Metroid", "snes", "Super Metroid (USA)", 3, "grabbed",
                          release_id="btih:" + "a" * 40, download_id="job-1",
                          import_intent={"mode": "single"}))
    old.enqueue(failed("Mega Man X"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    for row in raw["queue"]:
        del row["id"]
    path.write_text(json.dumps(raw), encoding="utf-8")

    updated = Store(path, None)
    ids = [row.id for row in updated.queue]
    assert all(ids) and len(set(ids)) == 2
    # A restart before anything is saved: an open page's ids still hold.
    assert [row.id for row in Store(path, None).queue] == ids
    assert json.loads(path.read_text(encoding="utf-8")) == raw, "loading writes nothing"
    assert [{k: v for k, v in row.items() if k != "id"}
            for row in updated.queue_rows()] == raw["queue"]
    updated.save()
    assert [row.id for row in Store(path, None).queue] == ids


def test_the_queue_page_sends_the_rows_id():
    """Every row button names its row by id, and so do the requests they make."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    start = ui.JS.index("RENDER.queue=async()=>{")
    queue_fn = ui.JS[start:ui.JS.index("RENDER.history=async()=>{", start)]
    script = """
const assert = require('assert');
const els = {}, buttons = {}, sent = [], busy = [];
const $ = sel => els[sel] || (els[sel] = {innerHTML: ''});
const esc = s => String(s ?? '');
const button = (key, value) => ({dataset: {[key]: value}});
for (const key of ['qplan', 'qresume', 'qretry', 'qremove']) buttons['[data-' + key + ']'] = [button(key, 'row-b')];
const document = {querySelectorAll: sel => buttons[sel] || []};
const RENDER = {};
const toast = () => {}, go = () => {}, refreshCounts = () => {};
const row = (id, game) => ({id, game, platform: 'snes', release: 'R', seeders: 1, state: 'failed',
                            can_preview_import: true, retained_torrent_hash: 'h'});
const j = async (url, opt) => {
  if (url === '/api/v1/queue') return {items: [row('row-a', 'A'), row('row-b', 'B')]};
  sent.push(opt ? JSON.parse(opt.body) : url);
  if (opt) busy.push(['qresume', 'qretry', 'qremove'].filter(key => buttons['[data-' + key + ']'][0].disabled));
  return {error: 'stop here'};
};
""" + queue_fn + """
(async () => {
  await RENDER.queue();
  for (const key of ['qplan', 'qresume', 'qretry', 'qremove'])
    assert($('#page').innerHTML.includes(`data-${key}="row-b"`), key);
  for (const key of ['qplan', 'qresume', 'qretry', 'qremove']) await buttons['[data-' + key + ']'][0].onclick();
  assert.deepStrictEqual(sent, ['/api/v1/queue/import-plan?id=row-b',
    {id: 'row-b', action: 'resume-retained'}, {id: 'row-b', action: 'retry'},
    {id: 'row-b', action: 'remove'}]);
  assert.deepStrictEqual(busy, [['qresume'], ['qretry'], ['qremove']], 'a button is off while its request runs');
  assert(Object.values(buttons).every(([b]) => !b.disabled));
  process.exit(0);
})().catch(err => { console.error(err); process.exit(1); });
"""
    res = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, timeout=15, check=False)
    assert res.returncode == 0, res.stderr
