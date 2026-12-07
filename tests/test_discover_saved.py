"""Saved Discover filters: a named set of Discover choices kept in settings."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from romarr import discover_saved as ds
from romarr.app import ROMarr, make_handler


def test_normalize_keeps_known_fields_and_strips_the_rest():
    entry = ds.normalize("  Cozy RPGs\n", {
        "mode": "library", "shelf": "by-genre", "genre": "Role-playing\x07",
        "platform": "", "sort": "rating", "q": "", "extra": "<script>"})
    assert entry == {"name": "Cozy RPGs", "mode": "library", "shelf": "by-genre",
                     "genre": "Role-playing", "platform": "", "sort": "rating", "q": ""}


@pytest.mark.parametrize("name,raw,message", [
    ("", {}, "name"),
    ("x", "shelf", "object"),
    ("x", {"mode": "cloud"}, "mode"),
    ("x", {"mode": "library", "shelf": "scene"}, "library shelf"),
    ("x", {"mode": "web", "shelf": "platform", "platform": "../etc"}, "slug"),
    ("x", {"mode": "web", "shelf": "platform", "sort": "random"}, "sort"),
])
def test_normalize_refuses_values_discover_cannot_show(name, raw, message):
    with pytest.raises(ValueError, match=message):
        ds.normalize(name, raw)


def test_save_replaces_by_name_ignoring_case_and_delete_removes():
    settings = {ds.SETTING_KEY: []}
    settings[ds.SETTING_KEY] = ds.save(settings, "Switch", {"mode": "web", "shelf": "platform", "platform": "switch"})
    settings[ds.SETTING_KEY] = ds.save(settings, "switch", {"mode": "web", "shelf": "platform", "platform": "switch", "sort": "rating"})
    assert [(e["name"], e["sort"]) for e in ds.listing(settings)] == [("switch", "rating")]
    settings[ds.SETTING_KEY] = ds.delete(settings, "SWITCH")
    assert ds.listing(settings) == []
    with pytest.raises(KeyError):
        ds.delete(settings, "Switch")


def test_listing_drops_entries_that_no_longer_validate():
    settings = {ds.SETTING_KEY: [{"name": "ok", "mode": "web", "shelf": "new"},
                                 {"name": "bad", "mode": "web", "shelf": "gone"}, "junk"]}
    assert [e["name"] for e in ds.listing(settings)] == ["ok"]


def test_save_is_capped():
    settings = {ds.SETTING_KEY: [{"name": f"f{i}", "mode": "web", "shelf": "new"}
                                 for i in range(ds.MAX_SAVED)]}
    with pytest.raises(ValueError, match="At most"):
        ds.save(settings, "one more", {"mode": "web", "shelf": "new"})
    # Replacing an existing name is still allowed at the cap.
    assert len(ds.save(settings, "f0", {"mode": "web", "shelf": "popular"})) == ds.MAX_SAVED


@pytest.fixture
def server(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", service, tmp_path / "s.json"
    httpd.shutdown()
    httpd.server_close()


def call(base, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST" if data else "GET")
    req.add_header("X-Api-Key", "k")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_route_saves_lists_persists_and_deletes(server):
    base, svc, data_file = server
    assert call(base, "/api/v1/discover/saved") == (200, {"items": [], "max": ds.MAX_SAVED})
    code, out = call(base, "/api/v1/discover/saved", {
        "name": "GameCube by rating",
        "filter": {"mode": "web", "shelf": "platform", "platform": "gc", "sort": "rating"}})
    assert code == 200, out
    assert [e["name"] for e in out["items"]] == ["GameCube by rating"]
    assert json.loads(Path(data_file).read_text())["settings"][ds.SETTING_KEY][0]["platform"] == "gc"
    code, out = call(base, "/api/v1/discover/saved", {"name": "gamecube BY rating", "delete": True})
    assert code == 200 and out["items"] == []
    assert call(base, "/api/v1/discover/saved", {"name": "gone", "delete": True})[0] == 404


def test_route_refuses_a_bad_filter_without_saving(server):
    base, svc, _ = server
    code, out = call(base, "/api/v1/discover/saved", {"name": "x", "filter": {"mode": "web", "shelf": "nope"}})
    assert code == 400 and "web shelf" in out["error"]
    assert svc.store.settings[ds.SETTING_KEY] == []
