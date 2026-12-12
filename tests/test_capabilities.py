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
from types import SimpleNamespace

import pytest

from romarr import capabilities as caps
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
    known = {"list", "setting", "env", "builtin", "hub", "hub_search", "any"}

    def walk(check):
        assert set(check) & known or not check, check
        for inner in check.get("any") or []:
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
    assert plugin_ids == {"plugin:snes-search", "plugin:cover-art", "plugin:local-thing",
                          "builtin:handheld-sync"}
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

class FakeHub:
    def __init__(self, **fail):
        self.calls = []
        self.fail = fail

    def _answer(self, name, slug=None):
        self.calls.append((name, slug))
        if name in self.fail:
            return {"ok": False, "err": self.fail[name]}
        return {"ok": True}

    def install(self, slug):
        return self._answer("install", slug)

    def enable(self, slug):
        return self._answer("enable", slug)

    def repair_plugin(self, slug):
        return self._answer("repair", slug)

    def follow_official_catalogue(self):
        return self._answer("follow")


def item_for(row, *, live=False):
    entries = caps.plugin_entries(catalogue=catalogue() if live else catalogue(row),
                                  live=[row] if live else None)
    return entries[0]


def test_activate_installs_then_turns_on():
    fake = FakeHub()
    out = caps.activate(item_for(plugin("a")), turn_on_builtin=None, hub_module=fake)
    assert out == {"ok": True, "id": "plugin:a", "next": {"configure": "a"}}
    assert fake.calls == [("install", "a"), ("enable", "a")]


def test_activate_follows_the_live_catalogue_for_new_plugins():
    fake = FakeHub()
    out = caps.activate(item_for(plugin("fresh"), live=True), turn_on_builtin=None,
                        hub_module=fake)
    assert out["ok"] and fake.calls[0] == ("follow", None)


def test_activate_reports_a_failed_follow():
    fake = FakeHub(follow="clash")
    fake.follow_official_catalogue = lambda: {"ok": False, "error": "clash"}
    out = caps.activate(item_for(plugin("fresh"), live=True), turn_on_builtin=None,
                        hub_module=fake)
    assert out == {"ok": False, "id": "plugin:fresh", "error": "clash"}


def test_activate_warns_when_install_works_but_enable_does_not():
    fake = FakeHub(enable="nope")
    out = caps.activate(item_for(plugin("a")), turn_on_builtin=None, hub_module=fake)
    assert out["ok"] and "could not be turned on" in out["warning"]


def test_activate_reports_install_errors():
    fake = FakeHub(install="no network")
    out = caps.activate(item_for(plugin("a")), turn_on_builtin=None, hub_module=fake)
    assert out == {"ok": False, "id": "plugin:a", "error": "no network"}


@pytest.mark.parametrize("row,call", [
    (plugin("a", installed=True), ("enable", "a")),
    (plugin("a", installed=True, broken=True), ("repair", "a")),
])
def test_activate_turns_on_or_repairs(row, call):
    fake = FakeHub()
    assert caps.activate(item_for(row), turn_on_builtin=None, hub_module=fake)["ok"]
    assert fake.calls == [call]


def test_activate_does_nothing_for_an_enabled_plugin():
    fake = FakeHub()
    out = caps.activate(item_for(plugin("a", installed=True, enabled=True)),
                        turn_on_builtin=None, hub_module=fake)
    assert out["next"] == {"configure": "a"} and fake.calls == []


def test_activate_refuses_on_android():
    out = caps.activate(item_for(plugin("a", runnable=False)), turn_on_builtin=None,
                        hub_module=FakeHub())
    assert not out["ok"] and "ROMarr server" in out["error"]


def test_activate_feature_and_builtin():
    items = caps.build(ctx())
    feature = next(i for i in items if i["kind"] == "feature")
    assert caps.activate(feature, turn_on_builtin=None)["next"] == {"page": feature["page"]}
    builtin = dict(caps.find(items, "builtin:handheld-sync"), status="off")
    turned = []
    out = caps.activate(builtin, turn_on_builtin=turned.append)
    assert out["ok"] and turned == ["handheld-sync"]


# -- the live catalogue ------------------------------------------------------

def test_live_official_remembers_a_failure(monkeypatch):
    calls = []

    def fake(fetch=None):
        calls.append(1)
        return {"error": "offline"}

    monkeypatch.setattr(hub, "official_catalogue", fake)
    monkeypatch.setitem(caps._live_state, "failed_at", 0.0)
    assert caps.live_official() == [] and caps.live_official() == []
    assert len(calls) == 1, "a failed read is not retried at once"


def test_live_official_returns_items(monkeypatch):
    monkeypatch.setattr(hub, "official_catalogue", lambda fetch=None: {"items": [plugin("x")]})
    monkeypatch.setitem(caps._live_state, "failed_at", 0.0)
    assert [r["slug"] for r in caps.live_official()] == ["x"]


# -- hub.follow_official_catalogue ------------------------------------------

def fake_sources(existing):
    added = []
    module = SimpleNamespace(
        read_sources=lambda root: existing,
        add_source=lambda root, name, url: added.append((name, url)))
    return module, added


def test_follow_adds_the_live_source_once(monkeypatch, tmp_path):
    module, added = fake_sources([])
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(hub, "_import", lambda: (module, None))
    assert hub.follow_official_catalogue(home=tmp_path) == {"ok": True, "status": "added"}
    assert added == [(hub.OFFICIAL_LIVE_SOURCE, hub.OFFICIAL_CATALOGUE_URL)]


def test_follow_is_a_no_op_when_present(monkeypatch, tmp_path):
    present = SimpleNamespace(name=hub.OFFICIAL_LIVE_SOURCE, location=hub.OFFICIAL_CATALOGUE_URL)
    module, added = fake_sources([present])
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(hub, "_import", lambda: (module, None))
    assert hub.follow_official_catalogue(home=tmp_path)["status"] == "present"
    assert added == []


def test_follow_refuses_a_name_that_points_elsewhere(monkeypatch, tmp_path):
    other = SimpleNamespace(name=hub.OFFICIAL_LIVE_SOURCE, location="https://evil.example/x.json")
    module, added = fake_sources([other])
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(hub, "_import", lambda: (module, None))
    out = hub.follow_official_catalogue(home=tmp_path)
    assert not out["ok"] and "rom-hub catalog remove" in out["error"] and added == []


def test_follow_needs_rom_hub(monkeypatch, tmp_path):
    monkeypatch.setattr(hub, "available", lambda: False)
    assert not hub.follow_official_catalogue(home=tmp_path)["ok"]


# -- HTTP --------------------------------------------------------------------

@pytest.fixture
def server(tmp_path, monkeypatch):
    from romarr.app import ROMarr, make_handler

    rows = catalogue(plugin("snes-search"), plugin("cover-art", installed=True, enabled=True))
    monkeypatch.setattr(hub, "plugins", lambda *a, **k: rows)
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
    assert {"plugin:snes-search", "plugin:cover-art", "plugin:brand-new"} <= ids
    assert any(i.startswith("feature:") for i in ids)
    assert data["matched"] == len(data["items"]) and data["here"] in caps.OS_KEYS
    assert data["os_labels"] == caps.OS_LABELS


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
