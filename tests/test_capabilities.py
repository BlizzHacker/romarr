"""The capability directory: one searchable list of everything ROMarr can do.

Covers the data file, how setup is detected, how ROM Hub plugins (official,
community, local and newly published) become directory entries, search and
filters, one-step activation, the HTTP routes, and the platform rules
(Windows, macOS, Linux, Docker, Android).
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from romarr import capabilities as caps
from romarr.connectors import CONNECTORS
from romarr import hub
from romarr.ui import NAV, page

SOURCE = page()


def ctx(*, lists=None, settings=None, env=None, runtime=True, search=False, here="linux"):
    lists = lists or {}
    return caps.Context(settings=settings or {}, list_items=lambda key: lists.get(key, []),
                        env=env or {}, hub_runtime=runtime, hub_search=search, here=here)


def catalogue(*rows, runtime=True):
    return {"items": list(rows), "runtime": runtime}


def plugin(slug, **extra):
    row = {"slug": slug, "name": slug.title(), "description": f"The {slug} plugin",
           "capabilities": ["search"], "platforms": ["snes"], "origin": "official",
           "installed": False, "enabled": False}
    row.update(extra)
    return row


# -- the data file -----------------------------------------------------------

def test_every_feature_is_well_formed():
    rows = caps.builtin_features()
    assert len(rows) >= 60
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "feature ids must be unique"
    for row in rows:
        assert row["id"] == row["id"].lower() and " " not in row["id"], row["id"]
        assert row["name"].strip() and row["summary"].strip(), row["id"]
        assert row["group"] in caps.GROUPS, row["id"]
        assert set(row["os"]) == set(caps.OS_KEYS), row["id"]
        assert set(row["os"].values()) <= set(caps.SUPPORT), row["id"]


def test_every_feature_opens_a_page_that_exists():
    pages = {slug for _, items in NAV for slug, _, _ in items}
    for row in caps.builtin_features():
        assert row["page"] in pages or f"RENDER.{row['page']}=" in SOURCE, (
            f"{row['id']} opens '{row['page']}', which has no renderer")


def test_every_setup_check_uses_a_known_shape():
    known = {"list", "setting", "env", "builtin", "hub", "hub_search", "any", "all"}

    def walk(check):
        assert set(check) & known or not check, check
        for inner in (check.get("any") or []) + (check.get("all") or []):
            walk(inner)

    for row in caps.builtin_features():
        walk(row.get("setup") or {})


# -- setup detection ---------------------------------------------------------

def test_setup_checks():
    c = ctx(lists={"indexers": [{"type": "hydra"}]},
            settings={"dat_path": "/dats", "chat_agent": {"enabled": False}},
            env={"ROMM_URL": "http://romm"})
    assert caps.check_setup({}, c)
    assert caps.check_setup({"list": "indexers"}, c)
    assert not caps.check_setup({"list": "download_clients"}, c)
    assert caps.check_setup({"list": "indexers", "field": "type", "equals": "Hydra"}, c)
    assert not caps.check_setup({"list": "indexers", "field": "type", "equals": "newznab"}, c)
    assert caps.check_setup({"setting": "dat_path"}, c)
    assert not caps.check_setup({"setting": "chat_agent", "path": ["enabled"]}, c)
    assert caps.check_setup({"env": "ROMM_URL"}, c)
    assert not caps.check_setup({"env": "NOPE"}, c)
    assert caps.check_setup({"any": [{"env": "NOPE"}, {"list": "indexers"}]}, c)
    assert caps.check_setup({"all": [{"env": "ROMM_URL"}, {"list": "indexers"}]}, c)
    assert not caps.check_setup({"all": [{"env": "NOPE"}, {"list": "indexers"}]}, c)
    assert not caps.check_setup({"all": []}, c)
    assert caps.check_setup({"hub": True}, c)
    assert not caps.check_setup({"hub_search": True}, c)
    assert not caps.check_setup({"unknown": 1}, c)


@pytest.mark.parametrize("value", ["", "0", "false", "off", " no "])
def test_false_looking_env_values_are_not_set(value):
    assert not caps.check_setup({"env": "X"}, ctx(env={"X": value}))


def test_features_report_ready_or_needs_setup():
    items = caps.build(ctx(lists={"indexers": [{"type": "newznab"}]}))
    ready = [i for i in items if i["kind"] == "feature" and i["status"] == "ready"]
    todo = [i for i in items if i["kind"] == "feature" and i["status"] == "needs_setup"]
    assert ready and todo
    for item in ready:
        assert item["action"] == {"kind": "open", "page": item["page"], "label": "Open"}
    for item in todo:
        assert item["action"]["label"] == "Set up"


# -- plugins -----------------------------------------------------------------

def test_plugin_groups_follow_capabilities_and_fall_back_to_more():
    assert caps.plugin_groups(["search", "metadata"]) == ["find", "metadata"]
    assert caps.plugin_groups(["search", "search"]) == ["find"]
    assert caps.plugin_groups(["something-new"]) == ["more"]
    assert caps.plugin_groups([]) == ["more"]


def test_plugin_os_defaults_and_narrowing():
    default = caps.plugin_os({})
    assert default == {"windows": "yes", "macos": "yes", "linux": "yes",
                       "docker": "yes", "android": "server"}
    narrowed = caps.plugin_os({"os": ["linux", "docker"]})
    assert narrowed["windows"] == "no" and narrowed["linux"] == "yes"
    assert narrowed["android"] == "server"


@pytest.mark.parametrize("row,status,kind,label", [
    (plugin("a"), "not_installed", "activate", "Install"),
    (plugin("a", key_required=True), "not_installed", "activate", "Install · key needed"),
    (plugin("a", installed=True), "disabled", "activate", "Turn on"),
    (plugin("a", installed=True, enabled=True), "on", "configure", "Set up"),
    (plugin("a", installed=True, broken=True), "broken", "activate", "Repair"),
    (plugin("a", runnable=False), "server_only", "none", "Runs on your ROMarr server"),
])
def test_plugin_status_and_action(row, status, kind, label):
    (item,) = caps.plugin_entries(catalogue=catalogue(row), live=None)
    assert item["status"] == status
    assert item["action"]["kind"] == kind and item["action"]["label"] == label


@pytest.mark.parametrize("origin,kind", [
    ("official", "official"), ("catalogue", "community"), ("local", "local"), (None, "local")])
def test_plugin_kind_comes_from_origin(origin, kind):
    (item,) = caps.plugin_entries(catalogue=catalogue(plugin("a", origin=origin)), live=None)
    assert item["kind"] == kind


def test_newly_published_official_plugins_are_added_once():
    live = [plugin("a"), plugin("brand-new", capabilities=["metadata"])]
    items = caps.plugin_entries(catalogue=catalogue(plugin("a")), live=live)
    assert [i["slug"] for i in items] == ["a", "brand-new"]
    new = items[1]
    assert new["new"] is True and new["kind"] == "official"
    assert new["status"] == "not_installed" and new["group"] == "metadata"
    assert items[0]["new"] is False


def test_android_lists_plugins_but_leaves_running_them_to_a_server():
    rows = catalogue(plugin("a", installed=True, enabled=True), runtime=False)
    items = caps.build(ctx(runtime=False, here="android"), catalogue=rows,
                       live=[plugin("ignored")])
    plugins = [i for i in items if i["id"].startswith("plugin:")]
    assert [p["slug"] for p in plugins] == ["a"], "no live entries without a runtime"
    assert plugins[0]["status"] == "server_only"
    assert plugins[0]["works_here"] is True  # reachable through a server


def test_works_here_follows_the_install():
    rows = catalogue(plugin("a", os=["linux"]))
    on_linux = caps.find(caps.build(ctx(here="linux"), catalogue=rows), "plugin:a")
    on_windows = caps.find(caps.build(ctx(here="windows"), catalogue=rows), "plugin:a")
    assert on_linux["works_here"] and not on_windows["works_here"]


@pytest.mark.parametrize("env,expected", [
    ({"ROMARR_ANDROID": "1"}, "android"),
    ({"ROMARR_DOCKER": "1"}, "docker"),
])
def test_this_install(env, expected):
    assert caps.this_install(env) == expected


def test_builtin_plugin_is_listed_and_can_be_turned_on():
    items = caps.build(ctx())
    builtin = caps.find(items, "builtin:handheld-sync")
    assert builtin and builtin["status"] in ("on", "off")
    assert builtin["group"] == "devices"


# -- search and filters ------------------------------------------------------

@pytest.fixture
def items():
    rows = catalogue(
        plugin("snes-search", capabilities=["search"], platforms=["snes"]),
        plugin("cover-art", capabilities=["metadata", "assets"], platforms=["psx"],
               origin="catalogue", installed=True, enabled=True),
        plugin("local-thing", origin="local", installed=True))
    return caps.build(ctx(lists={"indexers": [{}]}), catalogue=rows)


def test_search_needs_every_word(items):
    found = [i["id"] for i in caps.search(items, "cover art")]
    assert "plugin:cover-art" in found and "plugin:snes-search" not in found
    assert caps.search(items, "cover zzzz") == []


def test_filters(items):
    assert {i["id"] for i in caps.search(items, kind="community")} == {"plugin:cover-art"}
    plugin_ids = {i["id"] for i in caps.search(items, kind="plugin")}
    from romarr import builtin_plugins as bp
    expected_connectors = {f"builtin:{connector.slug}" for connector in CONNECTORS.values()}
    expected_builtins = {f"builtin:{slug}" for slug in bp.PLUGINS}
    assert expected_connectors <= expected_builtins
    assert {"builtin:handheld-sync", "builtin:attract-mode", "builtin:mister",
            "builtin:mame", "builtin:analogue-pocket"} <= expected_builtins
    assert plugin_ids == ({"plugin:snes-search", "plugin:cover-art", "plugin:local-thing"}
                          | expected_builtins)
    unofficial = {i["id"] for i in caps.search(items, kind="unofficial")}
    assert unofficial == {"plugin:cover-art", "plugin:local-thing"}
    assert {i["id"] for i in caps.search(items, platform="psx")} == {"plugin:cover-art"}
    assert all(i["group"] == "metadata" or "metadata" in i["groups"]
               for i in caps.search(items, group="metadata"))
    ready = caps.search(items, status="ready")
    assert ready and all(i["status"] in ("ready", "on") for i in ready)
    todo = caps.search(items, status="todo")
    assert todo and not any(i["status"] in ("ready", "on") for i in todo)
    assert all(i["os"].get("android") != "no" for i in caps.search(items, os_key="android"))


def test_facets_and_summary_count_everything(items):
    facets = caps.facets(items)
    assert facets and isinstance(facets, dict)
    summary = caps.summary(items)
    assert json.dumps(summary)  # plain data for the API
    assert len(items) == len({i["id"] for i in items}), "ids are unique across kinds"


# -- activation --------------------------------------------------------------

@pytest.mark.parametrize("row", [
    plugin("not-installed"), plugin("disabled", installed=True, enabled=False),
    plugin("broken", installed=True, broken=True),
])
def test_plugin_mutations_stay_in_the_hub(row, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Capabilities must not mutate ROM Hub")
    for key in ("install", "enable", "repair_plugin"):
        monkeypatch.setattr(hub, key, unexpected)
    item = caps.plugin_entries(catalogue=catalogue(row), live=None)[0]
    assert caps.activate(item, turn_on_builtin=unexpected)["next"] == {"page": "hub"}


def test_capability_hub_listing_skips_operator_remote_sources(monkeypatch):
    from types import SimpleNamespace
    local = SimpleNamespace(remote=False)
    remote = SimpleNamespace(remote=True)
    def load_all(home, *, sources):
        assert sources == [local]
        return SimpleNamespace(entries=[])
    package = SimpleNamespace(read_sources=lambda home: [local, remote], load_all=load_all)
    monkeypatch.setattr(hub, "_import", lambda: (package, object()))
    monkeypatch.setattr(hub, "_inspect_registry", lambda registry: ({}, {}))
    assert hub.plugins(local_only=True)["items"] == []


def test_live_preview_uses_fixed_origin_and_caches(monkeypatch):
    calls = []
    def fetch(url):
        calls.append(url)
        return {"plugins": [plugin("brand-new")]}
    monkeypatch.setattr(caps, "_live_state", {})
    assert [r["slug"] for r in caps.live_official(fetch)] == ["brand-new"]
    assert caps.live_official(fetch)
    assert calls == [hub.OFFICIAL_CATALOGUE_URL]


def test_live_preview_negatively_caches_failures(monkeypatch):
    calls = []
    def fetch(url):
        calls.append(url)
        raise OSError("offline")
    monkeypatch.setattr(caps, "_live_state", {})
    assert caps.live_official(fetch) == [] and caps.live_official(fetch) == []
    assert len(calls) == 1


@pytest.mark.parametrize(("status", "chunks"), [(302, []), (200, [b"x" * (1024 * 1024 + 1)])])
def test_live_preview_fetch_applies_redirect_and_size_policy(status, chunks, monkeypatch):
    import requests
    class Response:
        status_code = status
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def iter_content(self, size): return iter(chunks)
    def get(url, **kwargs):
        assert url == hub.OFFICIAL_CATALOGUE_URL
        assert kwargs == {"allow_redirects": False, "stream": True, "timeout": (4, 3)}
        return Response()
    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(ValueError):
        caps._read_live_catalogue(hub.OFFICIAL_CATALOGUE_URL)


# -- HTTP --------------------------------------------------------------------

@pytest.fixture
def server(tmp_path, monkeypatch):
    from romarr.app import ROMarr, make_handler

    rows = catalogue(plugin("snes-search"), plugin("cover-art", installed=True, enabled=True))
    def local_plugins(*, local_only):
        assert local_only
        return rows
    monkeypatch.setattr(hub, "plugins", local_plugins)
    monkeypatch.setattr(hub, "searchable_plugins", lambda *a, **k: [])
    monkeypatch.setattr(caps, "live_official", lambda fetch=None: [plugin("brand-new")])
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(url, body=None, key="k"):
    request = urllib.request.Request(url, method="POST" if body is not None else "GET")
    if key:
        request.add_header("X-Api-Key", key)
    if body is not None:
        request.add_header("Content-Type", "application/json")
        request.data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_the_directory_needs_a_key(server):
    code, _ = call(server + "/api/v1/capabilities", key=None)
    assert code == 401


def test_the_directory_lists_features_and_plugins(server):
    code, data = call(server + "/api/v1/capabilities")
    assert code == 200
    ids = {i["id"] for i in data["items"]}
    assert {"plugin:snes-search", "plugin:cover-art"} <= ids
    assert "plugin:brand-new" not in ids
    assert any(i.startswith("feature:") for i in ids)
    assert data["matched"] == len(data["items"]) and data["here"] in caps.OS_KEYS
    assert data["os_labels"] == caps.OS_LABELS


def test_the_directory_explicit_live_preview(server):
    code, data = call(server + "/api/v1/capabilities?live=1")
    assert code == 200 and "plugin:brand-new" in {i["id"] for i in data["items"]}
    assert call(server + "/api/v1/capabilities/activate", {"id": "plugin:brand-new"})[0] == 404
    assert call(server + "/api/v1/capabilities/activate", {"id": "plugin:snes-search"}, key=None)[0] == 401


def test_the_directory_filters(server):
    code, data = call(server + "/api/v1/capabilities?q=cover&kind=plugin")
    assert code == 200 and [i["id"] for i in data["items"]] == ["plugin:cover-art"]
    code, data = call(server + "/api/v1/capabilities?live=0&kind=plugin")
    assert "plugin:brand-new" not in {i["id"] for i in data["items"]}


@pytest.mark.parametrize("ident,code", [
    ("", 400), ("plugin:../etc", 400), ("plugin:Upper", 400), ("plugin:nope", 404)])
def test_activate_validates_the_id(server, ident, code):
    assert call(server + "/api/v1/capabilities/activate", {"id": ident})[0] == code


def test_activate_an_enabled_plugin_opens_its_settings(server):
    code, data = call(server + "/api/v1/capabilities/activate", {"id": "plugin:cover-art"})
    assert code == 200 and data["next"] == {"configure": "cover-art"}


def test_activate_a_feature_names_its_page(server):
    feature = caps.builtin_features()[0]
    code, data = call(server + "/api/v1/capabilities/activate",
                      {"id": "feature:" + feature["id"]})
    assert code == 200 and data["next"] == {"page": feature["page"]}


# -- the page ----------------------------------------------------------------

def test_the_page_is_in_the_nav_and_quick_launch():
    assert ("capabilities", "All Capabilities", None) in [i for _, items in NAV for i in items]
    assert "RENDER.capabilities=" in SOURCE
    assert "go('capabilities')" in SOURCE
    assert "/api/v1/capabilities/activate" in SOURCE

def test_android_directory_reports_embedded_runtime_without_overclaiming():
    rows = catalogue(plugin("native"), plugin("remote", runnable=False),
                     plugin("linux-only", os=["linux"]))
    items = caps.build(ctx(runtime=True, here="android"), catalogue=rows,
                       live=[plugin("new-official")])
    native = caps.find(items, "plugin:native")
    assert native["os"]["android"] == "yes"
    assert "can host supported plugins" in native["android_note"]
    for slug in ("remote", "linux-only", "new-official"):
        item = caps.find(items, "plugin:" + slug)
        assert item["os"]["android"] == "server"
        assert "through a ROMarr server" in item["android_note"]


def test_retroachievements_compatibility_needs_the_switch_and_the_key():
    row = next(r for r in caps.builtin_features() if r["id"] == "retroachievements-compatibility")
    on = {"retroachievements_compatibility": True}
    assert not caps.check_setup(row["setup"], ctx(settings=on, env={})), "the switch alone"
    assert not caps.check_setup(row["setup"], ctx(env={"ROMARR_RETROACHIEVEMENTS_API_KEY": "x"})), "the key alone"
    assert caps.check_setup(row["setup"], ctx(settings=on, env={"ROMARR_RETROACHIEVEMENTS_API_KEY": "x"}))
