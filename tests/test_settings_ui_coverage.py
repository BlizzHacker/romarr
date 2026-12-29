"""Check that server-read settings have an owner-facing control or a reason."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from romarr.app import ROMarr
from romarr.oidc import signature_verification_enabled
from romarr.store import DEFAULT_SETTINGS, Store
from romarr.ui import JS

# These server settings are intentionally not written by a generic form.
EXPLICIT_SETTINGS = {
    "bios_share_path": "Friends BIOS picker uses the validated /peer/bios-folder endpoint.",
    "download_clients": "Download Clients creates and edits client records individually.",
    "emulators_share_path": "Friends emulator picker uses the validated /peer/emulators-folder endpoint.",
    "hash_index": "Operator-only switch for the SHA-1 maintenance task.",
    "ignored_dlc": "Game DLC actions manage this list, not a raw settings edit.",
    "indexers": "Indexers creates and edits indexer records individually.",
    "oidc_verify_signature": "Read-only effective verification status; changes require server configuration.",
    "ready_to_play_after_transfer": "Friends uses /friends/emulators/source for the transfer toggle.",
}


def _configured_server_reads() -> set[str]:
    """Find statically named settings reads declared in the public store schema."""
    keys = set()
    for source in Path(__file__).resolve().parents[1].joinpath("romarr").glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            key = None
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get" and node.args
                    and ast.unparse(node.func.value).endswith("settings")):
                key = node.args[0]
            elif (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                  and ast.unparse(node.value).endswith("settings")):
                key = node.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                keys.add(key.value)
    return keys & DEFAULT_SETTINGS.keys()


def test_server_settings_have_a_control_or_explicit_reason():
    """A newly read public config key needs a UI or a documented exception."""
    keys = set(re.findall(r"(?:fld|chk|sel)\('([a-z_][a-z_0-9]*)'", JS))
    keys.update(re.findall(r'data-k="([a-z_][a-z_0-9]*)"', JS))
    # Release Profiles and Soundtracks use bespoke forms.
    keys.update(re.findall(r'\bpatch\.([a-z_][a-z_0-9]*)\s*=(?!=)', JS))
    keys.update(re.findall(r'([a-z_][a-z_0-9]*):\$\(\'#snd-', JS))
    assert "soundtrack_sources" in keys or "soundtrack_sources:['zophar','archive']" in JS
    keys.add("soundtrack_sources")
    assert not (_configured_server_reads() - keys - EXPLICIT_SETTINGS.keys())


def test_settings_persist_and_reject_bad_values_atomically(tmp_path):
    """The scoped forms can save false, zero, integers and a public link."""
    path = tmp_path / "romarr.json"
    store = Store(path)
    values = {"blocklist_failed_downloads": False, "stalled_timeout_minutes": 0,
              "collection_batch_interval_minutes": 23,
              "romm_public_url": "https://romm.example.com/romm"}
    store.update_settings(values)
    assert {k: Store(path).settings[k] for k in values} == values
    for bad in ({"collection_batch_interval_minutes": 0},
                {"collection_batch_interval_minutes": True},
                {"stalled_timeout_minutes": -1},
                {"blocklist_failed_downloads": "false"},
                {"romm_public_url": "https://user:password@romm.example.com"},
                {"romm_public_url": "file:///tmp/romm"}):
        with pytest.raises(ValueError):
            store.update_settings({"romm_public_url": "", **bad})
        assert store.settings["romm_public_url"] == values["romm_public_url"]


def test_oidc_read_only_status_uses_effective_environment_setting(tmp_path):
    """Configuration status and the OIDC verifier use the same default and override."""
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "config.json"),
                      "ROMARR_OIDC_VERIFY_SIGNATURE": "off"})
    assert not svc.safe_settings()["oidc_signature_verification_requested"]
    assert signature_verification_enabled({}, {}) is True
    assert signature_verification_enabled({"oidc_verify_signature": False}, {}) is False
    assert signature_verification_enabled({"oidc_verify_signature": False},
                                          {"ROMARR_OIDC_VERIFY_SIGNATURE": "on"}) is True
    assert 'data-k="oidc_verify_signature"' not in JS
    assert "chk('oidc_verify_signature'" not in JS
    assert "Warning: OIDC sign-in is blocked." in JS
    assert "ROMARR_OIDC_VERIFY_SIGNATURE=true" in JS
    assert "overrides saved settings" in JS


def _run_settings_harness(script: str):
    """Run a repository-owned JavaScript settings test with a fixed Node invocation."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the settings form harness")
    watchdog = r"""
const harnessTimer=setTimeout(()=>{
  console.error('Settings harness timed out');
  process.exit(1);
},5000);
const harnessComplete=()=>{clearTimeout(harnessTimer);console.log('settings-harness-complete');};
const harnessFailed=error=>{clearTimeout(harnessTimer);console.error(error);process.exitCode=1;};
"""
    result = subprocess.run([node, "-e", watchdog + script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1:] == ["settings-harness-complete"], result.stdout


def test_inline_config_serializes_only_its_controls():
    """Run the real submit handler to verify exact values and prevent cross-form writes."""
    helpers = JS[JS.index("const inlineConfig="):JS.index("const mapLines=")]
    _run_settings_harness(helpers + r"""
const assert=require('node:assert/strict');
const SETTINGS={}, calls=[], button={disabled:false};
let valid=false, updated;
const form={isConnected:true,querySelector:()=>button,reportValidity:()=>valid,
  querySelectorAll:()=>[
    {type:'checkbox',checked:false,dataset:{k:'blocklist_failed_downloads'}},
    {type:'number',valueAsNumber:0,dataset:{k:'stalled_timeout_minutes'}}
  ]};
const document={getElementById:id=>id==='download-handling-settings'?form:null};
const j=async(url,options)=>{
  assert.equal(url,'/api/v1/config'); assert.equal(options.method,'PUT');
  const patch=JSON.parse(options.body);calls.push(patch);
  return {...patch,unrelated:1};
};
const t=x=>x, toast=()=>{};
(async()=>{
  wireInlineConfig('download-handling-settings', saved=>updated=saved);
  await form.onsubmit({preventDefault(){}});
  assert.deepEqual(calls,[]);
  valid=true;
  await form.onsubmit({preventDefault(){}});
  const changed={blocklist_failed_downloads:false,stalled_timeout_minutes:0};
  assert.deepEqual(calls,[changed]);
  assert.deepEqual(SETTINGS,changed);
  assert.equal(updated.unrelated,1);
  assert.equal(button.disabled,false);
})().then(harnessComplete,harnessFailed);
""")


def test_settings_save_rejects_duplicate_writes_and_preserves_navigation():
    """Execute the shared settings handler against delayed and failed saves."""
    helpers = (JS[JS.index("const j="):JS.index("const esc=")]
               + JS[JS.index("async function loadI18n("):JS.index("let appProfile=")]
               + JS[JS.index("function syncRetroNav(){"):JS.index("const fld=")])
    _run_settings_harness(helpers + r"""
const assert=require('node:assert/strict');
const control={type:'checkbox',checked:true,dataset:{k:'retroachievements_compatibility'}};
const page={innerHTML:''}, save={disabled:false,isConnected:true};
const link={hidden:true}, calls=[], languageCalls=[], toasts=[];
let pageVersion=1, SETTINGS={ui_language:'en'}, I18N={language:'en'}, I18N_REQUEST=0;
const $=id=>id==='#page'?page:save;
const document={querySelectorAll:()=>[control],getElementById:()=>link,documentElement:{lang:'en'}};
const toast=message=>toasts.push(message), esc=x=>x,t=x=>x;
const applyI18n=()=>{}, watchI18n=()=>{};
const fetch=(url,options)=>{
  if(url.startsWith('/api/v1/i18n'))
    return new Promise((resolve,reject)=>languageCalls.push({resolve,reject,url}));
  assert.equal(url,'/api/v1/config');assert.equal(options.method,'PUT');
  return new Promise((resolve,reject)=>calls.push({resolve,reject,patch:JSON.parse(options.body)}));
};
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const response=(ok,body)=>({ok,json:async()=>body});
(async()=>{
  settingsPage('title','help','body');
  const first=save.onclick();
  assert.equal(save.disabled,true);
  const duplicate=save.onclick();
  assert.equal(calls.length,1);
  await duplicate;
  calls[0].resolve(response(false,{error:'Save failed'}));
  await first;
  assert.deepEqual(toasts,['Save failed']);
  assert.equal(save.disabled,false);
  assert.equal(link.hidden,true);
  const failed=save.onclick();
  calls[1].reject(new Error('network unavailable'));
  await failed;
  assert.equal(toasts.at(-1),'Could not save settings.');
  assert.equal(save.disabled,false);
  const second=save.onclick();
  assert.deepEqual(calls[2].patch,{retroachievements_compatibility:true});
  calls[2].resolve(response(true,{retroachievements_compatibility:true,ui_language:'en'}));
  await second;
  assert.equal(link.hidden,false);
  assert.equal(toasts.at(-1),'Saved');
  assert.equal(save.disabled,false);
  const third=save.onclick();
  calls[3].resolve(response(true,{retroachievements_compatibility:false,ui_language:'es'}));
  await third;
  assert.equal(save.disabled,false);
  assert.equal(link.hidden,true);
  assert.equal(SETTINGS.ui_language,'es');
  assert.equal(languageCalls.length,1);
  assert.equal(toasts.at(-1),'Saved');
  const fourth=save.onclick();
  calls[4].resolve(response(true,{retroachievements_compatibility:true,ui_language:'fr'}));
  await fourth;
  assert.equal(save.disabled,false);
  assert.equal(languageCalls.length,2);
  languageCalls[1].resolve(response(true,{language:'fr'}));
  await settle();
  languageCalls[0].resolve(response(true,{language:'es'}));
  await settle();
  assert.equal(document.documentElement.lang,'fr');
  const fifth=save.onclick();
  calls[5].resolve(response(true,{retroachievements_compatibility:true,ui_language:'de'}));
  await fifth;
  languageCalls[2].reject(new Error('translation unavailable'));
  await settle();
  assert.equal(SETTINGS.ui_language,'de');
  assert.equal(save.disabled,false);
  assert.equal(toasts.at(-1),'Saved');
  const stale=save.onclick();
  pageVersion++;save.isConnected=false;
  const before=toasts.length;
  calls[6].resolve(response(true,{retroachievements_compatibility:false,ui_language:'es'}));
  await stale;
  assert.equal(link.hidden,true);
  assert.equal(SETTINGS.ui_language,'es');
  languageCalls[3].resolve(response(true,{language:'es'}));
  await settle();
  assert.equal(document.documentElement.lang,'es');
  assert.equal(toasts.length,before);
})().then(harnessComplete,harnessFailed);
""")


def test_settings_routes_round_trip(tmp_path):
    """Persist changes through the same loopback routes used by the forms."""
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    import json
    from threading import Thread

    key = "test-key"
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "config.json"), "ROMARR_API_KEY": key})
    from romarr.app import make_handler
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    client = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)

    def request(method, path, data=None):
        """Read or update settings as an authenticated local client."""
        client.request(method, path, json.dumps(data) if data is not None else None,
                       {"Content-Type": "application/json", "X-Api-Key": key})
        response = client.getresponse()
        assert response.status == 200
        return json.loads(response.read())

    try:
        base = "/api/v1/config"
        updated = request("PUT", base, {"collection_batch_interval_minutes": 23,
                                        "blocklist_failed_downloads": False,
                                        "stalled_timeout_minutes": 0,
                                        "romm_public_url": "https://romm.example.org"})
        assert updated["blocklist_failed_downloads"] is False
        assert svc._collection_interval_minutes() == 23
        assert svc._romm_link_base("") == "https://romm.example.org"
        assert request("GET", base)["stalled_timeout_minutes"] == 0
        for kind, setting_name in (("bios", "bios_folder_setting"),
                                   ("emulators", "emulators_folder_setting")):
            path = tmp_path / kind
            path.mkdir()
            route = f"/api/v1/peer/{kind}-folder"
            assert request("POST", route, {"path": str(path)})["ok"]
            status = request("GET", "/api/v1/peer")
            assert status["peers"] == []
            assert status[setting_name] == str(path)
            assert not request("POST", route, {"path": str(path / "not-there")})["ok"]
            assert request("GET", "/api/v1/peer")[setting_name] == str(path)
        assert request("POST", "/api/v1/friends/emulators/source", {"ready_to_play": True})["ok"]
        assert request("GET", "/api/v1/peer")["ready_to_play"] is True
    finally:
        client.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=10)
