from pathlib import Path
"""The guide is optional, private, and safe to skip."""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from romarr import app
from romarr.app import ROMarr, make_handler


def service(tmp_path):
    return ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                   "ROMARR_API_KEY": "testkey"})


def test_first_run_guide_skip_survives_restart(tmp_path):
    svc = service(tmp_path)
    assert svc.setup_status()["suggested"]
    svc.finish_setup_guide("download")
    state = service(tmp_path).setup_status()
    assert not state["suggested"] and state["dismissed"]
    assert state["mode"] == "download"


@pytest.mark.parametrize("key", ["libraries", "download_clients", "indexers"])
def test_existing_configuration_is_not_forced_through_setup(tmp_path, key):
    svc = service(tmp_path)
    svc.store.put_item(key, {"type": "custom", "name": "Existing", "enable": False})
    assert not svc.setup_status()["suggested"]


def test_status_only_returns_safe_checklist_fields(tmp_path):
    svc = service(tmp_path)
    for key in ("libraries", "download_clients", "indexers"):
        svc.store.put_item(key, {
            "type": "custom", "name": "My service", "url": "http://private",
            "api_key": "do-not-expose-key", "password": "do-not-expose-password",
        })
    result = svc.setup_status()
    assert "do-not-expose" not in json.dumps(result)
    assert "http://private" not in json.dumps(result)
    assert set(result["libraries"][0]) == {"id", "name", "type", "enabled"}


def test_dat_validation_explains_missing_or_empty_folders(tmp_path):
    svc = service(tmp_path)
    assert "Choose the folder" in svc.setup_dats("")["error"]
    assert "not available to ROMarr" in svc.setup_dats(str(tmp_path / "missing"))["error"]
    assert not svc.store.settings.get("dat_path")
    folder = tmp_path / "empty"
    folder.mkdir()
    assert "No readable DATs" in svc.setup_dats(str(folder))["error"]


def test_dat_loader_applies_and_persists_optional_folder(tmp_path):
    svc = service(tmp_path)
    folder = tmp_path / "dats"
    folder.mkdir()
    (folder / "test.dat").write_text(
        '<datafile><header><name>Test</name></header><game name="Game">'
        '<rom name="Game.bin" size="1" crc="aa"/></game></datafile>')
    assert svc.setup_dats(str(folder))["loaded"] == 1
    assert svc.setup_status()["dat_games"] == 1
    assert service(tmp_path).store.settings["dat_path"] == str(folder)


@pytest.fixture
def server(tmp_path):
    svc = service(tmp_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", svc
    httpd.shutdown()
    httpd.server_close()


def request(base, path, method="GET", body=None, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["X-Api-Key"] = key
    req = urllib.request.Request(base + path, method=method, headers=headers,
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


@pytest.mark.parametrize("path,method,body", [
    ("/api/v1/setup/status", "GET", None),
    ("/api/v1/setup/complete", "POST", {"mode": "download"}),
    ("/api/v1/setup/dats", "POST", {"directory": "/private"}),
])
def test_setup_routes_require_authentication(server, path, method, body):
    base, svc = server
    assert request(base, path, method, body)[0] == 401
    assert not svc.store.settings.get("_setup_guide")


def test_gg_requestz_setup_only_reports_link_presence(server):
    base, svc = server
    url = "/api/v1/setup/status"
    status, data = request(base, url, key="testkey")
    assert status == 200 and data["ggrequestz_configured"] is False

    svc.ggrequestz_url = "https://requests.example.test/"
    before = dict(svc.store.settings)
    status, data = request(base, url, key="testkey")
    assert status == 200 and data["ggrequestz_configured"] is True
    assert "requests.example.test" not in json.dumps(data)
    assert "testkey" not in json.dumps(data)
    assert svc.store.settings == before


def test_gg_requestz_setup_detects_enabled_saved_companion_without_probing(server, monkeypatch):
    base, svc = server
    svc.ggrequestz_url = ""
    url = "/api/v1/setup/status"
    rows = [
        {"id": "disabled", "type": "ggrequestz", "enable": False, "url": "https://disabled.example.test/"},
        {"id": "blank", "type": "ggrequestz", "enable": True, "url": "  "},
        {"id": "other", "type": "romm", "enable": True, "url": "https://other.example.test/"},
    ]
    svc.store.settings["libraries"] = rows
    monkeypatch.setattr(svc, "ggrequestz", lambda: pytest.fail("setup must not probe GG Requestz"))
    status, data = request(base, url, key="testkey")
    assert status == 200 and data["ggrequestz_configured"] is False

    rows.append({"id": "enabled", "type": "ggrequestz", "enable": True,
                 "url": "https://requests.example.test/", "api_key": "sample-companion-key"})
    before = json.dumps(svc.store.settings, sort_keys=True)
    status, data = request(base, url, key="testkey")
    assert status == 200 and data["ggrequestz_configured"] is True
    assert "requests.example.test" not in json.dumps(data)
    assert "sample-companion-key" not in json.dumps(data)
    assert json.dumps(svc.store.settings, sort_keys=True) == before


def test_authenticated_guide_can_be_skipped_and_reopened(server):
    base, _ = server
    assert request(base, "/api/v1/setup/status", key="testkey")[1]["suggested"]
    assert request(base, "/api/v1/setup/complete", "POST", {"mode": "organize"},
                   "testkey") == (200, {"ok": True})
    assert request(base, "/api/v1/setup/status", key="testkey")[1]["dismissed"]


@pytest.mark.parametrize("env,host", [({}, "0.0.0.0"),
                                    ({"ROMARR_HOST": "127.0.0.1"}, "127.0.0.1"),
                                    ({"ROMARR_HOST": "0.0.0.0", "ROMARR_PRIVATE_ACCESS": "1"}, "127.0.0.1")])
def test_explicit_loopback_preserves_container_default(monkeypatch, env, host):
    """Keep the requested bind address and close the plugin with the server."""
    from romarr import arcade_punks, compressatorium_plugin, mdm_plugin, preinstalled_plugins

    for plugin in (arcade_punks, compressatorium_plugin, mdm_plugin):
        monkeypatch.setattr(plugin, "preinstall_in_background", lambda: None)
    monkeypatch.setattr(preinstalled_plugins, "preinstall_defaults_in_background", lambda: None)
    calls, lifecycle = [], []
    svc = SimpleNamespace(
        store=SimpleNamespace(recover_seerr_dispatches=lambda: None, close=lambda: None), library="/roms", lite_profile=False,
        load_dats_in_background=lambda: None,
        discord_bot=SimpleNamespace(start=lambda: lifecycle.append("start bot"),
                                    stop=lambda: lifecycle.append("stop bot")))
    monkeypatch.setattr(app, "ROMarr", lambda env, **kw: svc)
    monkeypatch.setattr(app, "ThreadingHTTPServer",
                        lambda address, handler: calls.append(address)
                        or SimpleNamespace(serve_forever=lambda: lifecycle.append("serve HTTP"),
                                           server_close=lambda: lifecycle.append("close HTTP")))
    monkeypatch.setattr(app.lan_discovery, "advertise", lambda *_args, **_kw: pytest.fail(
        "default-off discovery cannot invoke the provider"))
    app.serve(6868, env)
    assert calls == [(host, 6868)]
    assert lifecycle == ["start bot", "serve HTTP", "stop bot", "close HTTP"]

def test_existing_rom_path_skips_download_steps_and_finish_is_optional():
    import shutil
    import subprocess
    from romarr import ui

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js needed for the guide interaction check")
    start = ui.JS.index("const SETUP=")
    end = ui.JS.index("async function renderSetupQuickStart(", start)
    harness = r"""
const assert=require('assert');
const RENDER={},nodes={},ROUTE_ARGS=[],modes=['organize','download'].map(mode=>({dataset:{setupMode:mode}}));
const state={profile:'legacy',profile_source:'legacy',libraries:[],download_clients:[],indexers:[],dat_path:'',dat_loaded:0,hub_available:false,mode:'organize'};
const calls=[];
const $=selector=>nodes[selector]||(nodes[selector]={innerHTML:'',value:'',className:'',disabled:false});
const activePage='setup'; const document={querySelector:()=>null,querySelectorAll:selector=>selector==='[data-setup-mode]'?modes:[]};
const j=async(url,options)=>{calls.push([url,options]);return url.endsWith('/status')?state:{ok:true};};
const esc=x=>String(x??''); const fmt=x=>String(x); const toast=()=>{};
const go=page=>calls.push(['go',page]);
const editItem=()=>{};const addItem=()=>{};
"""
    checks = r"""
(async()=>{
 await RENDER.setup();
 assert($('#page').innerHTML.includes('I already have ROMs'));
 assert($('#page').innerHTML.includes('href="#setup/quick-start"'));
 assert(!$('#page').innerHTML.includes('3. Downloads'));
 assert($('#page').innerHTML.includes('id="setup-next" disabled'));
 $('#setup-next').onclick(); await new Promise(setImmediate);
 assert($('#page').innerHTML.includes('Welcome to ROMarr'));
 modes[0].onclick(); await new Promise(setImmediate);
 $('#setup-next').onclick(); await new Promise(setImmediate);
 assert($('#page').innerHTML.includes('Where should your ROMs live?'));
 $('#setup-next').onclick(); await new Promise(setImmediate);
 assert($('#page').innerHTML.includes('Add confidence and more sources'));
 assert(!calls.some(c=>c[0]==='/api/v1/setup/complete'));
 SETUP.step=0; await RENDER.setup();
 modes[1].onclick();await new Promise(setImmediate);
 assert($('#page').innerHTML.includes('3. Downloads'));
 $('#setup-dismiss').onclick();await new Promise(setImmediate);
 assert(calls.some(c=>c[0]==='/api/v1/setup/complete'));
 assert(calls.some(c=>c[0]==='go'&&c[1]==='library'));
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    profile_start = ui.JS.index("let appProfile=")
    profile_end = ui.JS.index("function sidebarSyncNav(", profile_start)
    result = subprocess.run([node, "-"], input=harness + ui.JS[profile_start:profile_end] + ui.JS[start:end] + checks, encoding="utf-8",
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("malformed", [False, True])
def test_failed_optional_dat_check_preserves_working_index_and_path(tmp_path, malformed):
    svc = service(tmp_path)
    working = tmp_path / "working-dats"
    working.mkdir()
    (working / "system.dat").write_text(
        '<datafile><header><name>Working</name></header><game name="Game">'
        '<rom name="Game.bin" size="1" crc="aa"/></game></datafile>')
    assert svc.setup_dats(str(working))["ok"]
    previous_index = svc.dats
    rejected = tmp_path / "other-dats"
    rejected.mkdir()
    if malformed:
        (rejected / "broken.dat").write_text("this is not a DAT")
    result = svc.setup_dats(str(rejected))
    assert result["ok"] is False
    assert svc.dats is previous_index
    assert svc.setup_status()["dat_loaded"] == 1
    assert svc.store.settings["dat_path"] == str(working)
    assert service(tmp_path).store.settings["dat_path"] == str(working)


@pytest.mark.parametrize("malformed", [False, True])
def test_failed_optional_dat_candidate_is_never_published(tmp_path, monkeypatch, malformed):
    svc = service(tmp_path)
    working = tmp_path / "working-dats"
    working.mkdir()
    (working / "system.dat").write_text(
        '<datafile><header><name>Working</name></header><game name="Game">'
        '<rom name="Game.bin" size="1" crc="aa"/></game></datafile>')
    assert svc.setup_dats(str(working))["ok"]
    rejected = tmp_path / "other-dats"
    rejected.mkdir()
    if malformed:
        (rejected / "broken.dat").write_text("this is not a DAT")
    publications = []
    assign = ROMarr.__setattr__

    def observe_assignment(instance, name, value):
        if instance is svc and name == "dats":
            publications.append(value)
        assign(instance, name, value)

    class ObservedSettings(dict):
        def __setitem__(self, key, value):
            if key == "dat_path":
                publications.append(value)
            super().__setitem__(key, value)

    svc.store.settings = ObservedSettings(svc.store.settings)
    monkeypatch.setattr(ROMarr, "__setattr__", observe_assignment)
    monkeypatch.setattr(svc, "reload_titled", lambda: pytest.fail(
        "failed DAT setup must not refresh unrelated state"))

    assert svc.setup_dats(str(rejected))["ok"] is False
    assert publications == [], "failed index/path must never become active, even temporarily"


def test_explicit_dat_selection_survives_environment_default_on_restart(tmp_path):
    seed, chosen = tmp_path / "environment-dats", tmp_path / "chosen-dats"
    for folder, name in [(seed, "Seed"), (chosen, "Chosen")]:
        folder.mkdir()
        (folder / "test.dat").write_text(
            '<datafile><header><name>' + name + '</name></header>'
            '<game name="Game"><rom name="Game.bin" size="1" crc="aa"/>'
            '</game></datafile>')
    env = {"ROMARR_DATA": str(tmp_path / "state.json"),
           "ROMARR_API_KEY": "testkey", "DAT_PATH": str(seed)}
    svc = ROMarr(env)
    svc.scheduler.stop()
    assert svc.dats.dats[0].name == "Seed"
    assert svc.setup_dats(str(chosen))["ok"]
    restarted = ROMarr(env)
    restarted.scheduler.stop()
    assert restarted.store.settings["dat_path"] == str(chosen)
    assert restarted.dats.dats[0].name == "Chosen"


def test_setup_quick_start_reads_current_and_legacy_status_and_ignores_stale_response():
    import shutil
    import subprocess
    from romarr import ui

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js needed for the guide interaction check")
    start = ui.JS.index("async function renderSetupQuickStart(current){")
    end = ui.JS.index("\nRENDER.collections=", start)
    harness = r"""
const assert=require('assert');
const RENDER={},nodes={},responses={};
const $=selector=>nodes[selector]||(nodes[selector]={innerHTML:''});
const j=async url=>responses[url]||{};
const esc=x=>String(x??''); const fmt=x=>String(x);
async function render(status,setup){
 responses['/api/v1/system/status']=status;
 responses['/api/v1/setup/status']=setup;
 responses['/api/v1/library']={items:[]};
 responses['/api/platforms']={platforms:[]};
 await renderSetupQuickStart(()=>true);
 assert($('#page').innerHTML.includes('<h3>Get Started</h3>'));
 return $('#page').innerHTML;
}
"""
    checks = r"""
(async()=>{
 const current=await render(
   {clients:[{configured:true,ok:true}],prowlarr:false},
   {download_clients:[{enabled:true}],indexers:[{type:'torznab',enabled:true}]});
 assert(current.split('>ready</span>').length-1===2,current);
 const legacy=await render(
   {qbittorrent:true,prowlarr:true,download_clients:0,indexers:0},{});
 assert(legacy.split('>ready</span>').length-1===2,legacy);
 const offline=await render(
   {clients:[{configured:true,ok:false}],prowlarr:false},
   {download_clients:[{enabled:true}],indexers:[{type:'torznab',enabled:false}]});
 assert(!offline.includes('>ready</span>'),offline);
 assert(offline.includes('href="#setup">Back to setup steps'));
 let active=true;
 const pending=renderSetupQuickStart(()=>active);
 active=false;
 $('#page').innerHTML='Other route';
 await pending;
 assert.equal($('#page').innerHTML,'Other route');

})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    result = subprocess.run([node, "-"], input=harness + ui.JS[start:end] + checks, encoding="utf-8",
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_lite_seeds_standalone_and_preserves_optional_library_choice(tmp_path, monkeypatch):
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    monkeypatch.setattr(ROMarr, "start_hash_seed", lambda self, **kwargs: {})
    lite = {"ROMARR_INSTALL_PROFILE": " Lite ", "LIBRARY_KIND": "",
            "LIBRARY_PATH": str(tmp_path / "roms"), "ROMM_URL": "https://library.example",
            "ROMM_API_TOKEN": "unused-credential", "ROMARR_DATA": str(tmp_path / "lite.json")}
    svc = ROMarr(lite)
    [library] = svc.store.list_items("libraries")
    assert library["type"] == "folder"
    assert library["url"] == library["api_key"] == ""
    assert svc.setup_status()["suggested"]

    svc = ROMarr({**lite, "ROMARR_DATA": str(tmp_path / "romm.json"), "LIBRARY_KIND": "romm"})
    [library] = svc.store.list_items("libraries")
    assert library["type"] == "romm"
    assert library["url"] == "https://library.example"


def test_guided_forge_preset_and_starter_pack_endpoints(tmp_path, monkeypatch):
    from romarr import hub, preinstalled_plugins

    calls = []
    monkeypatch.setattr(hub, "available", lambda: True)
    monkeypatch.setattr(
        hub,
        "connect_forge_presets",
        lambda presets, home=None: (calls.append(("presets", list(presets))), {"ok": True, "sources": [{"name": p, "status": "added"} for p in presets], "errors": []})[1],
    )
    monkeypatch.setattr(
        preinstalled_plugins,
        "preinstall_defaults",
        lambda home=None: {"archive-org": "installed", "homebrew": "installed"},
    )

    svc = service(tmp_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/hub/catalog/preset",
            data=json.dumps({"presets": ["romarr", "unofficial", "moveweight", "blizzhackers"]}).encode(),
            headers={"Content-Type": "application/json", "X-Api-Key": "testkey"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
        assert body["ok"] is True
        assert [s["name"] for s in body["sources"]] == ["romarr", "unofficial", "moveweight", "blizzhackers"]

        req2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/hub/starter-pack",
            data=b"{}",
            headers={"Content-Type": "application/json", "X-Api-Key": "testkey"},
            method="POST",
        )
        with urllib.request.urlopen(req2, timeout=10) as resp2:
            body2 = json.loads(resp2.read())
        assert body2["ok"] is True
        assert body2["results"]["archive-org"] == "installed"
    finally:
        srv.shutdown()
        srv.server_close()


def test_setup_wizard_explains_dmca_resilient_forges_and_guided_buttons():
    from romarr import ui

    html = Path("romarr/ui.py").read_text(encoding="utf-8")
    assert "setup-starter-plugins" in html
    assert "setup-community-forges" in html
    assert "self-hosted Git forges" in html
    assert "Unofficial-search-plugins" in html
    assert "romarr.app/#plugin-contact" in html
    assert "docs.romm.app/latest/Getting-Started/Quick-Start-Guide/" in html
    assert "github.com/rommapp/romm" in html


def test_profile_lifecycle_preserves_connections_and_never_enables_automation(tmp_path):
    svc = service(tmp_path)
    assert svc.setup_status()["profile"] == "legacy"
    assert svc.setup_status()["automatic_downloads"] is True
    folder = tmp_path / "games"
    folder.mkdir()
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(folder)})
    svc.store.put_item("indexers", {"type": "torznab", "name": "Kept", "api_key": "private",
                                    "enable": False})
    for profile, recommended in (("lite", "folder"), ("full", "romm")):
        result = svc.finish_setup_guide(profile=profile)
        assert result["profile"] == profile and result["profile_source"] == "saved"
        assert result["recommended_library_kind"] == recommended
        svc = service(tmp_path)
        assert svc.setup_status()["profile"] == profile
        assert svc.setup_status()["automatic_downloads"] is False
        assert svc.store.list_items("libraries")[0]["path"] == str(folder)
        indexer = svc.store.list_items("indexers")[0]
        assert indexer["api_key"] == "private" and indexer["enable"] is False
        assert not svc.store.list_items("download_clients")
    svc.finish_setup_guide(automatic_downloads=True)
    assert service(tmp_path).setup_status()["automatic_downloads"] is True


def test_environment_profile_is_explicit_and_does_not_destroy_saved_choice(tmp_path):
    svc = service(tmp_path)
    svc.finish_setup_guide(profile="lite", automatic_downloads=False)
    enforced = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                       "ROMARR_INSTALL_PROFILE": "  Full "})
    assert enforced.setup_status()["profile"] == "full"
    assert enforced.setup_status()["profile_source"] == "environment"
    assert enforced.setup_status()["automatic_downloads"] is False
    with pytest.raises(PermissionError):
        enforced.finish_setup_guide(profile="lite")
    assert service(tmp_path).setup_status()["profile"] == "lite"


def test_lite_automation_pauses_before_search_but_owner_manual_action_still_runs(tmp_path, monkeypatch):
    svc = service(tmp_path)
    svc.finish_setup_guide(profile="lite")
    svc.store.want("Example", "nes")
    calls = []
    monkeypatch.setattr(svc, "request", lambda *args: calls.append(args) or {"ok": True})
    assert not svc.search_missing(auto=True)["searched"]
    assert svc.rss_sync() == "Automatic downloads are off."
    assert svc._automatic_request("Example", "nes")["automation_disabled"]
    assert svc._automatic_grab(None, "Example", "nes")["automation_disabled"]
    assert svc.collection_tick()["message"] == "Automatic downloads are off."
    assert not calls
    assert svc.search_missing()["grabbed"] == 1
    assert calls == [("Example", "nes")]


def test_profile_post_validation_and_persistence_failure(server, monkeypatch):
    base, svc = server
    endpoint = "/api/v1/setup/complete"
    assert request(base, endpoint, "POST", {"profile": "lite"}, "testkey")[0] == 200
    for bad in ({"profile": "unknown"}, {"profile": []}, {"automatic_downloads": "false"}):
        assert request(base, endpoint, "POST", bad, "testkey")[0] == 400
    def fail(**kwargs):
        raise OSError("synthetic write failure")
    monkeypatch.setattr(svc.store, "save", fail)
    assert request(base, endpoint, "POST", {"profile": "full"}, "testkey")[0] == 503
    assert svc.setup_status()["profile"] == "lite"


def test_unofficial_hub_opt_in_adds_only_preset_through_http(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from romarr import hub, preinstalled_plugins
    from romarr.catalogue import PRIVATE_FORGE_CATALOGS

    svc = service(tmp_path)
    sources = []
    added = []
    monkeypatch.setattr(hub, "HOME", tmp_path)
    monkeypatch.setattr(hub, "available", lambda: True)
    def add_source(root, name, url):
        assert root == tmp_path
        added.append((name, url))
        sources.append(SimpleNamespace(name=name, location=url))
    monkeypatch.setattr(hub, "_import", lambda: (SimpleNamespace(
        read_sources=lambda root: list(sources), add_source=add_source), None))
    def unexpected_install(**kwargs):
        raise AssertionError("catalogue opt-in must never install plugins")
    monkeypatch.setattr(preinstalled_plugins, "preinstall_defaults", unexpected_install)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    req = urllib.request.Request(
        f"http://127.0.0.1:{srv.server_address[1]}/api/v1/hub/catalog/preset",
        data=b'{"presets":["unofficial"]}',
        headers={"Content-Type": "application/json", "X-Api-Key": "testkey"},
        method="POST",
    )
    try:
        for status in ("added", "present"):
            with urllib.request.urlopen(req, timeout=10) as resp:
                assert json.load(resp)["sources"] == [{
                    "name": "unofficial", "url": PRIVATE_FORGE_CATALOGS["unofficial"], "status": status}]
        assert added == [("unofficial", PRIVATE_FORGE_CATALOGS["unofficial"])]
        sources[0].location = "https://example.invalid/catalog.json"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=10)
        assert exc.value.code == 400
        assert "different URL" in json.load(exc.value)["error"]
        assert sources[0].location == "https://example.invalid/catalog.json"
        assert len(added) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_setup_plan_is_selectable_without_data_url_navigation():
    import html
    import re
    import shutil
    import subprocess
    from urllib.parse import unquote

    from romarr import ui

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js needed for the guide rendering check")
    start = ui.JS.index("function guidedRommSetup(")
    end = ui.JS.index("RENDER.setup=async()=>", start)
    esc_start = ui.JS.index("const esc=")
    # Extract the complete two-line escaping function used by the UI.
    esc_end = ui.JS.index("\n", ui.JS.index("[c]));", esc_start))
    result = subprocess.run(
        [node, "-"],
        input=ui.JS[esc_start:esc_end] + "\n" + ui.JS[start:end]
        + "\nconsole.log(guidedRommSetup(true, false));\n",
        encoding="utf-8", text=True, capture_output=True, check=True, timeout=10,
    )
    markup = result.stdout
    inline = re.search(r'<textarea [^>]+readonly[^>]*>(.*?)</textarea>', markup, re.S)
    download = re.search(r'href="data:text/plain;charset=utf-8,([^"]+)" download=', markup)
    assert inline and download
    assert html.unescape(inline.group(1)) == unquote(download.group(1))
    assert "RomM + ROM Hub: single-user Docker Compose setup" in inline.group(1)
    assert "Show Advanced" in markup and "GG Requestz Webhook" in markup
