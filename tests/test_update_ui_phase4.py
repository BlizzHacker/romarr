"""Rendered System Update and cross-page state regressions for Part 4.

The Node fixture executes the shipped renderer with a small DOM stub. It does
not claim screenshot, layout, browser-engine, Docker or live-service coverage.
"""
import json
import re
import shutil
import subprocess

import pytest

from romarr import ui


def _node(script: str, payload: dict) -> str:
    """Run first-party UI logic in Node without a network or application server."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable; rendered UI regression not executed")
    result = subprocess.run(
        [node, "-", json.dumps(payload)],
        input=script, capture_output=True, encoding="utf-8", timeout=25, check=False,
    )
    assert result.returncode == 0, result.stderr[:1600]
    return result.stdout.strip()


def _helpers() -> str:
    """Select exactly the installed shared presentation helpers."""
    start = ui.JS.index("/* Present only verified backend identity")
    stop = ui.JS.index("RENDER.stats=async()=>", start)
    return ui.JS[start:stop]


_BASE = r"""
globalThis.crypto ??= require('node:crypto').webcrypto;
const data=JSON.parse(process.argv[2]);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const root={innerHTML:'',dataset:{romarrUpdateMethod:data.install_marker}}, controls={};
const RENDER={};
const j=async()=>data;
let updateResponseStatus=200;
let commandResponseStatus=200;
// Mock only the Update page's known endpoints without using Node's network fetch.
const fetch=async(url,options)=>{
  if(!['/api/v1/update','/api/v1/command','/api/v1/config','/api/v1/update/pr',
    '/api/v1/update/pr/apply','/api/v1/update/pr/restore','/api/v1/update/prs',
    '/api/v1/update/lxc/check','/api/v1/update/lxc/apply','/api/v1/update/pr-preview/check'].includes(url)
      &&!url.startsWith('/api/v1/update/releases?channel=')
      &&!/^\/api\/v1\/update\/prs\?page=[1-9][0-9]*$/.test(url)){
    throw Error('Unexpected fetch: '+url);
  }
  const body=await j(url,options);
  const status=url==='/api/v1/update'?updateResponseStatus:commandResponseStatus;
  return {ok:status>=200&&status<300,status,json:async()=>body};
};
const setTimeout=()=>{};
const controlOwners={
    '#up-check':'#up-check-button','#up-apply':'#up-update-actions',
    '#up-status-retry':'#up-update-actions','#up-preview-retry':'#up-update-actions','#up-preview-dismiss':'#up-update-actions',
    '#up-plugins':'#up-plugin-panel','#up-pr-restore':'#up-active-preview','#up-pr-apply':'#up-pr-result','#up-pr-ack':'#up-pr-result'
};
const $=selector=>{
  if(selector==='#page')return root;
  const owner=controlOwners[selector];
  const panel=controls[owner];
  const markup=panel?.innerHTML??root.innerHTML;
  const id='id="'+selector.slice(1)+'"';
  const found=markup.indexOf(id);
  if(owner&&found===-1){
    delete controls[selector];
    return null;
  }
  const tag=found===-1?'':markup.slice(markup.lastIndexOf('<',found),markup.indexOf('>',found));
  if(!controls[selector]){
    const children=Object.keys(controlOwners).filter(child=>controlOwners[child]===selector);
    let html=selector==='#up-plugin-panel'?undefined:'';
    controls[selector]={
      get innerHTML(){return html;},
      set innerHTML(value){
        html=value;
        for(const child of children){
          if(typeof document!=='undefined'&&controls[child]&&document.activeElement===controls[child])
            document.activeElement=document.body;
          delete controls[child];
        }
      },
      events:{},addEventListener(event,handler){this.events[event]=handler;},
      setAttribute(name,value){this[name]=value;},
      textContent:'',onclick:null,disabled:/\sdisabled(?:\s|=|$)/.test(tag),value:'',
      replaceChildren(){this.innerHTML='';},
      focus(){if(typeof document!=='undefined')document.activeElement=this;}
    };
  }
  return controls[selector];
};
const toast=()=>{},go=()=>{},confirm=()=>false;
"""


def _update(payload: dict, *, status: int = 200, browser_clock: tuple[str, str] | None = None) -> dict:
    """Execute the real Update renderer, including its conditional controls."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    date_helpers = ui.JS[ui.JS.index("const _parseUtc="):ui.JS.index("let PLATFORMS=")]
    clock_setup = ""
    if browser_clock:
        locale, zone = map(json.dumps, browser_clock)
        clock_setup = f"""
const DateTimeFormat=Intl.DateTimeFormat;
Intl.DateTimeFormat=class extends DateTimeFormat {{
  constructor(locales,options){{
    super(locales??{locale},{{timeZone:{zone},...options}});
  }}
}};
"""
    script = (_BASE + clock_setup + date_helpers + _helpers() + ui.JS[start:stop]
              + f"\nupdateResponseStatus={json.dumps(status)};" + """
RENDER.update().then(()=>console.log(JSON.stringify({
  html:root.innerHTML+Object.values(controls).map(control=>control.innerHTML).join(''),
  check_bound:typeof controls['#up-check']?.onclick==='function'
}))).catch(e=>{console.error(String(e));process.exitCode=1;});
""")
    return json.loads(_node(script, payload))


def _stats_banner(stats: dict, update: dict | None) -> str:
    """Render the shared Stats update banner independently of charts/actions."""
    script = (_BASE + _helpers() + """
console.log(JSON.stringify(statsUpdateMessage(data.stats,data.update)));
""")
    return json.loads(_node(script, {"stats": stats, "update": update}))


def _payload(**overrides) -> dict:
    """Supply conservative, version-pinned API response fixtures."""
    result = {
        "running_version": "1.8.1",
        "latest_version": "1.8.2",
        "preview_request_guard": "e" * 32,
        "update_available": False,
        "check_status": {"state": "never_checked"},
        "install": {"kind": "docker", "can_apply": False},
        "settings": {
            "auto_update": True, "auto_update_effective": False,
            "update_check": True, "update_channel": "stable",
        },
        "plugins": {}, "docker_guidance": ["Review host deployment."],
        "update_log": "",
    }
    result.update(overrides)
    return result



@pytest.mark.parametrize("marker,kind,title,target,instructions", [
    ("homeassistant", "docker", "Home Assistant", "INSTALL.md#home-assistant", "Settings → Apps → ROMarr"),
    ("truenas", "docker", "TrueNAS SCALE", "NAS.md#truenas-scale", "custom app pinned to an image tag"),
    ("synology-spk", "none", "Synology DSM", "NAS.md#synology-dsm-72", "Manual Install with the newer .spk"),
    ("qnap-qpkg", "docker", "QNAP", "NAS.md#qnap-qts-and-quts-hero", "install the newer .qpkg"),
    ("asustor-apk", "docker", "ASUSTOR ADM", "NAS.md#asustor-adm", "install the newer .apk"),
])
def test_managed_installer_has_its_own_upgrade_guidance(monkeypatch, marker, kind, title, target, instructions):
    """Installer markers select the appropriate manual upgrade path."""
    monkeypatch.setenv("ROMARR_INSTALL_METHOD", marker)
    assert f'data-romarr-update-method="{marker}"' in ui.page()
    result = _update(_payload(install_marker=marker, install={"kind": kind, "can_apply": False}))
    html = result["html"]
    assert f"How to Update ROMarr in {title}" in html
    assert instructions in html
    assert f'/docs/{target}"' in html
    assert 'id="up-apply"' not in html and 'id="up-lxc-check"' not in html
    assert result["check_bound"] is True


def test_managed_installer_marker_cannot_override_another_backend():
    """A copied NAS marker must not mask the actual Docker installation."""
    html = _update(_payload(install_marker="synology-spk"))["html"]
    assert "How to Update ROMarr in Docker" in html
    assert "change the tag before redeploying" in html
    assert "How to Update ROMarr in Synology DSM" not in html


@pytest.mark.parametrize("state,label", [
    ("current", "Updates"), ("never_checked", "Updates"),
    ("unknown", "Updates"), ("error", "Update Check Failed"),
])
def test_update_page_renders_each_nonavailable_verdict(state, label):
    """A false Boolean alone must never mean a successful current check."""
    html = _update(_payload(check_status={"state": state, "channel": "stable",
                                              "last_success_channel": "stable",
                                              "last_success_id": "cached"}))["html"]
    assert f'id="update-heading">{label}</h2>' in html
    assert f'id="update-heading">{label}</h2><p' not in html
    assert "<span>Last known release</span>" in html or state == "current"
    assert 'class="update-newer"' not in html


@pytest.fixture
def english_update_dates(monkeypatch):
    """Give rendered date assertions a predictable browser locale and time zone."""
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    monkeypatch.setenv("TZ", "UTC")


@pytest.mark.parametrize("channel", ["stable", "alpha", "beta", "rc"])
def test_update_page_available_uses_positive_check_not_legacy_boolean(channel, english_update_dates):
    """A validated available state drives the tile, not a cached Boolean."""
    suffix = "" if channel == "stable" else f"-{channel}.1"
    installed, latest = f"1.8.1{suffix}", f"1.8.2{suffix}"
    html = _update(_payload(running_version=installed, latest_version=latest, check_status={
        "state": "available", "channel": channel, "last_success_channel": channel,
        "last_success_version": latest, "last_success_build_date": "2026-12-03",
        "installed_build_date": "2026-12-01",
    }, settings={"update_channel": channel}, update_available=False))["html"]
    assert 'id="update-heading">New Update Available</h2><p' not in html
    assert 'id="update-heading">New Update Available</h2>' in html
    assert f'<span>Installed build</span><strong>{installed}</strong>' in html
    assert f'<span>Latest release</span><strong class="update-newer">{latest}</strong>' in html
    assert '<span>Latest build date</span>' not in html


@pytest.mark.parametrize("locale,expected", [("en-US", "12-6-2026"), ("en-GB", "06/12/2026")])
def test_latest_stable_release_has_no_date(locale, expected):
    html = _update(_payload(latest_version="1.21.7", check_status={
        "state": "available", "channel": "stable", "last_success_channel": "stable",
        "last_success_version": "1.21.7", "last_success_build_date": "2026-12-06",
    }), browser_clock=(locale, "UTC"))["html"]
    assert '<span>Latest release</span><strong class="update-newer">1.21.7</strong>' in html
    assert expected not in html


@pytest.mark.parametrize("running,installed", [("v1.20.0", "1.20"), ("v1.20.3", "1.20.3")])
@pytest.mark.parametrize("latest,label", [("v1.21.0", "1.21"), ("1.21.2", "1.21.2")])
def test_stable_builds_hide_only_zero_patch_versions(running, installed, latest, label):
    """Omit .0 while retaining nonzero patches for reporting."""
    html = _update(_payload(
        running_version=running, latest_version=latest,
        check_status={"state": "available", "channel": "stable"},
    ))["html"]
    assert f"<span>Installed build</span><strong>{installed}</strong>" in html
    assert f'<span>Latest release</span><strong class="update-newer">{label}</strong>' in html


@pytest.mark.parametrize("status", [401, 503])
def test_update_page_rejects_http_error_even_with_available_status_body(status):
    payload = _payload(
        check_status={"state": "available", "last_success_id": "checked"},
        install={"kind": "git", "can_apply": True},
    )
    assert 'id="up-apply"' in _update(payload, status=200)["html"]
    result = _update(payload, status=status)
    assert "Update Check Failed" in result["html"]
    assert 'id="up-apply"' not in result["html"]
    assert not result["check_bound"]


def test_update_page_docker_configured_is_not_effective():
    """A saved preference never authorizes an in-container Docker update."""
    check = {"state": "available", "last_success_id": "checked"}
    assert 'id="up-apply"' in _update(_payload(
        check_status=check, install={"kind": "git", "can_apply": True},
    ))["html"]
    result = _update(_payload(check_status=check))
    html = result["html"]
    assert "Update the container image from your Docker host." in html
    assert 'id="up-check"' in html and result["check_bound"]
    assert 'id="up-apply"' not in html


def test_update_page_git_eligible_keeps_manual_action():
    """Keep the original Update Now action for capable Git installations."""
    html = _update(_payload(
        check_status={"state": "available", "channel": "stable", "last_success_id": "checked"},
        install={"kind": "git", "can_apply": True},
        settings={"auto_update": True, "auto_update_effective": True},
    ))["html"]
    assert "Automatic Stable updates are enabled. Installation requires an active ROMarr systemd service." in html
    assert 'id="up-apply"' in html
    header = html.split('class="update-head"', 1)[1].split('id="up-update-actions"', 1)[0]
    assert '<div id="up-update-heading" aria-live="polite"></div>' in header
    assert header.index('id="up-check-button"') < header.index('id="up-advanced-toggle"')
    assert '>Show Advanced</button>' in header
    assert '<div id="up-msg"' in header
    assert '<span id="up-check-indicator" aria-hidden="true"></span>' in header


@pytest.mark.parametrize("result, finished", [("available", ""), ("current", ""), ("error", "warning")])
def test_update_check_replaces_the_heading_and_keeps_only_icon_by_button(result, finished):
    rendered = _update_actions("""
const document={activeElement:null,body:{}};
let finish, requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return new Promise(resolve=>{finish=resolve;});
  }
  return !requestId?data:{...data,check_status:{
    state:data.result,channel:'stable',last_success_channel:'stable',
    last_success_id:'checked',last_success_request_id:requestId}};
};
""", """
const checking=click('#up-check');
const spinner=$('#up-check-indicator').innerHTML;
const runningText=$('#up-msg').innerHTML;
const runningHeading=$('#up-update-heading').innerHTML;
finish(data.result==='error'?{ok:false,state:'error',error:'Could not check releases.'}:
  {ok:true,state:data.result});
await checking;
return {spinner,runningText,runningHeading,icon:$('#up-check-indicator').innerHTML,
  heading:$('#up-update-heading').innerHTML,message:$('#up-msg').innerHTML};
""", _payload(result=result))
    assert 'data-state="checking" aria-hidden="true"></span>' in rendered["spinner"]
    assert "Checking for Updates…" in rendered["runningHeading"]
    assert "ROMarr is up to date" not in rendered["runningHeading"]
    assert not rendered["runningText"]
    if finished:
        assert f'data-state="{finished}" aria-hidden="true">' in rendered["icon"]
        assert "✕" in rendered["icon"]
    else:
        assert not rendered["icon"]
    message = {"available": "New Update Available", "current": "ROMarr is up to date", "error": "Could not check releases."}[result]
    assert message in rendered["heading"] + rendered["message"]
    assert message not in rendered["icon"]


def test_current_heading_requires_a_new_confirmed_check_for_this_channel():
    """Loading and rereading a cached verdict cannot confirm a new check."""
    rendered = _update_actions("""
let state=data.check_status, writes=0;
const j=async(url,options)=>{
  if(options?.method==='POST')writes++;
  return {...data,check_status:state};
};
""", """
const heading=()=>$('#up-update-heading').innerHTML;
const loaded=heading();
await pollUpdateStatus(true);
const cached=heading();
state={...state,last_success_id:'unrelated',last_success_channel:'beta'};
await pollUpdateStatus(true);
const unrelated=heading();
state={...state,last_success_id:'confirmed',last_success_channel:'stable'};
await pollUpdateStatus(true);
const confirmed=heading();
state={...state,state:'unknown',reason:'build_or_channel_changed'};
await pollUpdateStatus(true);
return {loaded,cached,unrelated,confirmed,invalidated:heading(),writes};
""", _payload(worker_reserved=False, settings={"update_channel": "stable", "update_check": False},
              check_status={"state": "current", "channel": "stable",
                            "last_success_channel": "stable", "last_success_id": "cached"}),
              expose_poll=True)
    assert rendered == {
        "loaded": '<h2 id="update-heading">Updates</h2>',
        "cached": '<h2 id="update-heading">Updates</h2>',
        "unrelated": '<h2 id="update-heading">Updates</h2>',
        "confirmed": '<h2 id="update-heading">ROMarr is up to date</h2>',
        "invalidated": '<h2 id="update-heading">Updates</h2>',
        "writes": 0,
    }


def test_background_update_changes_heading_without_painting_a_button_indicator(english_update_dates):
    rendered = _update_actions("""
const document={hidden:false,activeElement:null,body:{}};
let tick,after=false;
const window={setInterval(callback){tick=callback;return 1;},clearInterval(){}};
const j=async url=>{
  if(url!=='/api/v1/update')throw Error('Background refresh must read status only');
  if(!after)return data;
  return {...data,latest_version:'1.8.2',check_status:{
    state:'available',channel:'stable',last_success_channel:'stable',
    last_success_version:'1.8.2',last_success_build_date:'2026-12-03'}};
};
""", """
const before=$('#up-check-indicator').innerHTML;
after=true;
tick();
await new Promise(resolve=>setImmediate(resolve));
return {before,after:$('#up-check-indicator').innerHTML,heading:$('#up-update-heading').innerHTML,
  comparison:$('#up-version-comparison').innerHTML};
""", _payload(check_status={"state": "current", "channel": "stable"}))
    assert not rendered["before"] and not rendered["after"]
    assert rendered["heading"] == '<h2 id="update-heading">New Update Available</h2>'
    assert '<strong class="update-newer">1.8.2</strong>' in rendered["comparison"]
    assert "2026-12-03" not in rendered["comparison"]
    checking = _update(_payload(check_status={"state": "current", "in_progress": True}))["html"]
    assert 'data-state="checking"' not in checking


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(("kind", "status", "detail"), [
    ("none", "OFF", "Automatic installation is off during a pull request preview."),
    ("git", "OFF", "Automatic installation is off during a pull request preview."),
    ("docker", "N/A", "Automatic installation is disabled on Docker."),
])
def test_pr_build_auto_install_status_matches_install_method(kind, status, detail, enabled):
    """Build provenance identifies a preview even without an in-app preview record."""
    html = _update(_payload(
        build={"type": "development", "source_repository": "TenchiMisaki/romarr",
               "source_ref": "refs/pull/77/head", "source_revision": "a" * 40},
        install={"kind": kind, "can_apply": kind == "git"},
        preview=None,
        settings={"update_channel": "nightly", "auto_update": enabled,
                  "auto_update_effective": False, "auto_update_plugins": True},
        plugins={"test-plugin": {"version": "1.0.0"}},
    ))["html"]
    row = html.split("Install ROMarr updates automatically</th>", 1)[1].split("</tr>", 1)[0]
    assert f">{status}</span>" in row
    assert detail in row
    plugin_row = html.split("Update ROM Hub plugins automatically</th>", 1)[1].split("</tr>", 1)[0]
    assert ">ON</span>" in plugin_row
    assert 'id="up-apply"' not in html


def test_update_offer_displays_restart_notice_alongside_heading():
    """Display the restart notice only with an actionable install offer."""
    payload = _payload(latest_version="1.21.0",
                       install={"kind": "git", "can_apply": True},
                       check_status={"state": "available", "channel": "stable", "last_success_id": "checked"})
    html = _update(payload)["html"]
    assert ('<h2 id="update-heading">New Update Available</h2>'
            '<span class="update-restart-note">ROMarr will restart briefly.</span>') in html
    assert '>Update Now</button>' in html
    payload["check_status"]["state"] = "current"
    assert "ROMarr will restart briefly." not in _update(payload)["html"]


@pytest.mark.parametrize("channel,candidate", [("stable", "1.21.0"), ("nightly", "b" * 40)])
def test_update_page_sends_the_displayed_target(channel, candidate):
    """The actual Update action preserves the full verified release or revision."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let command=null;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    command=JSON.parse(options.body);
    return {ok:false,stale:true,error:'Target changed'};
  }
  return data;
};
""", """
await click('#up-apply');
return {command};
""", _payload(
        latest_version=candidate if channel == "stable" else "1.8.2",
        settings={"update_channel": channel},
        check_status={"state": "available", "channel": channel,
                      "running_revision": "a" * 40,
                      "latest_revision": "b" * 40 if channel == "stable" else candidate,
                      "last_success_id": "verified-check"},
        install={"kind": "git", "can_apply": True},
    ))
    assert result["command"] == {
        "name": "ApplyUpdate",
        "target": {"channel": channel, "candidate": candidate, "check_id": "verified-check"},
    }


@pytest.mark.parametrize("check", [
    {"state": "error", "channel": "stable"},
    {"state": "available", "channel": "stable", "in_progress": True},
    {"state": "available", "channel": "nightly", "latest_revision": "b" * 8},
])
def test_update_page_requires_a_verified_target_for_install(check):
    """Do not show an install action on pending, failed, or incomplete checks."""
    result = _update(_payload(
        settings={"update_channel": check["channel"]},
        check_status={"running_revision": "a" * 40, "last_success_id": "checked", **check},
        install={"kind": "git", "can_apply": True},
    ))
    assert 'id="up-apply"' not in result["html"]


def test_update_page_legacy_absence_is_honest():
    """Older APIs with no check/capability/build fields must not claim current."""
    result = _update({"running_version": "0.0.0+unknown",
                      "install": {"kind": "none"}})
    html = result["html"]
    assert 'id="update-heading">Updates</h2>' in html
    assert "<span>Build type</span><strong>Unknown</strong>" in html
    assert result["check_bound"]
    assert "Official upgrade guide" in html


def test_update_page_escapes_identity_and_preserves_optional_sections():
    """Neither untrusted source identity nor plugin/log data may become markup."""
    html = _update(_payload(
        build={"type": "development", "source_ref": "refs/heads/<img src=x>",
               "source_revision": "f" * 40, "source_repository": "foo/bar"},
        plugins={"<img>": {"source": "<script>", "ref": "main"}},
        update_log="<script>alert(1)</script>",
    ))["html"]
    assert "&lt;img src=x&gt;" not in html and "<img src=x>" not in html
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "ROM Hub Plugins" in html and "Last Self-Update Log" in html
    assert 'id="up-plugins">Check Now</button>' in html
    assert 'id="up-plugin-status-slot"' in html


def test_stats_banner_requires_real_availability_and_effective_capability():
    """Rendered Stats wording must respect Docker's inability to self-apply."""
    stats = {"version": "1.8.1"}
    status = _payload(check_status={"state": "available"},
                      update_available=True)
    banner = _stats_banner(stats, status)
    assert "Update available" in banner and "Docker cannot apply" in banner
    assert "applies on the next daily check" not in banner
    assert _stats_banner(stats, _payload(check_status={"state": "current"})) == ""


def test_stats_banner_explains_disabled_scheduled_checks():
    """An available release does not turn a disabled scheduler back on."""
    stats = {"version": "1.8.1"}
    state = _payload(check_status={"state": "available"},
                     install={"kind": "git", "can_apply": True},
                     settings={"auto_update": True,
                               "auto_update_effective": False,
                               "update_check": False})
    banner = _stats_banner(stats, state)
    assert "Scheduled update checks are disabled" in banner
    assert "applies on the next daily check" not in banner


def test_stats_banner_handles_failed_and_mismatched_status():
    """Do not reuse a stale or mismatched Update API verdict as current."""
    stats = {"version": "1.8.1"}
    assert "Update status: error" in _stats_banner(
        stats, _payload(check_status={"state": "error"}))
    assert "Update status unavailable" in _stats_banner(
        stats, _payload(running_version="1.8.2"))
    assert "Update status unavailable" in _stats_banner(stats, None)


def test_update_ignores_late_api_response_after_navigation():
    """A previous page's fetch must not repaint an unrelated newer page."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    setup = _BASE.replace(
        "const j=async()=>data;",
        "let activePage='update',pageVersion=1,resume;"
        "const j=()=>new Promise(resolve=>{resume=resolve;});",
    )
    script = setup + _helpers() + ui.JS[start:stop] + """
const pending=RENDER.update();
root.innerHTML='<div>New page</div>';
activePage='status';pageVersion=2;
resume(data);
pending.then(()=>console.log(JSON.stringify(root.innerHTML)))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    assert json.loads(_node(script, _payload())) == "<div>New page</div>"


def test_stats_ignores_late_update_response_after_navigation():
    """An extra Stats update-status fetch must respect page generation."""
    start = ui.JS.index("RENDER.stats=async()=>")
    stop = ui.JS.index("RENDER.queue=async()=>", start)
    setup = _BASE.replace(
        "const j=async()=>data;",
        "let activePage='stats',pageVersion=1,resume;"
        "const j=url=>url==='/api/v1/stats'?Promise.resolve(data.stats)"
        ":url==='/api/v1/update'?new Promise(resolve=>{resume=resolve;})"
        ":Promise.reject(new Error('optional audit unavailable'));",
    )
    script = setup + _helpers() + ui.JS[start:stop] + """
const pending=RENDER.stats();
root.innerHTML='<div>New page</div>';
activePage='status';pageVersion=2;
resume(data.update);
pending.then(()=>console.log(JSON.stringify(root.innerHTML)))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    assert json.loads(_node(script, {
        "stats": {"version": "1.8.1"},
        "update": _payload(),
    })) == "<div>New page</div>"


def test_status_ignores_late_health_response_after_navigation():
    """Health data arriving late must not repaint another page."""
    start = ui.JS.index("RENDER.status=async()=>")
    stop = ui.JS.index("\n};\n", start) + 4
    setup = _BASE.replace(
        "const j=async()=>data;",
        "let activePage='status',pageVersion=1,resume;"
        "const j=()=>new Promise(resolve=>{resume=resolve;});",
    )
    script = setup + _helpers() + ui.JS[start:stop] + """
const pending=RENDER.status();
root.innerHTML='<div>New page</div>';
activePage='update';pageVersion=2;
resume(data);
pending.then(()=>console.log(JSON.stringify(root.innerHTML)))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    assert json.loads(_node(script, {"version": "1.8.1"})) == "<div>New page</div>"


def test_stats_and_status_share_verified_build_metadata():
    """Status shows the installed channel beside the version or build date."""
    source = ui.JS
    assert "esc(statusVersionLabel(h.build,h.version,h.installed_channel,h))" in source
    assert "installedBuildIdentity(build,data.running_version,nightlyRevision)" in source
    assert "installedBuildIdentity(build,runningVersion)" in source
    assert "up.running_version===s.version?up.build:null,s.version" in source
    result = json.loads(_node(_helpers() + """
const esc=String;
const official={type:'development',source_ref:'refs/heads/main',
  source_repository:'BlizzHacker/romarr',source_revision:'a'.repeat(40)};
const fork={...official,source_repository:'TenchiMisaki/romarr'};
console.log(JSON.stringify([buildIdentityLine(official,'0.0.0+unknown'),
  buildIdentityLine(fork,'0.0.0+unknown')]));
""", {}))
    assert "<b>Nightly · aaaaaaaa</b>" in result[0]
    assert "<b>Development · aaaaaaaa</b>" in result[1]
    assert all("<code>refs/heads/main</code>" in line for line in result)
    for marker in ("RENDER.stats=async()=>", "RENDER.status=async()=>",
                   "RENDER.update=async()=>", "RENDER.queue=async()=>"):
        assert marker in source

@pytest.mark.parametrize("phase", ["health", "formats"])
def test_status_overlapping_refreshes_keep_newest_result(phase):
    """Overlapping Status renders must not let an earlier response win."""
    start = ui.JS.index("RENDER.status=async()=>")
    stop = ui.JS.index("\n};\n", start) + 4
    setup = r"""
const data=JSON.parse(process.argv[2]);
const root={innerHTML:''},controls={},RENDER={};
let activePage='status',pageVersion=1;
const $=selector=>selector==='#page'?root:(controls[selector]??={
  innerHTML:'',textContent:'',style:{},value:'',querySelectorAll:()=>[]
});
const esc=s=>String(s??'');
const statusVersionLabel=(_,version)=>version,ggrequestzCard=()=>'';
const playCard=()=>'',moonlightCard=()=>'';
const wireGGRequestz=()=>{},wireMoonlight=()=>{};
const health=[],formats=[];
const j=url=>new Promise(resolve=>{
  if(url==='/api/v1/system/status')health.push(resolve);
  else if(url==='/api/v1/frontend/formats')formats.push(resolve);
  else throw Error('unexpected request '+url);
});
"""
    exercise = r"""
(async()=>{
  const oldRender=RENDER.status();
  let latestRender;
  if(data.phase==='health'){
    latestRender=RENDER.status();
    health[1]({version:'CURRENT-VERSION'});await Promise.resolve();
    health[0]({version:'STALE-VERSION'});await Promise.resolve();
    const ok=root.innerHTML.includes('CURRENT-VERSION')
      &&!root.innerHTML.includes('STALE-VERSION');
    for(const finish of formats)finish({formats:[]});
    await Promise.all([oldRender,latestRender]);
    return ok;
  }
  health[0]({version:'STALE-VERSION'});await Promise.resolve();
  latestRender=RENDER.status();
  health[1]({version:'CURRENT-VERSION'});await Promise.resolve();
  formats[1]({formats:[{name:'current',label:'CURRENT-FORMAT'}]});
  await Promise.resolve();
  formats[0]({formats:[{name:'stale',label:'STALE-FORMAT'}]});
  await Promise.resolve();
  await Promise.all([oldRender,latestRender]);
  return controls['#fe-row'].innerHTML.includes('CURRENT-FORMAT')
    &&!controls['#fe-row'].innerHTML.includes('STALE-FORMAT');
})().then(ok=>console.log(JSON.stringify({ok})))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    toggle_start = ui.JS.index("const advancedToggleMarkup=")
    toggle_stop = ui.JS.index("const displayStableVersion=", toggle_start)
    toggle_helpers = ui.JS[toggle_start:toggle_stop]
    script = setup + toggle_helpers + ui.JS[start:stop] + exercise
    assert json.loads(_node(script, {"phase": phase}))["ok"]


def _build_detail_markup(value):
    """Express a same-day clock as one wrapping unit in the expected HTML."""
    day, separator, clock = value.partition(" · ")
    if not separator:
        return value
    return (day + '<span class="update-build-separator"> ·</span> '
            + f'<span class="update-build-clock">{clock}</span>')


@pytest.mark.parametrize(("latest_date", "running_at", "latest_at", "installed_display", "latest_display"), [
    ("2026-12-03", "2026-12-02T08:15:00+00:00", "2026-12-03T11:42:00+00:00",
     "12-2-2026", "12-3-2026"),
    ("2026-12-02", "2026-12-02T08:15:00+00:00", "2026-12-02T11:42:00+00:00",
     "12-2-2026 · 8:15 AM", "12-2-2026 · 11:42 AM"),
    ("2026-12-02", "2026-12-02T08:15:00+00:00", "2026-12-02T08:15:40+00:00",
     '12-2-2026 <code class="update-build-revision">aaaaaaaa</code>',
     '12-2-2026 <code class="update-build-revision">bbbbbbbb</code>'),
    ("2026-12-02", "", "2026-12-02T11:42:00+00:00",
     '12-2-2026 <code class="update-build-revision">aaaaaaaa</code>',
     '12-2-2026 <code class="update-build-revision">bbbbbbbb</code>'),
])
def test_nightly_update_page_shows_dates_for_verified_revisions(
        latest_date, running_at, latest_at, installed_display, latest_display, english_update_dates):
    """Show the minimum information needed to distinguish the Nightly builds."""
    running, latest = "a" * 40, "b" * 40
    html = _update(_payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "available", "channel": "nightly",
                      "running_revision": running, "latest_revision": latest,
                      "last_success_channel": "nightly", "last_success_build_date": latest_date,
                      "installed_build_date": "2026-12-02",
                      "installed_build_at": running_at, "last_success_build_at": latest_at},
        settings={"update_channel": "nightly", "auto_update": True,
                  "auto_update_effective": False},
    ))["html"]
    assert f"<span>Installed build date</span><strong>{_build_detail_markup(installed_display)}</strong>" in html
    assert f'<span>Latest build date</span><strong class="update-newer">{_build_detail_markup(latest_display)}</strong>' in html
    assert 'id="update-heading">New Update Available</h2>' in html
    assert 'id="update-heading">New Update Available</h2><p' not in html
    assert "<strong>1.8.1</strong>" not in html
    assert 'id="up-apply"' not in html


@pytest.mark.parametrize(("locale", "zone", "installed", "latest", "last_check"), [
    ("en-US", "America/Los_Angeles", "12-2-2026 · 1:15 AM",
     "12-2-2026 · 10:42 PM", "12-3-2026 5:18 AM"),
    ("de-DE", "Europe/Berlin", "2.12.2026", "3.12.2026", "3.12.2026 14:18"),
])
def test_nightly_comparison_uses_the_browser_calendar_day(locale, zone, installed, latest, last_check):
    html = _update(_payload(
        check_status={"state": "available", "channel": "nightly",
                      "running_revision": "a" * 40, "latest_revision": "b" * 40,
                      "installed_build_date": "2026-12-02", "last_success_build_date": "2026-12-03",
                      "installed_build_at": "2026-12-02T09:15:00+00:00",
                      "last_success_build_at": "2026-12-03T06:42:00+00:00",
                      "last_success_channel": "nightly", "last_success_at": "2026-12-03T13:18:00Z"},
        settings={"update_channel": "nightly"},
    ), browser_clock=(locale, zone))["html"].replace("\u202f", " ")
    assert f"<span>Installed build date</span><strong>{_build_detail_markup(installed)}</strong>" in html
    assert f'<span>Latest build date</span><strong class="update-newer">{_build_detail_markup(latest)}</strong>' in html
    assert f">{last_check}</time>" in html


def test_nightly_installed_date_comes_from_build_before_checking(english_update_dates):
    html = _update(_payload(
        build={"type": "development", "source_repository": "BlizzHacker/romarr",
               "source_ref": "refs/heads/main", "source_revision": "a"*40,
               "source_committed_at": "2026-12-02T08:15:00Z"},
        check_status={"state": "never_checked", "channel": "nightly"},
        settings={"update_channel": "nightly"},
    ))["html"]
    build_type = "<span>Build type</span><strong>Nightly</strong>"
    installed = "<span>Installed build date</span><strong>12-2-2026</strong>"
    latest = "<span>Latest build date</span><strong>—</strong>"
    revision = '<span>Source revision</span>'
    assert html.index(installed) < html.index(latest) < html.index(build_type) < html.index(revision)


@pytest.mark.parametrize("reason", ["rate_limited", "nightly_build_changed"])
def test_nightly_keeps_the_last_known_build_date_without_marking_it_newer(reason, english_update_dates):
    html = _update(_payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "error", "channel": "nightly", "reason": reason,
                      "last_success_channel": "nightly", "last_success_build_date": "2026-12-06"},
        settings={"update_channel": "nightly"},
    ))["html"]
    assert '<span>Last known build date</span><strong>12-6-2026</strong>' in html
    assert 'class="update-newer"' not in html
    assert '<strong>1.8.1</strong>' not in html


def test_nightly_missing_metadata_does_not_make_release_current():
    """A failed or untrusted Nightly check remains visibly inconclusive."""
    html = _update(_payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "unknown", "channel": "nightly",
                      "reason": "nightly_build_unverified"},
        settings={"update_channel": "nightly", "auto_update": False},
    ))["html"]
    assert 'id="update-heading">Updates</h2><p' not in html
    assert 'id="update-heading">Updates</h2>' in html
    assert "<strong>1.8.1</strong>" not in html


@pytest.mark.parametrize("kind,label", [
    ("docker", "Docker / Docker Compose"), ("windows", "Windows"), ("git", "Git checkout"),
    ("lxc", "Proxmox LXC"),
])
def test_update_installation_line_only_shows_the_installation_type(kind, label):
    html = _update(_payload(
        running_version="1.21.0", install={"kind": kind},
        check_status={"state": "current", "channel": "stable",
                      "last_success_channel": "stable", "last_success_at": "2026-12-06T17:00:00Z"},
        build={"type": "release", "source_ref": "refs/tags/v1.21.0",
               "source_repository": "BlizzHacker/romarr", "source_revision": "a" * 40},
    ))["html"]
    install_line = f'<p class="help update-install">{label} · Last checked <time'
    assert install_line in html
    assert 'refs/tags/v1.21.0' not in html
    headers = ("Installed build", "Latest release", "Build type", "Source revision")
    positions = [html.index(f"<span>{header}</span>") for header in headers]
    assert positions == sorted(positions)
    assert "<span>Build type</span><strong>Stable</strong>" in html


def test_installed_channel_is_shown_and_other_releases_can_be_browsed():
    """Keep browsing available without making it a way to change the installed channel."""
    html = _update(_payload(
        running_version="1.20.0",
        settings={"update_channel": "stable", "update_channel_managed": True},
    ))["html"]
    assert 'Update checks follow the installed build: <strong id="up-release-installed-channel">Stable</strong>' in html
    assert 'id="up-channel-save" hidden disabled' in html
    assert 'id="up-releases"' in html


@pytest.mark.parametrize("build_type", ["release", "development"])
def test_update_page_matching_nightly_revision_keeps_installed_identity(build_type, english_update_dates):
    """Equal verified revisions show current and retain release build identity."""
    revision = "a" * 40
    path = "refs/tags/v1.8.1" if build_type == "release" else "refs/heads/main"
    html = _update(_payload(
        build={"type": build_type, "source_ref": path, "source_revision": revision,
               "source_repository": "BlizzHacker/romarr"},
        check_status={"state": "current", "channel": "nightly",
                      "running_revision": revision, "latest_revision": revision,
                      "last_success_channel": "nightly", "last_success_build_date": "2026-12-02",
                      "installed_build_date": "2026-12-02"},
        settings={"update_channel": "nightly"},
        install={"kind": "git", "can_apply": True},
    ))["html"]
    assert 'id="update-heading">Updates</h2>' in html
    assert 'id="up-apply"' not in html
    assert "<span>Latest build date</span><strong>12-2-2026</strong>" in html
    assert "<span>Installed build date</span><strong>12-2-2026</strong>" in html
    assert f'<span>Source revision</span><strong><code title="{revision}">aaaaaaaa</code>' in html


def test_nightly_update_shows_the_verified_candidate_when_the_date_is_missing():
    """The latest build comparison still identifies a verified Nightly revision."""
    html = _update(_payload(
        check_status={"state": "available", "channel": "nightly",
                      "running_revision": "a" * 40, "latest_revision": "b" * 40,
                      "last_success_channel": "nightly", "last_success_id": "checked"},
        settings={"update_channel": "nightly"},
        install={"kind": "git", "can_apply": True, "worker_tools_available": True},
    ))["html"]
    assert f'<code class="update-build-revision" title="{"b" * 40}">bbbbbbbb</code>' in html


def test_stats_nightly_banner_reports_revisions_not_release_versions():
    """Stats must not describe a Nightly check as a stable release update."""
    running, latest = "a" * 40, "b" * 40
    update = _payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "available", "channel": "nightly",
                      "running_revision": running, "latest_revision": latest})
    banner = _stats_banner({"version": "0.0.0+unknown"}, update)
    assert "Nightly revision" in banner and "bbbbbbbb" in banner
    assert "aaaaaaaa" in banner
    assert "1.8.1 is available" not in banner


@pytest.mark.parametrize("failure", ["transport", "http", "error_body"])
def test_update_check_failure_hides_stale_apply_until_fresh_check(failure):
    """A lost check request cannot leave yesterday's install action enabled."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    setup = _BASE.replace("const j=async()=>data;", """
let failed=true,requestId;
const document={activeElement:null,body:{}};
const j=async(path,options)=>{
  if(path==='/api/v1/command'){
    if(failed){
      if(data.failure==='transport')throw Error('Check request failed');
      commandResponseStatus=data.failure==='http'?503:200;
      return {error:'Check request failed'};
    }
    requestId=JSON.parse(options.body).request_id;
    commandResponseStatus=200;
    return {ok:true,state:'available'};
  }
  return failed?data:{...data,check_status:{...data.check_status,channel:'stable',
    last_success_channel:'stable',last_success_id:'new-check',last_success_request_id:requestId}};
};
""")
    exercise = """
(async()=>{
  await RENDER.update();
  const check=$('#up-check');
  const before=Boolean($('#up-apply'));
  await check.onclick({currentTarget:check});
  const afterFailure=Boolean($('#up-apply'));
  const message=$('#up-msg').innerHTML;
  failed=false;
  await $('#up-check').onclick({currentTarget:$('#up-check')});
  console.log(JSON.stringify([before,afterFailure,message,Boolean($('#up-apply'))]));
})().catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    renderer = ui.JS[start:stop].replace("const CHECK_MINIMUM_MS=2000;", "const CHECK_MINIMUM_MS=0;")
    source = setup + _helpers() + renderer + exercise
    before, after_failure, message, after_success = json.loads(_node(source, _payload(
        install={"kind": "git", "can_apply": True},
        check_status={"state": "available", "last_success_id": "checked"}, failure=failure,
    )))
    assert before and after_success
    assert not after_failure
    assert "Check request failed" in message


def _update_actions(setup: str, exercise: str, payload: dict, *, timer=None, expose_poll=False,
                    plugin_update=False, hold_feedback=False) -> dict:
    """Drive renderer event handlers with explicit API and timer fixtures."""
    if plugin_update:
        # These legacy fixtures exercise the install action after availability is known.
        payload = {**payload, "plugins": {
            name: {"update_check": {"status": "available", "offered_revision": "a" * 40}, **plugin}
            for name, plugin in payload["plugins"].items()
        }}
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    fixture = _BASE.replace("const j=async()=>data;", setup).replace(
        "confirm=()=>false", "confirm=(...args)=>globalThis.previewConfirm?.(...args)??true")
    if timer:
        fixture = fixture.replace("const setTimeout=()=>{};", timer)
    date_helpers = ui.JS[ui.JS.index("const _parseUtc="):ui.JS.index("let PLATFORMS=")]
    # Action-state tests use manual clocks for polling and bypass the visual hold.
    renderer = ui.JS[start:stop]
    if not hold_feedback:
        renderer = renderer.replace("const CHECK_MINIMUM_MS=2000;", "const CHECK_MINIMUM_MS=0;")
    if expose_poll or "startStatusRead()" in exercise:
        anchor = "  function bindCheck(){"
        assert renderer.count(anchor) == 1
        renderer = renderer.replace(anchor, "  globalThis.pollUpdateStatus=poll;\n  globalThis.getUpdatedTarget=()=>updatedTarget;\n  globalThis.startStatusRead=()=>{if(currentUpdate()&&!actionPending())void poll(true);};\n" + anchor)
    script = fixture + date_helpers + _helpers() + renderer + """
(async()=>{
  const click=selector=>{
    const button=$(selector);
    return button.onclick({target:button,currentTarget:button});
  };
  const prButtons=new Map();
  const prButton=number=>{
    if(!prButtons.has(number)){
      const attrs=new Map([['aria-controls','up-pr-details-'+number]]);
      const button={dataset:{prNumber:String(number)},disabled:false,
        setAttribute:(k,v)=>attrs.set(k,v),getAttribute:k=>attrs.get(k)};
      button.closest=selector=>selector==='button[data-pr-number]'?button:null;
      prButtons.set(number,button);
      $('#up-pr-details-'+number).querySelector=()=>({append(){}});
    }
    return prButtons.get(number);
  };
  const inspectListedPr=number=>{
    const choices=$('#up-pr-choices');
    const button=prButton(number);
    choices.contains=()=>true;
    return choices.onclick({target:button});
  };
  const startStatusRead=async()=>{globalThis.startStatusRead();};
  await RENDER.update();
""" + exercise + """
})().then(result=>console.log(JSON.stringify(result)))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    return json.loads(_node(script, payload))



@pytest.mark.parametrize("fresh", [False, True])
def test_busy_check_requires_a_new_verified_status_before_offering_install(fresh):
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0;
const j=async url=>{
  if(url==='/api/v1/command')return {ok:false,busy:true};
  reads++;
  if(reads===2)throw Error('Status is unreachable');
  if(reads>2&&data.fresh)return {...data,worker_reserved:false,check_status:{...data.check_status,
    last_success_id:'second-check'}};
  return data;
};
""", """
const initiallyAvailable=!!$('#up-apply');
await click('#up-check');
const afterFailure=!!$('#up-apply');
const retry=!!$('#up-status-retry');
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
const afterPoll=$('#up-update-actions').innerHTML.includes('id="up-apply">');
return {reads,initiallyAvailable,afterFailure,retry,afterPoll};
""", _payload(fresh=fresh, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable",
                            "last_success_channel": "stable",
                            "last_success_at": "2026-11-29T23:00:00+00:00",
                            "last_success_id": "first-check"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"reads": 3, "initiallyAvailable": True,
                      "afterFailure": False, "retry": False, "afterPoll": fresh}


@pytest.mark.parametrize("action", ["#up-check"])
def test_update_actions_keep_keyboard_focus_when_polling_rerenders(action):
    result = _update_actions("""
const document={activeElement:null,body:{}};
const j=async()=>data;
""", """
const retry=$(data.action);
let oldFocused=0,newFocused=0;
retry.focus=()=>{oldFocused++;};
document.activeElement=retry;
const actions=$('#up-check-button');
let markup=actions.innerHTML;
Object.defineProperty(actions,'innerHTML',{
  get:()=>markup,
  set:value=>{
    markup=value;
    if(document.activeElement===controls[data.action])document.activeElement=document.body;
    controls[data.action]={...retry,focus(){newFocused++;document.activeElement=this;}};
  },
});
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
return {oldFocused,newFocused,replaced:$(data.action)!==retry,focused:document.activeElement===$(data.action)};
""", _payload(action=action, plugin_update_pending=True, worker_reserved=False),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"oldFocused": 0, "newFocused": 1, "replaced": True, "focused": True}


def test_preview_apply_uses_latest_install_capability():
    result = _update_actions("""
const document={activeElement:null,body:{}};
let checked=false,submissions=0;
const j=async url=>{
  if(url==='/api/v1/update/pr')return {number:22,title:'Test',checks_passed:true};
  if(url==='/api/v1/command'){checked=true;return {ok:true,state:'current'};}
  if(url==='/api/v1/update/pr/apply'){submissions++;return {ok:true};}
  return checked?{...data,install:{kind:'none',can_apply:false}}:data;
};
""", """
await inspectListedPr(22);
const enabled=!$('#up-pr-apply').disabled;
await click('#up-check');
const disabled=$('#up-pr-apply').disabled;
$('#up-pr-apply').disabled=false;
await click('#up-pr-apply');
return {enabled,disabled,submissions,visible:$('#up-pr-result').innerHTML.includes('PR #22')&&$('#up-pr-result').innerHTML.includes('>Test</a>')};
""", _payload(install={"kind": "git", "can_apply": True}))
    assert result == {"enabled": True, "disabled": True, "submissions": 0, "visible": True}


@pytest.mark.parametrize("lost", [False, True])
def test_preview_launch_preserves_a_newer_inspection(lost):
    result = _update_actions("""
let finishLaunch,rejectLaunch,guardChanged=false;
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr'){
    const {number}=JSON.parse(options.body);
    return {number,title:'Review '+number,checks_passed:true,highlights:['Summary '+number]};
  }
  if(url==='/api/v1/update/pr/apply')return new Promise((resolve,reject)=>{
    finishLaunch=resolve;
    rejectLaunch=reject;
  });
  return {...data,preview_request_guard:guardChanged?'b'.repeat(32):data.preview_request_guard,
    preview_request_pending:false,worker_reserved:false};
};
""", """
await inspectListedPr(22);
const launching=click('#up-pr-apply');
while(!finishLaunch)await Promise.resolve();
await inspectListedPr(23);
if(data.lost){
  guardChanged=true;
  rejectLaunch(Error('Reply lost'));
}else{
  finishLaunch({ok:true,run_id:'older-preview'});
}
await launching;
return {details:$('#up-pr-result').innerHTML};
""", _payload(lost=lost, install={"kind": "git", "can_apply": True}))
    assert "PR #23" in result["details"] and ">Review 23</a>" in result["details"]
    assert '<ul class="update-release-items"><li>Summary 23</li></ul>' in result["details"]


def test_plugin_command_displays_no_updates_found():
    """Display a verified no-change refresh as a successful result."""
    result = _update_actions("""
const document={activeElement:null};
const j=async url=>url==='/api/v1/command'
  ?{ok:true,updated:[],unchanged:['example'],message:'No plugin updates found.'}:data;
""", """
await click('#up-plugins');
return {message:$('#up-plugin-msg').innerHTML,rows:$('#up-plugin-panel').innerHTML};
""", _payload(plugins={"example": {"source": "test"}}), plugin_update=True)
    assert "Up to Date" in result["rows"]
    assert 'data-state="current"' in result["rows"]
    assert not result["message"]


def test_plugin_command_displays_explicit_failure_message():
    result = _update_actions("""
const document={activeElement:null};
const j=async url=>url==='/api/v1/command'?{ok:false,error:'Plugin service unavailable'}:data;
""", """
await click('#up-plugins');
return {message:$('#up-plugin-msg').innerHTML};
""", _payload(plugins={"Example": {"source": "test"}}), plugin_update=True)
    assert "Couldn’t start plugin updates." in result["message"]
    assert "update-action-error" in result["message"]


def test_save_and_check_reports_externally_changed_channel():
    result = _update_actions("""
let submitted=false;
const j=async url=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    submitted=true;
    return {ok:true,state:'current',message:'Beta checked'};
  }
  return submitted?{...data,settings:{update_channel:'alpha'}}:data;
};
""", """
$('#up-channel').value='beta';
await click('#up-channel-save');
return {selected:$('#up-channel').value,message:$('#up-msg').innerHTML};
""", _payload(settings={"update_channel": "stable"}))
    assert result["selected"] == "alpha"
    assert "The saved channel changed to Alpha" in result["message"]


def test_narrow_update_settings_keep_the_automatic_install_pause_reason():
    html = _update(_payload(
        install={"kind": "git", "can_apply": True},
        settings={"update_channel": "stable", "update_check": False,
                  "auto_update": True, "auto_update_effective": False,
                  "auto_update_reason": "update_check_disabled"},
    ))["html"]
    assert ('>Paused</span><span class="update-pause-mobile">'
            'Turn on daily checks to install updates automatically.</span>') in html
    compact_css = ui.CSS.split("@container (max-width:34rem){", 1)[1].split(
        ".update-settings thead th:first-child", 1)[0]
    assert ".update-pause-mobile{display:block" in compact_css


@pytest.mark.parametrize("selected,expected", [("stable", "beta"), ("alpha", "alpha")])
def test_update_refresh_syncs_only_an_unedited_channel_selector(selected, expected):
    result = _update_actions("""
const document={activeElement:null,body:{}};
let checked=false;
const j=async url=>{
  if(url==='/api/v1/command'){
    checked=true;
    return {ok:true,state:'current'};
  }
  return checked?{...data,settings:{...data.settings,update_channel:'beta'}}:data;
};
""", """
$('#up-channel').value=data.selected;
$('#up-channel').onchange();
await click('#up-check');
return {channel:$('#up-channel').value, summary:$('#up-settings-card').innerHTML};
""", _payload(selected=selected))
    assert result["channel"] == expected
    assert "Installed channel</th><td>Unverified</td>" in result["summary"]


@pytest.mark.parametrize("action", ["#up-check", "#up-apply"])
def test_update_deadline_requires_status_before_retry(action):
    result = _update_actions("""
const document={activeElement:null,body:{}};
let expire, signal, reads=0;
globalThis.setTimeout=(callback,delay)=>{
  if(delay!==60000&&delay!==5000)throw Error('Unexpected deadline');
  expire=callback;
  return 1;
};
globalThis.clearTimeout=()=>{expire=null;};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    signal=options.signal;
    return new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(Error('aborted'))));
  }
  reads++;
  if(reads>1)throw Error('Status is unreachable');
  return data;
};
""", """
const pending=click(data.action);
if(!signal||!expire)throw Error('No pending deadline');
expire();
await pending;
const apply=$('#up-apply');
return {aborted:signal.aborted,reads,checkDisabled:$('#up-check').disabled,
  applyVisible:!!apply,applyDisabled:apply?.disabled,retry:!!$('#up-status-retry'),
  message:$('#up-msg').innerHTML};
""", _payload(action=action, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    assert result["aborted"] and "The request timed out." in result["message"]
    assert result["reads"] == 2 and result["checkDisabled"]
    assert not result["applyVisible"] and not result["retry"]


@pytest.mark.parametrize("completion_id", ["test-update", "different"])
def test_inline_update_shows_success_only_after_its_worker_passes_health_checks(completion_id):
    """Match the completion receipt before replacing the heading."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
const running={...data,worker_reserved:true};
let update=running;
let started=false;
const j=async url=>{
  if(url==='/api/v1/command'){
    started=true;
    return {ok:true,state:'launched',run_id:'test-update'};
  }
  return started?update:data;
};
""", """
await click('#up-apply');
const restarting=$('#up-update-heading').innerHTML;
update={...running,latest_version:'',check_status:{state:'unknown',channel:'stable',reason:'build_or_channel_changed'}};
await globalThis.pollUpdateStatus(true);
const unrelated=$('#up-update-heading').innerHTML;
const duringComparison=$('#up-version-comparison').innerHTML;
update={...running,running_version:'1.21.0',worker_reserved:false,
  check_status:{state:'unknown',channel:'stable',reason:'build_or_channel_changed'},
  update_log:'START: '+data.completion_id+'; target=refs/tags/v1.21.0\\nSTATUS: APPLIED; two health passes succeeded'};
await globalThis.pollUpdateStatus(true);
const finished=$('#up-update-heading').innerHTML;
const comparison=$('#up-version-comparison').innerHTML;
const matched=globalThis.getUpdatedTarget()?.candidate==='1.21.0';
update={...update,install:{...update.install,commit:'different-build'}};
await globalThis.pollUpdateStatus(true);
return {restarting,unrelated,duringComparison,finished,comparison,matched,changed:$('#up-update-heading').innerHTML};
""", _payload(latest_version="1.21.0", worker_reserved=False, completion_id=completion_id,
              install={"kind":"git", "can_apply":True},
              check_status={"state":"available","channel":"stable","last_success_id":"checked"}),
        expose_poll=True,
        timer="const setTimeout=(fn,delay)=>delay===1000?globalThis.setTimeout(fn,0):0;")
    assert '<h2 id="update-heading" data-installing>Updating ROMarr</h2>' in result["restarting"]
    assert 'class="update-check-icon update-install-spinner" data-state="checking"' in result["restarting"]
    assert result["unrelated"] == result["restarting"]
    assert '<span>Latest release</span><strong class="update-newer">1.21</strong>' in result["duringComparison"]
    assert result["matched"] is (completion_id == "test-update")
    if completion_id == "test-update":
        assert '<h2 id="update-heading">Updates</h2>' == result["finished"]
        assert '<span>Latest release</span><strong>1.21</strong>' in result["comparison"]
        assert '<h2 id="update-heading">Updates</h2>' == result["changed"]
    else:
        assert '<h2 id="update-heading">Updates</h2>' == result["finished"]


@pytest.mark.parametrize("running_revision_matches,request_id,expected", [
    (True, "new-check", True), (False, "new-check", False), (True, "other-check", False),
])
def test_nightly_install_verification_uses_build_identity_and_does_not_require_dates(
    running_revision_matches, request_id, expected,
):
    """Optional dates cannot fail a verified install, and a stale check cannot prove one."""
    start = ui.JS.index("  const sameInstalledBuild=")
    end = ui.JS.index("  const startInstallVerification=", start)
    script = ui.JS[start:end] + """
const [matches,requestId]=JSON.parse(process.argv[2]);
const target='a'.repeat(40);
const status={
  build:{source_revision:matches?target:'b'.repeat(40)}, worker_reserved:false,
  check_status:{state:'current',channel:'nightly',in_progress:false,
    last_success_request_id:requestId,running_revision:target},
};
console.log(JSON.stringify(verifiedInstallStatus(status,{channel:'nightly',revision:target},'new-check')));
"""
    assert json.loads(_node(script, [running_revision_matches, request_id])) is expected


def test_prelaunch_status_cannot_clear_the_new_worker():
    """An idle snapshot captured before launch cannot release update controls."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
globalThis.setTimeout=()=>1;
globalThis.clearTimeout=()=>{};
let reads=0, finishOldRead;
const j=async url=>{
  if(url==='/api/v1/command')return {ok:true,state:'launched',run_id:'new-worker'};
  if(++reads===2)return new Promise(resolve=>{finishOldRead=resolve;});
  return data;
};
""", """
void globalThis.pollUpdateStatus(true);
await new Promise(resolve=>setImmediate(resolve));
if(!finishOldRead)throw Error('Pre-launch status request did not start');
await click('#up-apply');
finishOldRead({...data,worker_reserved:false});
await new Promise(resolve=>setImmediate(resolve));
return {blocked:$('#up-channel-save').disabled,message:$('#up-update-heading').innerHTML};
""", _payload(install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}, worker_reserved=False),
        expose_poll=True)
    assert result["blocked"]
    assert "Updating ROMarr" in result["message"]


def test_pr_inspection_times_out_and_reenables_the_button():
    """A stalled read-only inspection must release its control."""
    result = _update_actions("""
let deadline;
globalThis.setTimeout=callback=>{deadline=callback;return 1;};
globalThis.clearTimeout=()=>{deadline=null;};
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr'){
    return new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(Error('aborted'))));
  }
  return data;
};
""", """
const pending=inspectListedPr(357);
if(!deadline)return {enabled:false,message:''};
deadline();
await pending;
return {enabled:!prButton(357).disabled,message:$('#up-pr-inspection-message').innerHTML};
""", _payload())
    assert result["enabled"]
    assert "The request timed out." in result["message"]


def test_plugin_completion_cannot_supersede_a_manual_check():
    """A plugin refresh waits for the manual check's authoritative status."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finishPlugin,finishCheck,reads=0;
const verified={...data,check_status:{state:'available',channel:'stable',last_success_channel:'stable',last_success_id:'new'}};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='ApplyPluginUpdates')return new Promise(resolve=>{finishPlugin=resolve;});
    verified.check_status.last_success_request_id=JSON.parse(options.body).request_id;
    return {ok:true,state:'available'};
  }
  if(++reads===1)return data;
  if(reads===2)return new Promise(resolve=>{finishCheck=resolve;});
  return verified;
};
""", """
const plugin=click('#up-plugins');
const check=click('#up-check');
await new Promise(resolve=>setImmediate(resolve));
if(!finishPlugin||!finishCheck)throw Error('Expected both actions to be waiting');
finishPlugin({ok:true,updated:[]});
await new Promise(resolve=>setImmediate(resolve));
const readsBeforeCheckCompletes=reads;
finishCheck(verified);
await check;
await plugin;
await new Promise(resolve=>setImmediate(resolve));
return {readsBeforeCheckCompletes,reads,applyVisible:!!$('#up-apply'),message:$('#up-msg').innerHTML};
""", _payload(install={"kind": "git", "can_apply": True},
              plugins={"example": {"source": "https://example.org/plugin"}},
              check_status={"state": "current", "channel": "stable"}), plugin_update=True)
    assert result["readsBeforeCheckCompletes"] == 2
    assert result["reads"] == 3 and result["applyVisible"]
    assert 'class="update-check-status-text">Update available.</p>' in result["message"]


def test_exhausted_channel_wait_keeps_the_running_check_visible():
    """A known in-progress check remains visible after the wait limit."""
    result = _update_actions("""
let saved=false;
const j=async url=>{
  if(url==='/api/v1/config'){saved=true;return {ok:true};}
  if(url==='/api/v1/command')return {ok:false,busy:true};
  if(saved)return {...data,settings:{...data.settings,update_channel:'beta'},
    check_status:{state:'unknown',channel:'beta',in_progress:true}};
  return data;
};
""", """
$('#up-channel').value='beta';
const pending=click('#up-channel-save');
for(let attempt=0;attempt<10;attempt++){
  await new Promise(resolve=>setImmediate(resolve));
  if(!timers.length)throw Error('Missing channel wait');
  timers.shift()();
}
await pending;
return {checkDisabled:$('#up-check').disabled,
  retry:!!$('#up-status-retry'),apply:!!$('#up-apply'),pollQueued:timers.length>0};
""", _payload(check_status={"state": "current"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"checkDisabled": True, "retry": False, "apply": False, "pollQueued": True}


@pytest.mark.parametrize("receipt", [None, "", "   "])
def test_manual_update_requires_a_check_receipt(receipt):
    """An available release without a receipt cannot expose Update Now."""
    check = {"state": "available"}
    if receipt is not None:
        check["last_success_id"] = receipt
    result = _update(_payload(install={"kind": "git", "can_apply": True},
                              check_status=check))
    assert 'id="up-apply"' not in result["html"]


@pytest.mark.parametrize("receipt", ["unavailable", "other-check", "this-check"])
def test_manual_check_recovers_only_its_own_lost_response(receipt):
    """Accept a lost reply only when the server correlates that request."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0,writes=0,requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    writes++;
    requestId=JSON.parse(options.body).request_id;
    throw Error('Check reply lost');
  }
  if(++reads===1)return data;
  if(data.receipt==='unavailable')throw Error('Status unavailable');
  return {...data,check_status:{...data.check_status,last_success_id:'new-check',
    last_success_request_id:data.receipt==='this-check'?requestId:'a'.repeat(32)}};
};
""", """
await click('#up-check');
return {reads,writes,retry:!!$('#up-status-retry'),apply:!!$('#up-apply'),
  generated:/^[0-9a-f]{32}$/.test(requestId),message:$('#up-msg').innerHTML};
""", _payload(receipt=receipt, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable",
                            "last_success_channel": "stable", "last_success_id": "old-check"}))
    message = result.pop("message")
    assert ("Update check complete" if receipt == "this-check" else "Check reply lost") in message
    assert result == {"reads": 2, "writes": 1, "retry": False,
                      "apply": receipt == "this-check", "generated": True}


@pytest.mark.parametrize("busy", [False, True])
def test_manual_check_keyboard_focus_follows_the_enabled_action(busy):
    """Restore focus to Check Now when it is available."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0, commandStarted, finishCheck;
const started=new Promise(resolve=>{commandStarted=resolve;});
const reply=new Promise(resolve=>{finishCheck=resolve;});
const j=async url=>{
  if(url==='/api/v1/command'){
    commandStarted();
    return reply;
  }
  if(++reads===1)return data;
  return {...data,check_status:{...data.check_status,in_progress:data.busy}};
};
""", """
document.activeElement=$('#up-check');
const pending=click('#up-check');
await started;
const wasDisabled=$('#up-check').disabled;
document.activeElement=document.body;
finishCheck(data.busy?{ok:false,busy:true}:{ok:true,state:'current'});
await pending;
return {wasDisabled,focused:document.activeElement===$('#up-check')?'#up-check':null,
  enabled:document.activeElement?.disabled===false};
""", _payload(busy=busy, check_status={"state": "current"}))
    assert result["wasDisabled"]
    assert result["focused"] == (None if busy else "#up-check")
    assert result["enabled"] is (not busy)


def test_stale_manual_status_cannot_unlock_an_unverified_plugin_batch():
    """An idle snapshot taken before the batch outcome cannot enable a retry."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finishCheck,failPlugin,reads=0,writes=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='ApplyPluginUpdates'){
      writes++;
      return new Promise((_,reject)=>{failPlugin=()=>reject(Error('Plugin reply lost'));});
    }
    return {ok:true,state:'current'};
  }
  if(++reads===1)return data;
  if(reads===2)return new Promise(resolve=>{finishCheck=()=>resolve(data);});
  if(reads===3)throw Error('Status unavailable');
  return data;
};
""", """
const plugin=click('#up-plugins');
const check=click('#up-check');
await new Promise(resolve=>setImmediate(resolve));
if(!failPlugin||!finishCheck)throw Error('Expected two pending requests');
failPlugin();
await plugin;
finishCheck();
await check;
await new Promise(resolve=>setImmediate(resolve));
const blocked=$('#up-plugins').disabled,retry=!!$('#up-status-retry');
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {blocked,retry,unlocked:!$('#up-plugins').disabled,writes,reads};
""", _payload(plugin_update_pending=False, worker_reserved=False,
              plugins={"Example":{"source":"fixture"}}, check_status={"state":"current"}), plugin_update=True)
    assert result == {"blocked": True, "retry": False, "unlocked": True,
                      "writes": 1, "reads": 4}


def test_old_manual_check_cannot_redraw_reopened_update_page():
    result = _update_actions("""
let activePage='update',pageVersion=1,resume;
const document={activeElement:null,body:{}};
const j=async url=>{
  if(url==='/api/v1/command')return {ok:true,state:'available'};
  if(!resume&&document.waiting)return new Promise(resolve=>{resume=resolve;});
  return data;
};
""", """
document.waiting=true;
const pending=click('#up-check');
while(!resume)await Promise.resolve();
pageVersion++;
$('#up-update-heading').innerHTML='Reopened view';
resume(data);
await pending;
return {heading:$('#up-update-heading').innerHTML};
""", _payload(check_status={"state": "available"}))
    assert result["heading"] == "Reopened view"


def test_background_poll_does_not_supersede_a_manual_check():
    result = _update_actions("""
let resume,requestId,reads=0;
const document={activeElement:null,body:{}};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){requestId=JSON.parse(options.body).request_id;return {ok:true,state:'available'};}
  reads++;
  if(reads===1)return data;
  if(reads===2)return new Promise(resolve=>{resume=resolve;});
  return null;
};
""", """
const pending=click('#up-check');
while(!resume)await Promise.resolve();
timers.shift()();
await Promise.resolve();
resume({...data,check_status:{state:'available',channel:'stable',
  last_success_channel:'stable',last_success_id:'new-check',last_success_request_id:requestId}});
await pending;
return {reads,applyVisible:!!$('#up-apply'),message:$('#up-msg').innerHTML};
""", _payload(install={"kind": "git", "can_apply": True}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result["reads"] == 2 and result["applyVisible"]
    assert 'class="update-check-status-text">Update available.</p>' in result["message"]


@pytest.mark.parametrize("active_preview", [False, True])
def test_running_check_blocks_update_page_writes_until_status_is_idle(active_preview):
    """Keep mutation actions paused while another update check is running."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let checkActive=true, writes=[];
const j=async url=>{
  if(url==='/api/v1/update/pr')return {number:22,title:'Preview',head:'a'.repeat(40),
    base:'b'.repeat(40),checks_passed:true};
  if(url==='/api/v1/update')return {...data,check_status:{...data.check_status,in_progress:checkActive}};
  writes.push(url);
  return {ok:false};
};
""", """
if(!data.preview){
  await inspectListedPr(22);
  $('#up-pr-ack').value='APPLY PR #22';
}
const previewAction=data.preview?'#up-pr-restore':'#up-pr-apply';
const blocked=[$('#up-channel-save').disabled,$(previewAction).disabled];
await click('#up-channel-save');
await click(previewAction);
checkActive=false;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {blocked,writes,enabled:[!$('#up-channel-save').disabled,!$(previewAction).disabled]};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}
              if active_preview else None))
    assert result == {"blocked": [True, True], "writes": [], "enabled": [True, True]}


@pytest.mark.parametrize("replacement", [True, False])
def test_restore_tracks_the_visible_preview_and_blocks_conflicting_actions(replacement):
    result = _update_actions("""
let submitted=[],configWrites=0,resumeRestore,restoreHeaders;
const document={activeElement:null,body:{}};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    submitted.push(JSON.parse(options.body));
    return {ok:true,state:'current'};
  }
  if(url==='/api/v1/config'){configWrites++;throw Error('Unexpected config write');}
  if(url==='/api/v1/update/pr/restore'){
    restoreHeaders=options.headers;
    submitted.push(JSON.parse(options.body));
    return new Promise(resolve=>{resumeRestore=resolve;});
  }
  return submitted.length?{...data,preview:data.replacement?
    {number:22,head:'b'.repeat(40),backup_id:'backup-b'}:null}:data;
};
""", """
const oldHandler=$('#up-pr-restore').onclick;
await click('#up-check');
await oldHandler({target:{}});
const visible=$('#up-active-preview').innerHTML;
if(!$('#up-pr-restore'))return {visible,submitted,configWrites};
const restore=click('#up-pr-restore');
while(!resumeRestore)await Promise.resolve();
const paused=$('#up-channel-save').disabled;
await click('#up-check');
await click('#up-channel-save');
resumeRestore({ok:true});
await restore;
return {visible,submitted,paused,configWrites,
  pairedHeaders:/^[0-9a-f]{32}$/.test(restoreHeaders['X-ROMarr-Preview-Request'])
    &&restoreHeaders['X-ROMarr-Preview-Guard']===data.preview_request_guard};
""", _payload(install={"kind": "git", "can_apply": True},
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"},
              replacement=replacement, check_status={"state": "current"}))
    assert result["configWrites"] == 0
    assert result["submitted"][0]["name"] == "UpdateCheck"
    assert len(result["submitted"][0]["request_id"]) == 32
    if replacement:
        assert "Active preview: PR #22" in result["visible"]
        assert result["paused"] and result["pairedHeaders"]
        assert result["submitted"][1:] == [{"confirm": True, "backup_id": "backup-b"}]
    else:
        assert result["visible"] == "" and len(result["submitted"]) == 1


def test_preview_apply_blocks_regular_operations_until_the_preview_worker_is_launched():
    result = _update_actions("""
let submitted=[],resumePreview,previewGuard,previewRequest;
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr')return {number:22,title:'Preview',head:'a'.repeat(40),
    base:'b'.repeat(40),checks_passed:true};
  if(url==='/api/v1/update/pr/apply'){
    previewGuard=options.headers['X-ROMarr-Preview-Guard'];
    previewRequest=options.headers['X-ROMarr-Preview-Request'];
    submitted.push(JSON.parse(options.body));
    return new Promise(resolve=>{resumePreview=resolve;});
  }
  if(url!=='/api/v1/update')submitted.push(url);
  return data;
};
""", """
await inspectListedPr(22);
$('#up-pr-ack').value='APPLY PR #22';
const launch=click('#up-pr-apply');
while(!resumePreview)await Promise.resolve();
await click('#up-apply');
await click('#up-check');
await click('#up-channel-save');
resumePreview({ok:true});
await launch;
return {submitted,previewGuard,requestPresent:/^[0-9a-f]{32}$/.test(previewRequest),stillPaused:$('#up-channel-save').disabled};
""", _payload(install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    assert result == {"stillPaused": True, "previewGuard": "e" * 32, "requestPresent": True, "submitted": [{
        "number": 22, "head": "a" * 40, "base": "b" * 40,
        "confirm": True, "acknowledgement": "APPLY PR #22",
    }]}


def test_lost_preview_reply_requires_the_matching_completion_receipt():
    """Keep update actions disabled until this preview request is accounted for."""
    result = _update_actions("""
const document={activeElement:null};
let receipt='',requestId='';
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr/restore'){
    requestId=new Headers(options.headers).get('X-ROMarr-Preview-Request');
    throw Error('Connection lost');
  }
  return {...data,last_preview_request_id:receipt};
};
""", """
await click('#up-pr-restore');
const blockedWithIdleWorker=$('#up-channel-save').disabled;
receipt='b'.repeat(32);
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
const blockedWithDifferentReceipt=$('#up-channel-save').disabled;
receipt=requestId;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {blockedWithIdleWorker,blockedWithDifferentReceipt,
  unlocked:!$('#up-channel-save').disabled,hasId:/^[0-9a-f]{32}$/.test(requestId),
  accounted:$('#up-preview-message').innerHTML.includes('received the previous preview request')};
""", _payload(install={"kind": "git", "can_apply": True},
              worker_reserved=False, preview_request_pending=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}),
        timer="const setTimeout=()=>{};")
    assert result == {"blockedWithIdleWorker": True, "blockedWithDifferentReceipt": True,
                      "unlocked": True, "hasId": True, "accounted": True}


def test_reopened_update_page_respects_an_existing_worker_claim():
    result = _update_actions("""
let writes=0;
const j=async url=>{
  if(url!=='/api/v1/update')writes++;
  return data;
};
""", """
await click('#up-check');
await click('#up-channel-save');
await click('#up-pr-restore');
return {writes,restoreDisabled:$('#up-active-preview').innerHTML.includes('id="up-pr-restore" disabled'),
  refresh:$('#up-update-actions').innerHTML.includes('id="up-status-retry"')};
""", _payload(install={"kind": "git", "can_apply": True},
              worker_reserved=True,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}))
    assert result["writes"] == 0 and result["restoreDisabled"]
    assert not result["refresh"]


@pytest.mark.parametrize("saved,action", [("stable", "Save and Check"), ("nightly", "Check Now")])
def test_browse_nightly_guides_the_user_based_on_the_saved_channel(saved, action):
    result = _update_actions("const j=async()=>data;", """
const channel=$('#up-channel');
channel.value='nightly';
channel.onchange();
return {message:$('#up-nightly-guidance').textContent,hidden:$('#up-releases').hidden};
""", _payload(settings={"update_channel": saved}))
    assert result["hidden"] and action in result["message"]


@pytest.mark.parametrize("terminal", [
    "STATUS: CODE ROLLED BACK; RECOVERY REQUIRED",
    "STATUS: ROLLBACK BLOCKED; RECOVERY REQUIRED",
])
def test_worker_status_survives_restart_and_reports_recovery(terminal):
    result = _update_actions("""
let reads=0;
const j=async url=>{
  if(url==='/api/v1/command')return {ok:true,state:'launched',run_id:'current'};
  reads++;
  if(reads===2)throw Error('Restart in progress');
  if(reads===3)return {...data,worker_reserved:true,
    update_log:'START: previous; test\\nSTATUS: APPLIED; two health passes succeeded'};
  if(reads===4)return {...data,worker_reserved:true,
    update_log:'START: current; test\\n'+data.terminal};
  return data;
};
""", """
await click('#up-apply');
for(let i=0;i<3;i++){
  timers.shift()();
  while(!timers.length)await Promise.resolve();
}
now+=46000;
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
return {reads,message:$('#up-msg').innerHTML,retry:!!$('#up-status-retry')};
""", _payload(terminal=terminal, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}),
        timer="let now=Date.now();Date.now=()=>now;const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result["reads"] == 4 and not result["retry"]
    assert terminal in result["message"] and "update-action-error" in result["message"]


def test_plugin_failure_remains_visible_when_inventory_becomes_empty():
    result = _update_actions("""
let updated=false;
const document={activeElement:null};
const j=async url=>{
  if(url==='/api/v1/command'){
    updated=true;
    return {ok:false,updated:[],failed:{Example:'test failure'}};
  }
  return updated?{...data,plugins:{}}:data;
};
""", """
await click('#up-plugins');
return {inventory:$('#up-plugin-panel').innerHTML,settings:$('#up-settings-card').innerHTML,
  hasButton:!!$('#up-plugins'),persistentRegion:root.innerHTML.includes('id="up-plugin-msg" role="status"'),
  message:$('#up-plugin-msg').innerHTML,detached:$('#up-plugin-detached-result').innerHTML};
""", _payload(plugins={"Example": {"source": "test"}}), plugin_update=True)
    assert result["persistentRegion"] and not result["hasButton"]
    assert "No ROM Hub plugins have a supported update source." in result["settings"]
    assert not result["inventory"]
    assert "Example: Update failed" in result["detached"]
    assert not result["message"]


@pytest.mark.parametrize("put_ok", [True, False])
def test_channel_summary_preserves_confirmed_save_after_failed_checks(put_ok):
    result = _update_actions("""
let reads=0,checks=0;
const j=async url=>{
  if(url==='/api/v1/config'){
    if(!data.put_ok)throw Error('Save rejected');
    return {};
  }
  if(url==='/api/v1/command'){checks++;throw Error('Check offline');}
  if(++reads>1)throw Error('Status offline');
  return data;
};
""", """
$('#up-channel').value='beta';
await click('#up-channel-save');
return {checks,summary:$('#up-settings-card').innerHTML,
  message:$('#up-msg').innerHTML,saved:$('#up-channel-saved').innerHTML};
""", _payload(put_ok=put_ok, settings={"update_channel": "stable"}))
    assert result["checks"] == int(put_ok)
    assert "Installed channel</th><td>Unverified</td>" in result["summary"]
    assert ("Channel saved" in result["saved"]) is put_ok
    assert ("Check offline" if put_ok else "Save rejected") in result["message"]


@pytest.mark.parametrize("busy_checks", [1, 2])
def test_save_and_check_retries_when_the_old_check_finishes(busy_checks):
    result = _update_actions("""
let saved=false,checks=0,requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config'){saved=true;return {};}
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return ++checks<=data.busy_checks?{ok:false,busy:true}:{ok:true,state:'current',message:'Beta checked'};
  }
  return saved?{...data,settings:{update_channel:'beta'},check_status:{state:'current',
    channel:'beta',last_success_channel:'beta',last_success_id:checks>data.busy_checks?'new-check':'',last_success_request_id:requestId}}:data;
};
""", """
$('#up-channel').value='beta';
const save=click('#up-channel-save');
for(let step=0;step<data.busy_checks;step++){
  await new Promise(resolve=>setImmediate(resolve));
  timers.shift()?.();
}
await save;
return {checks,message:$('#up-channel-saved').innerHTML};
""", _payload(busy_checks=busy_checks, settings={"update_channel": "stable"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result["checks"] == busy_checks + 1
    assert "✓</span> Channel saved" in result["message"]


@pytest.mark.parametrize("change_selection", [False, True])
def test_channel_check_after_busy_wait_expires(change_selection):
    result = _update_actions("""
const document={activeElement:null,body:{}};
let saved=false,idle=false,checks=0,requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config'){saved=true;return {};}
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    checks++;
    return idle?{ok:true,state:'current'}:{ok:false,busy:true};
  }
  return saved?{...data,settings:{update_channel:'beta'},check_status:{
    state:'current',channel:'beta',in_progress:!idle,last_success_channel:'beta',
    last_success_id:checks>1?'beta-check':'',last_success_request_id:requestId}}:data;
};
""", """
$('#up-channel').value='beta';
const save=click('#up-channel-save');
for(let step=0;step<10;step++){
  await new Promise(resolve=>setImmediate(resolve));
  timers.shift()?.();
}
await save;
const before=checks;
if(data.change_selection){
  $('#up-channel').value='rc';
  $('#up-channel').onchange();
}
idle=true;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {before,checks,selected:$('#up-channel').value};
""", _payload(change_selection=change_selection, settings={"update_channel": "stable"},
              worker_reserved=False, check_status={"state":"current", "channel":"stable"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"before": 1, "checks": 2,
                      "selected": "rc" if change_selection else "beta"}


def test_failed_check_displays_last_successful_release_for_the_same_channel():
    html = _update(_payload(
        install={"kind": "git", "can_apply": True}, settings={"update_channel": "stable"},
        latest_version="9.9.9", check_status={"state": "error", "channel": "stable",
            "last_success_channel": "stable", "last_success_version": "1.8.2",
            "last_success_at": "2026-11-29T12:00:00Z"},
    ))["html"]
    assert "Last known release</span><strong>1.8.2" in html
    assert 'Last checked <time datetime="2026-11-29T12:00:00.000Z"' in html
    assert 'id="up-apply"' not in html and "9.9.9" not in html


@pytest.mark.parametrize("worker_status", ["idle", "busy", "offline"])
def test_lost_apply_response_keeps_apply_hidden_until_a_new_check(worker_status):
    result = _update_actions("""
const document={activeElement:null,body:{}};
let applies=0,reads=0,requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='UpdateCheck'){
      requestId=JSON.parse(options.body).request_id;
      return {ok:true,state:'available'};
    }
    applies++;
    throw Error('Response lost');
  }
  if(++reads>1&&data.worker_status==='offline')throw Error('Status offline');
  return {...data,worker_reserved:reads>1&&data.worker_status==='busy',
    check_status:{...data.check_status,last_success_id:requestId?'fresh-check':'first-check',last_success_request_id:requestId}};
};
""", """
await click('#up-apply');
const afterLoss=$('#up-update-actions').innerHTML;
if(data.worker_status==='idle')await click('#up-check');
return {applies,reads,afterLoss,afterCheck:!!$('#up-apply')};
""", _payload(worker_status=worker_status, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable",
                            "last_success_channel": "stable"}))
    assert result["applies"] == 1
    assert result["reads"] == (3 if worker_status == "idle" else 2)
    assert 'id="up-apply"' not in result["afterLoss"]
    assert "Refresh status" not in result["afterLoss"]
    assert result["afterCheck"] == (worker_status == "idle")


def test_stale_nightly_comparison_cannot_override_installed_build_identity():
    html = _update(_payload(
        running_version="0.0.0+unknown", settings={"update_channel": "nightly"},
        build={"type": "development", "source_ref": "refs/heads/main",
               "source_revision": "b" * 40, "source_repository": "BlizzHacker/romarr"},
        check_status={"state": "unknown", "reason": "nightly_build_changed",
                      "running_revision": "a" * 40},
    ))["html"]
    assert "<span>Installed build date</span><strong>—</strong>" in html
    assert "<span>Latest build date</span><strong>—</strong>" in html
    assert "<span>Source revision</span><strong><code" in html
    assert ">bbbbbbbb</code>" in html
    assert "aaaaaaaa" not in html


def test_windows_update_method_uses_the_local_launcher_marker(monkeypatch):
    """Only a local packaged Windows backend identifies itself as Windows."""
    monkeypatch.setenv("ROMARR_DESKTOP", "1")
    assert 'id="page" data-romarr-update-method="windows"' in ui.page()
    monkeypatch.delenv("ROMARR_DESKTOP")
    assert 'data-romarr-update-method="windows"' not in ui.page()


def test_lxc_update_method_uses_the_installer_marker(monkeypatch):
    """Identify LXC only when the installer marks the local service."""
    monkeypatch.delenv("ROMARR_DESKTOP", raising=False)
    monkeypatch.setenv("ROMARR_INSTALL_METHOD", "lxc")
    assert 'id="page" data-romarr-update-method="lxc"' in ui.page()
    monkeypatch.setenv("ROMARR_INSTALL_METHOD", "unknown")
    assert "data-romarr-update-method" not in ui.page()


@pytest.mark.parametrize("marker", ["", "lxc"])
def test_installer_marker_selects_lxc_guidance_for_git_backed_service(marker):
    """Use the installer update instructions for an installer-managed Git checkout."""
    result = _update_actions("""
root.dataset={romarrUpdateMethod:data.marker};
const j=async()=>data;
""", """
return {html:root.innerHTML+Object.values(controls).map(control=>control.innerHTML).join(''),
  canApply:!!$('#up-apply')};
""", _payload(marker=marker, install={"kind": "git", "worker_tools_available": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    if marker == "lxc":
        assert "Proxmox LXC" in result["html"]
        assert "Run the Proxmox LXC updater." in result["html"]
    else:
        assert "Git checkout" in result["html"]
        assert "Run the Proxmox LXC updater." not in result["html"]
    assert result["canApply"]


@pytest.mark.parametrize("check", [
    {"state": "available", "channel": "nightly", "running_revision": "a" * 40},
    {"state": "available", "channel": "nightly", "running_revision": "a" * 40,
     "latest_revision": "a" * 40},
    {"state": "available", "channel": "stable"},
])
def test_update_page_cannot_offer_install_for_invalid_or_stale_nightly_verdict(check):
    """Require a consistent comparison for the current channel before offering an update."""
    html = _update(_payload(
        check_status={"last_success_id": "checked", **check}, settings={"update_channel": "nightly"},
        install={"kind": "git", "can_apply": True},
    ))["html"]
    assert 'id="update-heading">Updates</h2>' in html
    assert 'id="up-apply"' not in html

@pytest.mark.parametrize("catalog", ["#up-releases", "#up-pr-list"])
def test_update_catalog_displays_http_failure(catalog):
    result = _update_actions("""
const j=async url=>url==='/api/v1/update'?data:{message:'Service unavailable'};
""", """
commandResponseStatus=503;
$('#up-channel').value='stable';
await click(data.catalog);
const message=data.catalog==='#up-pr-list'?'#up-pr-catalogue-message':'#up-release-message';
return {message:$(message).innerHTML,enabled:!$(data.catalog).disabled};
""", _payload(catalog=catalog))
    assert result["enabled"]
    assert "Service unavailable" in result["message"]
    assert "There are no" not in result["message"]


@pytest.mark.parametrize("catalogue_error", [False, True])
def test_pr_list_recovers_after_an_empty_or_unavailable_catalogue(catalogue_error):
    """Hide the search when browsing returns no results or cannot load the catalogue."""
    result = _update_actions("""
let browses=0;
const j=async url=>{
  if(url==='/api/v1/update/prs'){
    if(++browses===1)return data.catalogue_error?{error:'Catalogue unavailable'}:{items:[]};
    return {items:[{number:42,title:'An open pull request'}]};
  }
  return data;
};
""", """
await click('#up-pr-list');
const hidden=$('#up-pr-browser').hidden;
const message=$('#up-pr-catalogue-message').innerHTML;
await click('#up-pr-list');
return {hidden,message,browses,visible:!$('#up-pr-browser').hidden,html:root.innerHTML};
""", _payload(catalogue_error=catalogue_error))
    assert result["hidden"]
    assert ("Catalogue unavailable" if catalogue_error else "No open pull requests") in result["message"]
    assert result["browses"] == 2 and result["visible"]
    assert 'id="up-pr-pages"' in result["html"]
    assert 'id="up-pr-search"' not in result["html"]
    assert 'id="up-pr-number"' not in result["html"]
    assert 'id="up-pr-inspect"' not in result["html"]


def test_channel_wait_spends_one_deadline_on_a_stalled_status_read():
    result = _update_actions("""
let now=0, saved=false, reads=0, expire, statusTimeout;
Date.now=()=>now;
globalThis.setTimeout=(callback,delay)=>{expire=callback;statusTimeout=delay;return 1;};
globalThis.clearTimeout=()=>{expire=null;};
const j=async(url,options)=>{
  if(url==='/api/v1/config'){saved=true;return {ok:true};}
  if(url==='/api/v1/command')return {ok:false,busy:true};
  reads++;
  if(!saved)return data;
  return new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(Error('aborted'))));
};
""", """
$('#up-channel').value='beta';
const pending=click('#up-channel-save');
while(!timers.length)await Promise.resolve();
now=1000;
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
const budget=statusTimeout;
now+=budget;
expire();
await pending;
return {budget,reads,saveEnabled:!$('#up-channel').disabled,
  retry:!!$('#up-status-retry'),message:$('#up-msg').innerHTML};
""", _payload(settings={"update_channel":"stable"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result["budget"] == 14000 and result["reads"] == 2
    assert result["saveEnabled"] and not result["retry"]
    assert "Refresh status" not in result["message"]


@pytest.mark.parametrize("same_guard", [True, False])
def test_stalled_preview_allows_only_a_guarded_explicit_retry(same_guard):
    result = _update_actions("""
let expire, attempts=[], signal;
globalThis.setTimeout=callback=>{expire=callback;return 1;};
globalThis.clearTimeout=()=>{expire=null;};
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr/restore'){
    attempts.push({id:options.headers['X-ROMarr-Preview-Request'],
      guard:options.headers['X-ROMarr-Preview-Guard'],payload:options.body});
    if(attempts.length>1)return {ok:true,run_id:'repeat-worker'};
    signal=options.signal;
    return new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(Error('aborted'))));
  }
  return {...data,preview_request_guard:attempts.length&&!data.same_guard?'b'.repeat(32):data.preview_request_guard};
};
""".replace("const confirm=()=>true;\n", ""), """
const launch=click('#up-pr-restore');
expire();
await launch;
const retry=!!$('#up-preview-retry');
const message=$('#up-preview-message').innerHTML;
if(retry)await click('#up-preview-retry');
return {retry,aborted:signal.aborted,attempts,message,unlocked:!$('#up-channel-save').disabled};
""", _payload(install={"kind": "git", "can_apply": True},
              same_guard=same_guard, preview_request_guard="a" * 32,
              worker_reserved=False, preview_request_pending=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}))
    assert result["aborted"] and result["retry"] is same_guard
    assert result["unlocked"] is (not same_guard)
    expected = "Couldn’t confirm the preview action." if same_guard else "The preview changed."
    assert expected in result["message"]
    first = result["attempts"][0]
    assert len(first["id"]) == 32 and first["guard"] == "a" * 32
    assert result["attempts"] == ([first, first] if same_guard else [first])



def test_plugin_update_timeout_blocks_retry_until_fresh_idle_status():
    """An uncertain batch cannot be submitted again before checking server status."""
    result = _update_actions("""
const document={activeElement:null};
let fireDeadline, commandTimeout, writes=0, failStatus=false;
globalThis.setTimeout=(callback,delay)=>{fireDeadline=callback;return commandTimeout=delay;};
globalThis.clearTimeout=()=>{};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    writes++;
    failStatus=true;
    return new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(Error('aborted'))));
  }
  if(failStatus)throw Error('Status unavailable');
  return {...data,plugin_update_pending:false};
};
""", """
const pending=click('#up-plugins');
const batchTimeout=commandTimeout;
fireDeadline();
await pending;
const blocked=$('#up-plugins').disabled;
const message=$('#up-plugin-msg').innerHTML;
await click('#up-plugins');
failStatus=false;
const retry=recoveryTimers.shift();
if(!retry)throw Error('The controller did not schedule status recovery');
retry();
await new Promise(resolve=>setImmediate(resolve));
return {batchTimeout,blocked,message,writes,unlocked:!$('#up-plugins').disabled};
""", _payload(plugins={"Example":{"source":"fixture"}},plugin_update_pending=False), plugin_update=True,
        timer="const recoveryTimers=[];const setTimeout=(fn,delay)=>{if(delay===1000)recoveryTimers.push(fn);};")
    assert result["batchTimeout"] == 300000
    assert result["blocked"] and result["unlocked"] and result["writes"] == 1
    assert "Couldn’t confirm the plugin update." in result["message"]


@pytest.mark.parametrize("blocked", [False, True])
def test_plugin_update_recovers_its_receipt_after_the_reply_is_lost(blocked):
    result = _update_actions("""
const document={activeElement:null};
let requestId='',published=false;
const updated={source:'https://git.romarr.app/romarr/rom-hub-homebrew',ref:'v1',commit:'a'.repeat(40)};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    throw Error('Reply lost');
  }
  if(!published)return {...data,plugin_update_pending:!!requestId};
  return {...data,plugin_update_pending:false,plugins:{homebrew:updated},
    plugin_update_result:{request_id:requestId,result:data.blocked?{ok:false,error:'Update rejected'}:
      {ok:true,updated:[],unchanged:['homebrew'],migrated:{homebrew:updated}}}};
};
""", """
await click('#up-plugins');
published=true;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {requestId,html:$('#up-plugin-panel').innerHTML,message:$('#up-plugin-msg').innerHTML};
""", _payload(plugins={"homebrew":{"source":"https://github.com/BlizzHacker/rom-hub-homebrew",
                                     "ref":"v1","commit":"a"*40}},plugin_update_pending=False, blocked=blocked),
      plugin_update=True)
    assert len(result["requestId"]) == 32
    assert "Result unconfirmed" not in result["html"]
    if blocked:
        assert "Couldn’t start plugin updates." in result["message"]
    else:
        assert "Up to Date" in result["html"]
        assert result["message"] == ""


def test_plugin_update_keeps_its_older_receipt_when_the_post_fails():
    result = _update_actions("""
const document={activeElement:null};
let requestId='', published=false, rejectPost;
const moved={source:'https://git.romarr.app/romarr/rom-hub-homebrew',ref:'v1',commit:'a'.repeat(40)};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return new Promise((_,reject)=>{rejectPost=reject;});
  }
  if(!published)return {...data,plugin_update_pending:false};
  return {...data,plugin_update_pending:false,plugins:{homebrew:moved},
    plugin_update_result:{request_id:'f'.repeat(32),result:{ok:false}},
    plugin_update_receipts:{[requestId]:{request_id:requestId,
      result:{ok:true,updated:[],unchanged:['homebrew'],migrated:{homebrew:moved}}}}};
};
""", """
const post=click('#up-plugins');
await new Promise(resolve=>setImmediate(resolve));
published=true;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
rejectPost(Error('Reply lost after receipt arrived'));
await post;
return {html:$('#up-plugin-panel').innerHTML,message:$('#up-plugin-msg').innerHTML};
""", _payload(plugins={"homebrew":{"source":"https://github.com/BlizzHacker/rom-hub-homebrew",
                                   "ref":"v1","commit":"a"*40}}, plugin_update_pending=False,
              worker_reserved=False, settings={"update_check":False}), plugin_update=True)
    assert "Up to Date" in result["html"] and "Result unconfirmed" not in result["html"]
    assert result["message"] == ""


def test_check_now_recovers_without_a_status_refresh_button():
    """The automatic status read unlocks Check Now without another user action."""
    result = _update_actions("""
let reads=0;
const j=async()=>({...data,check_status:{...data.check_status,in_progress:++reads===1}});
""", """
const initialDisabled=$('#up-check').disabled;
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
return {initialDisabled,retry:!!$('#up-status-retry'),enabled:!$('#up-check').disabled};
""", _payload(worker_reserved=False),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"initialDisabled": True, "retry": False, "enabled": True}


@pytest.mark.parametrize("reply_lost", [False, True])
def test_plugin_result_remains_visible_while_inventory_refresh_is_retried(reply_lost):
    """Keep inventory stale after an acknowledged or unverified batch."""
    result = _update_actions("""
const document={activeElement:null};
let writes=0, failInventory=false;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    writes++;
    failInventory=true;
    if(data.replyLost)throw Error('Plugin update reply lost');
    return {ok:true,updated:['Example'],message:'Plugin updated'};
  }
  if(failInventory)throw Error('Inventory unavailable');
  if(!writes)return data;
  return {...data,plugins:{Example:{source:'fixture',commit:'b'.repeat(40),version:'2.0.0',
    update_check:{status:'current',last_success:2}}}};
};
""", """
await click('#up-plugins');
const note=$('#up-plugin-inventory-note');
const warning=note.textContent;
const oldInventory=$('#up-plugin-panel').innerHTML??$('#page').innerHTML;
const retry=!!$('#up-status-retry');
const blocked=$('#up-plugins').disabled;
failInventory=false;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {warning,oldInventory,retry,blocked,enabled:!$('#up-plugins').disabled,
  cleared:note.hidden,writes,message:$('#up-plugin-msg').innerHTML,inventory:$('#up-plugin-panel').innerHTML};
""", _payload(plugins={"Example":{"source":"fixture","commit":"a"*40,"version":"1.0.0"}},
              plugin_update_pending=False, replyLost=reply_lost), plugin_update=True)
    assert result["warning"] == "Installed plugin revisions could not be refreshed."
    assert not result["retry"] and result["cleared"] and result["writes"] == 1
    assert result["blocked"] and result["enabled"]
    assert "1.0.0" in result["oldInventory"] and "2.0.0" in result["inventory"]
    assert "Updated" not in result["oldInventory"]
    expected = "Result unconfirmed" if reply_lost else "Updated from 1.0.0"
    assert expected in result["inventory"]
    assert ("Couldn’t confirm the plugin update." in result["message"]) is reply_lost


@pytest.mark.parametrize("action", ["#up-check", "#up-channel-save"])
@pytest.mark.parametrize("receipt", ["old", "other-check", "this-check"])
def test_successful_check_reply_requires_its_own_new_status_receipt(action, receipt):
    """A successful command does not authorize a different request's receipt."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:'available'};
  }
  if(!requestId||data.receipt==='old')return data;
  return {...data,check_status:{...data.check_status,last_success_id:'new',
    last_success_request_id:data.receipt==='this-check'?requestId:'f'.repeat(32)}};
};
""", """
$('#up-channel').value='stable';
await click(data.action);
return {apply:!!$('#up-apply'),generated:/^[0-9a-f]{32}$/.test(requestId)};
""", _payload(action=action, receipt=receipt, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable",
                            "last_success_channel": "stable", "last_success_id": "old"}))
    assert result == {"apply": receipt == "this-check", "generated": True}


def test_catalogue_error_does_not_overwrite_channel_result():
    result = _update_actions("""
const document={activeElement:null,body:{}};
let rejectCatalogue;
const j=async url=>{
  if(url==='/api/v1/update/prs')return new Promise((_,reject)=>{rejectCatalogue=reject;});
  return data;
};
""", """
$('#up-advanced-message').innerHTML='Channel saved';
const pending=click('#up-pr-list');
rejectCatalogue(Error('Catalogue unavailable'));
await pending;
return {advanced:$('#up-advanced-message').innerHTML,catalogue:$('#up-pr-catalogue-message').innerHTML};
""", _payload())
    assert result["advanced"] == "Channel saved"
    assert "Catalogue unavailable" in result["catalogue"]


def test_update_replaces_previous_page_before_waiting_for_status():
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    setup = _BASE.replace("const j=async()=>data;", """
let finish;
const j=()=>new Promise(resolve=>{finish=resolve;});
""")
    exercise = """
(async()=>{
  root.innerHTML='<button>Previous page action</button>';
  const pending=RENDER.update();
  const loading=root.innerHTML;
  finish(data);
  await pending;
  console.log(JSON.stringify(loading));
})().catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    source = setup + _helpers() + ui.JS[start:stop] + exercise
    loading = json.loads(_node(source, _payload()))
    assert "Reading update status" in loading
    assert "Previous page action" not in loading


def test_apply_replacement_in_final_markup_stays_disabled_while_worker_is_reserved():
    html = _update(_payload(install={"kind": "git", "can_apply": True},
                            check_status={"state": "available", "last_success_id": "checked"}, worker_reserved=True))["html"]
    assert 'id="up-apply" disabled' in html
    assert 'id="up-status-retry"' not in html


@pytest.mark.parametrize("action,region", [
    ("#up-check", "#up-msg"), ("#up-channel-save", "#up-advanced-message"),
])
@pytest.mark.parametrize("channel", ["stable", "beta"])
def test_inconclusive_check_preserves_its_explanation(action, region, channel):
    """An acknowledged unknown comparison explains why there is no Apply."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let checked=false;
const j=async url=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    checked=true;
    return {ok:true,state:'unknown',message:'This development build has no Stable comparison.'};
  }
  return checked?{...data,check_status:{...data.check_status,state:'unknown',channel:data.channel}}:data;
};
""", """
$('#up-channel').value='stable';
await click(data.action);
return {message:$(data.region).innerHTML,apply:!!$('#up-apply')};
""", _payload(action=action, region=region, channel=channel, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable", "last_success_id": "old"}))
    assert ("This development build has no Stable comparison." in result["message"]) is (channel == "stable")
    assert not result["apply"]


def test_release_catalogue_failure_keeps_the_completed_channel_save():
    """A late catalogue response owns only the Browse Releases status region."""
    result = _update_actions("""
let rejectCatalogue,requestId;
const j=async(url,options)=>{
  if(url.startsWith('/api/v1/update/releases'))return new Promise((_,reject)=>{rejectCatalogue=reject;});
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:'available',message:'Beta checked'};
  }
  return requestId?{...data,settings:{update_channel:'beta'},
    check_status:{state:'available',channel:'beta',last_success_channel:'beta',last_success_id:'new',last_success_request_id:requestId}}:data;
};
""", """
$('#up-channel').value='beta';
const browsing=click('#up-releases');
await click('#up-channel-save');
rejectCatalogue(Error('Catalogue unavailable'));
await browsing;
return {save:$('#up-advanced-message').innerHTML,catalogue:$('#up-release-message').innerHTML};
""", _payload())
    assert "Beta checked" in result["save"]
    assert "Catalogue unavailable" in result["catalogue"]


@pytest.mark.parametrize("action", ["#up-check", "#up-channel-save"])
@pytest.mark.parametrize("receipt_matches", [False, True])
def test_poll_replaces_a_lost_check_error_only_for_the_same_receipt(action, receipt_matches):
    """Polling preserves a known running check and clears only its own error."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0,requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    throw Error('Check reply lost');
  }
  if(++reads===1)return data;
  return {...data,settings:{update_channel:data.channel},check_status:{
    state:'available',channel:data.channel,last_success_channel:data.channel,
    last_success_id:reads===2?'old':'new',
    last_success_request_id:reads===2?'':data.receiptMatches?requestId:'b'.repeat(32),
    in_progress:reads===2}};
};
""", """
$('#up-channel').value=data.channel;
const message='#up-msg';
await click(data.action);
const during={heading:$('#up-update-heading').innerHTML,apply:!!$('#up-apply'),
  checkDisabled:$('#up-check').disabled,
  scheduled:timers.length>0,message:$(message).innerHTML};
timers.shift()?.();
await new Promise(resolve=>setImmediate(resolve));
return {during,applyAfterPoll:!!$('#up-apply'),reads,message:$(message).innerHTML};
""", _payload(action=action, receiptMatches=receipt_matches,
              channel="stable" if action == "#up-check" else "beta",
              install={"kind": "git", "can_apply": True}, worker_reserved=False,
              check_status={"state": "available", "channel": "stable", "last_success_id": "old"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert "Checking for Updates" in result["during"]["heading"]
    assert result["during"]["scheduled"] and result["during"]["checkDisabled"]
    assert not result["during"]["apply"] and "Check reply lost" in result["during"]["message"]
    assert result["applyAfterPoll"] is receipt_matches and result["reads"] == 3
    assert ("Update check complete" if receipt_matches else "Check reply lost") in result["message"]


def test_acknowledged_apply_keeps_same_receipt_hidden_after_worker_stops():
    """Only a new check can re-enable Apply after an acknowledged launch."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let requestId;
const j=async (url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='ApplyUpdate')return {ok:true,state:'launched',run_id:'run'};
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:'available'};
  }
  return {...data,check_status:{...data.check_status,last_success_id:requestId?'new':'old',last_success_request_id:requestId}};
};
""", """
await click('#up-apply');
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
const afterWorker=!!$('#up-apply');
await click('#up-check');
return {afterWorker,fresh:!!$('#up-apply')};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              check_status={"state": "available", "channel": "stable", "last_success_channel": "stable",
                            "last_success_id": "old"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"afterWorker": False, "fresh": True}


def test_git_without_worker_tools_has_no_in_app_controls():
    """A Git source install alone cannot promise an in-app update."""
    html = _update(_payload(install={"kind": "git", "can_apply": True, "worker_tools_available": False},
                            check_status={"state": "available", "last_success_id": "new"}))["html"]
    assert '<td>Manual</td>' in html and 'id="up-apply"' not in html
    assert ('Update method<span class="update-package-mobile">'
            'Install updates using your original setup. In-app updates require Git and systemd tools.'
            '</span></th><td>Manual</td>') in html
    compact_css = ui.CSS.split("@container (max-width:34rem){", 1)[1].split(
        ".update-settings thead th:first-child", 1)[0]
    assert ".update-package-mobile,.update-pause-mobile{display:block" in compact_css


def test_docker_update_method_is_manual():
    """Docker shows its image-update guidance next to the manual status."""
    html = _update(_payload(install={"kind": "docker", "can_apply": False}))["html"]
    assert '<th scope="row">Update method</th><td>Manual</td>' in html
    assert 'Update the container image from your Docker host.' in html


def test_compact_git_update_method_keeps_the_service_prerequisite():
    """An eligible Git installation still explains the service prerequisite on mobile."""
    html = _update(_payload(install={"kind": "git", "can_apply": True}))["html"]
    assert ('Update method<span class="update-package-mobile">'
            'Select Update Now when an update is available. The ROMarr systemd service must be active.'
            '</span></th><td>In-app</td>') in html


def test_preview_retry_confirms_the_saved_target_when_another_pr_is_visible():
    """Decline or retry the original request explicitly, preserving its payload."""
    result = _update_actions("""
const prompts=[], attempts=[];
let acceptRetry=false;
globalThis.previewConfirm=message=>{
  prompts.push(message);
  return !message.startsWith('Retry')||acceptRetry;
};
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr'){
    const {number}=JSON.parse(options.body);
    return {number,title:'Review '+number,head:(number===22?'a':'b').repeat(40),
      base:'c'.repeat(40),checks_passed:true};
  }
  if(url==='/api/v1/update/pr/apply'){
    attempts.push([options.headers['X-ROMarr-Preview-Request'],options.headers['X-ROMarr-Preview-Guard'],options.body]);
    if(attempts.length===1)throw Error('Reply lost');
    return {ok:true,run_id:'preview'};
  }
  return data;
};
""", """
await inspectListedPr(22);
$('#up-pr-ack').value='APPLY PR #22';
await click('#up-pr-apply');
await inspectListedPr(23);
await click('#up-preview-retry');
const declined=attempts.length;
acceptRetry=true;
await click('#up-preview-retry');
return {declined,prompts,attempts,visible:$('#up-pr-result').innerHTML.includes('PR #23')&&$('#up-pr-result').innerHTML.includes('>Review 23</a>')};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              preview_request_pending=False))
    assert result["visible"] and result["declined"] == 1
    assert result["prompts"] == ["Retry applying PR #22 at aaaaaaaaaaaa?"] * 2
    assert result["attempts"][0] == result["attempts"][1]


def test_older_status_read_does_not_certify_refreshed_plugin_inventory():
    """Keep the stale warning until a read begun after the batch succeeds."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let resolveBatch, resolveOldInventory, statusReads=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='ApplyPluginUpdates')return new Promise(resolve=>{resolveBatch=resolve;});
    return {ok:true,state:'current'};
  }
  if(++statusReads===1)return data;
  if(statusReads===2)return new Promise(resolve=>{resolveOldInventory=()=>resolve(data);});
  throw Error('Inventory refresh failed');
};
""", """
const plugin=click('#up-plugins');
const check=click('#up-check');
while(!resolveOldInventory)await Promise.resolve();
resolveBatch({ok:true,updated:['Example'],message:'Plugin updated'});
await plugin;
resolveOldInventory();
await check;
await new Promise(resolve=>setImmediate(resolve));
return {warning:$('#up-plugin-inventory-note').textContent,
  result:$('#up-plugin-panel').innerHTML,retry:!!$('#up-status-retry'),statusReads};
""", _payload(plugins={"Example":{"source":"fixture","commit":"a"*40}},plugin_update_pending=False), plugin_update=True)
    assert result["statusReads"] >= 3 and not result["retry"]
    assert "could not be refreshed" in result["warning"]
    assert "Updated" not in result["result"]


def test_status_retry_coalesces_clicks_while_a_read_is_pending():
    """Repeated clicks share the one outstanding status read."""
    result = _update_actions("""
let reads=0, resolvePending;
const j=async()=>{
  if(++reads===1)return data;
  return new Promise(resolve=>{resolvePending=resolve;});
};
""", """
startStatusRead();
startStatusRead();
const whilePending=reads;
resolvePending({...data,plugin_update_pending:false});
await new Promise(resolve=>setImmediate(resolve));
return {whilePending,hasRetry:!!$('#up-status-retry')};
""", _payload(worker_reserved=False, plugin_update_pending=True),
        timer="const setTimeout=()=>{};")
    assert result == {"whilePending": 2, "hasRetry": False}


def test_save_and_check_preserves_a_completed_status_after_a_lost_reply():
    """A fresh recovery receipt is enough after the channel was saved."""
    result = _update_actions("""
let reads=0,requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    throw Error('Check reply lost');
  }
  if(++reads===1)return data;
  return {...data,settings:{update_channel:'beta'},check_status:{
    state:'available',channel:'beta',last_success_channel:'beta',
    last_success_id:'new',last_success_request_id:requestId,in_progress:false}};
};
""", """
$('#up-channel').value='beta';
await click('#up-channel-save');
return {message:$('#up-advanced-message').innerHTML,apply:!!$('#up-apply')};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              check_status={"state": "available", "channel": "stable", "last_success_id": "old"}))
    assert result["apply"]
    assert "Update check complete" in result["message"]


def test_plugin_poll_warning_clears_without_overwriting_a_batch_failure():
    """Polling status must never replace the affected plugin names."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let requestId, failInventory=false;
const j=async(url,opt)=>{
  if(url==='/api/v1/command'){
    const command=JSON.parse(opt.body);
    if(command.name==='ApplyPluginUpdates'){
      failInventory=true;
      return {ok:false,updated:[],failed:{Example:'fixture failure'}};
    }
    requestId=command.request_id;
    return {ok:true,state:'available'};
  }
  if(failInventory)throw Error('Status unavailable');
  return requestId?{...data,check_status:{
    state:'available',channel:'stable',last_success_channel:'stable',
    last_success_id:'new',last_success_request_id:requestId}}:data;
};
""", """
await click('#up-check');
await click('#up-plugins');
now+=46000;
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
const note=$('#up-plugin-inventory-note'),warning=note.textContent;
const before=$('#up-plugin-panel').innerHTML;
failInventory=false;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {release:$('#up-msg').innerHTML,warning,before,after:$('#up-plugin-panel').innerHTML,hideWarning:note.hidden};
""", _payload(worker_reserved=False, plugin_update_pending=False,
              plugins={"Example": {"source":"fixture","commit":"a"*40}}),
        timer="let now=Date.now();Date.now=()=>now;const timers=[];const setTimeout=cb=>timers.push(cb);", plugin_update=True)
    assert 'class="update-check-status-text">Update available.</p>' in result["release"]
    assert "Plugin status is still unverified" in result["warning"]
    assert "Example" in result["before"] and "Update failed" in result["before"]
    assert result["after"] == result["before"] and result["hideWarning"]


def test_save_and_check_finishes_the_acknowledged_action_after_navigation():
    """Keep the requested check independent of subsequent DOM writes."""
    result = _update_actions("""
let activePage='update',pageVersion=1,confirmSave,commands=0;
const j=async url=>{
  if(url==='/api/v1/config')return new Promise(resolve=>{confirmSave=resolve;});
  if(url==='/api/v1/command'){commands++;return {ok:true,state:'current'};}
  return data;
};
""", """
$('#up-channel').value='beta';
const pending=click('#up-channel-save');
while(!confirmSave)await Promise.resolve();
activePage='status';
pageVersion++;
$('#up-advanced-message').innerHTML='Next page';
confirmSave({});
await pending;
return {commands,notice:$('#up-advanced-message').innerHTML};
""", _payload(worker_reserved=False))
    assert result == {"commands": 1, "notice": "Next page"}


@pytest.mark.parametrize("persisted", ["beta", "stable"])
def test_lost_channel_save_checks_once_after_status_confirms_the_channel(persisted):
    """Continue the check after a later confirming read without repeating the save."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let puts=0, commands=0, reads=0, requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config'){puts++;throw Error('Save reply lost');}
  if(url==='/api/v1/command'){
    commands++;
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:'current',message:'Update checked'};
  }
  if(++reads===1)return data;
  if(reads===2)throw Error('Status unavailable');
  const channel=data.persisted;
  return {...data,settings:{update_channel:channel,update_check:false},
    check_status:{state:'current',channel,last_success_channel:channel,
      last_success_id:requestId?'new':'old',last_success_request_id:requestId}};
};
""", """
$('#up-channel').value='beta';
await click('#up-channel-save');
const retry=!!$('#up-status-retry');
const nextPoll=timers.find(timer=>timer.delay===1000);
if(!nextPoll)throw Error('The page did not schedule recovery');
nextPoll.callback();
await new Promise(resolve=>setImmediate(resolve));
return {puts,commands,retry,channel:$('#up-channel').value,
    notice:$('#up-advanced-message').innerHTML};
""", _payload(persisted=persisted, worker_reserved=False,
              settings={"update_channel":"stable","update_check":False}),
        timer="const timers=[];const setTimeout=(callback,delay)=>timers.push({callback,delay});")
    assert result["puts"] == 1 and not result["retry"]
    assert result["commands"] == (1 if persisted == "beta" else 0)
    assert result["channel"] == persisted
    assert ("Update check complete." in result["notice"]) is (persisted == "beta")


@pytest.mark.parametrize("persisted", ["beta", "stable"])
def test_save_and_check_continues_after_a_lost_save_reply_only_if_confirmed(persisted):
    """An immediate confirming read permits checking without repeating the save."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let puts=0, commands=0, reads=0, requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config'){puts++;throw Error('Save reply lost');}
  if(url==='/api/v1/command'){
    commands++;
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:'current',message:'Beta checked'};
  }
  if(++reads===1)return data;
  const channel=data.persisted;
  return {...data,settings:{update_channel:channel},
    check_status:{state:'current',channel,last_success_channel:channel,
      last_success_id:requestId?'new':'old',last_success_request_id:requestId}};
};
""", """
$('#up-channel').value='beta';
await click('#up-channel-save');
return {puts,commands,reads,notice:$('#up-msg').innerHTML,saved:$('#up-channel-saved').innerHTML};
""", _payload(persisted=persisted, worker_reserved=False,
              settings={"update_channel": "stable", "update_check": False}))
    assert result["puts"] == 1
    assert result["commands"] == (1 if persisted == "beta" else 0)
    assert result["reads"] == (3 if persisted == "beta" else 2)
    assert ("Channel saved" in result["saved"]) is (persisted == "beta")
    if persisted != "beta":
        assert "Save reply lost" in result["notice"]


def test_legacy_recovery_unlocks_only_check_now():
    """Accepted legacy status permits a new check without enabling mutation."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0, commands=0;
const j=async url=>{
  if(url==='/api/v1/command'){commands++;throw Error('Check reply lost');}
  if(++reads===2)throw Error('Status unavailable');
  return data;
};
""", """
await click('#up-check');
const retry=!!$('#up-status-retry');
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
const markup=$('#up-update-actions').innerHTML;
return {retry,commands,checkEnabled:!$('#up-check').disabled,
  applyEnabled:markup.includes('id="up-apply">'),saveDisabled:$('#up-channel-save').disabled};
""", _payload(install={"kind":"git","can_apply":True},
              check_status={"state":"available","last_success_id":"old"}))
    assert result == {"retry": False,"commands":1,"checkEnabled":True,
                      "applyEnabled":False,"saveDisabled":True}


def test_preview_refresh_invalidates_old_inspection_actions():
    """An inspected PR must be refreshed when the active preview changes."""
    result = _update_actions("""
let restored=false;
const j=async url=>{
  if(url==='/api/v1/update/pr')return {number:22,title:'Inspected',head:'a'.repeat(40),
    base:'c'.repeat(40),checks_passed:true};
  if(url==='/api/v1/update/pr/restore'){
    restored=true;
    return {ok:true,run_id:'restore'};
  }
  return restored?{...data,preview:null}:data;
};
""", """
await inspectListedPr(22);
const unavailable=$('#up-pr-result').innerHTML.includes('Restore the active preview before applying another PR');
await click('#up-pr-restore');
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
const notice=$('#up-pr-inspection-message').innerHTML;
await inspectListedPr(22);
return {unavailable,notice,apply:!!$('#up-pr-apply')};
""", _payload(install={"kind":"git","can_apply":True},worker_reserved=False,
              preview={"number":11,"head":"b"*40,"backup_id":"backup"}))
    assert result["unavailable"] and result["apply"]
    assert "Inspect the PR again" in result["notice"]


def test_preview_changes_invalidate_an_inspection_that_has_not_returned():
    """An inspection started under a restored preview needs a new request."""
    result = _update_actions("""
let finishInspection,restored=false,inspections=0;
const j=async url=>{
  if(url==='/api/v1/update/pr'){
    const result={number:22,title:'Inspected',head:'a'.repeat(40),
      base:'c'.repeat(40),checks_passed:true};
    if(++inspections===1)return new Promise(resolve=>{finishInspection=()=>resolve(result);});
    return result;
  }
  if(url==='/api/v1/update/pr/restore'){
    restored=true;
    return {ok:true,run_id:'restore'};
  }
  return restored?{...data,preview:null}:data;
};
""", """
const pending=inspectListedPr(22);
await click('#up-pr-restore');
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
finishInspection();
await pending;
const result=$('#up-pr-result').innerHTML, notice=$('#up-pr-inspection-message').innerHTML;
await inspectListedPr(22);
return {result,notice,inspections,apply:!!$('#up-pr-apply')};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              preview={"number": 11, "head": "b"*40, "backup_id": "backup"}))
    assert result["result"] == "" and "Inspect the PR again" in result["notice"]
    assert result["inspections"] == 2 and result["apply"]


def test_selecting_another_pr_allows_inspection_before_the_old_reply():
    """The old request cannot render or release the replacement request's button."""
    result = _update_actions("""
const finish={};
const j=async(url,options)=>{
  if(url!=='/api/v1/update/pr')return data;
  const {number}=JSON.parse(options.body);
  return new Promise(resolve=>{
    finish[number]=()=>resolve({number,title:'PR '+number,head:'a'.repeat(40),base:'c'.repeat(40)});
  });
};
""", """
const details=$('#up-pr-details-23');
details.hidden=true;
const old=inspectListedPr(22);
const current=inspectListedPr(23);
const enabled=!prButton(22).disabled;
finish[22]();
await old;
const held=prButton(23).disabled, stale=$('#up-pr-result').innerHTML;
const hidden=details.hidden && prButton(23).getAttribute('aria-expanded')!=='true';
finish[23]?.();
await current;
return {enabled,held,stale,hidden,shown:!details.hidden && prButton(23).getAttribute('aria-expanded')==='true',
  current:$('#up-pr-result').innerHTML.includes('PR 23'),ready:!prButton(23).disabled};
""", _payload(worker_reserved=False))
    assert result == {"enabled": True, "held": True, "stale": "", "hidden": True,
                      "shown": True, "current": True, "ready": True}


def test_pr_inspection_failure_preserves_the_channel_result():
    """A late inspection failure belongs to the inspection status region."""
    result = _update_actions("""
let rejectInspection,requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr')return new Promise((_,reject)=>{rejectInspection=reject;});
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:'current',message:'Beta check completed'};
  }
  if(!requestId)return data;
  return {...data,settings:{update_channel:'beta'},check_status:{
    state:'current',channel:'beta',last_success_channel:'beta',last_success_id:'new',last_success_request_id:requestId}};
};
""", """
const inspecting=inspectListedPr(22);
$('#up-channel').value='beta';
await click('#up-channel-save');
rejectInspection(Error('Inspection failed'));
await inspecting;
return {channel:$('#up-channel-saved').innerHTML,
  inspection:$('#up-pr-inspection-message').innerHTML};
""", _payload(worker_reserved=False))
    assert "✓</span> Channel saved" in result["channel"]
    assert "Inspection failed" in result["inspection"]


@pytest.mark.parametrize("persisted", ["beta", "alpha"])
def test_save_and_check_waits_for_busy_status_after_navigation(persisted):
    """Retry the saved channel after navigation and stop if it changes again."""
    result = _update_actions("""
let activePage='update',pageVersion=1,resolveSave,commands=0,reads=0;
const j=async url=>{
  if(url==='/api/v1/config')return new Promise(resolve=>{resolveSave=resolve;});
  if(url==='/api/v1/command')return ++commands===1?{ok:false,busy:true}:{ok:true,state:'current'};
  if(++reads===1)return data;
  return {...data,settings:{update_channel:data.persisted},check_status:{in_progress:false}};
};
""", """
$('#up-channel').value='beta';
const pending=click('#up-channel-save');
while(!resolveSave)await Promise.resolve();
activePage='status';
pageVersion++;
$('#up-advanced-message').innerHTML='Next page';
resolveSave({});
while(!timers.length)await Promise.resolve();
timers.shift()();
await pending;
return {commands,reads,notice:$('#up-advanced-message').innerHTML};
""", _payload(persisted=persisted, worker_reserved=False,
              settings={"update_channel":"stable","update_check":False}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"commands": 2 if persisted == "beta" else 1,
                      "reads": 2, "notice": "Next page"}




def test_late_save_reply_does_not_recheck_a_newer_saved_channel():
    """A superseded Save and Check must not replace the newer check receipt."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let activePage='update',pageVersion=1,saved='stable',finishBeta,checks=[];
const j=async(url,options)=>{
  if(url==='/api/v1/config'){
    saved=JSON.parse(options.body).update_channel;
    if(saved==='beta')return new Promise(resolve=>{finishBeta=()=>resolve({});});
    return {};
  }
  if(url==='/api/v1/command'){
    checks.push(saved);
    return {ok:true,state:'current'};
  }
  return {...data,settings:{update_channel:saved,update_check:false}};
};
""", """
$('#up-channel').value='beta';
const older=click('#up-channel-save');
while(!finishBeta)await Promise.resolve();
pageVersion++;
await RENDER.update();
$('#up-channel').value='alpha';
await click('#up-channel-save');
finishBeta();
await older;
return {checks,saved};
""", _payload(worker_reserved=False))
    assert result == {"checks": ["alpha"], "saved": "alpha"}


@pytest.mark.parametrize("changed", [False, True])
def test_deferred_saved_channel_check_survives_navigation(changed):
    """Retry the saved channel after a busy check outlasts the initial wait."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let activePage='update',pageVersion=1,saved='stable',busy=true,commands=[];
const j=async(url,options)=>{
  if(url==='/api/v1/config'){
    saved=JSON.parse(options.body).update_channel;
    return {};
  }
  if(url==='/api/v1/command'){
    commands.push(saved);
    return busy?{ok:false,busy:true}:{ok:true,state:'current'};
  }
  return {...data,settings:{update_channel:saved,update_check:false},
    check_status:{...data.check_status,channel:saved,in_progress:busy&&saved==='beta'}};
};
""", """
$('#up-channel').value='beta';
const pending=click('#up-channel-save');
while(!timers.length)await new Promise(resolve=>setImmediate(resolve));
activePage='status';
pageVersion++;
$('#up-advanced-message').innerHTML='Next page';
for(let attempt=0;attempt<10;attempt++){
  timers.shift()();
  await new Promise(resolve=>setImmediate(resolve));
}
await pending;
const preserved=$('#up-advanced-message').innerHTML==='Next page';
if(data.changed)saved='alpha';
activePage='update';
pageVersion++;
await RENDER.update();
await new Promise(resolve=>setImmediate(resolve));
busy=false;
for(let attempt=0;attempt<3&&commands.length===1&&timers.length;attempt++){
  timers.shift()();
  await new Promise(resolve=>setImmediate(resolve));
}
return {commands,preserved,saved};
""", _payload(changed=changed,worker_reserved=False),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"commands": ["beta"] if changed else ["beta", "beta"],
                      "preserved": True, "saved": "alpha" if changed else "beta"}


def test_auto_recheck_keeps_deferred_save_when_the_server_is_busy():
    """Preserve Save and Check when the automatic timer runs before status poll."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let activePage='update',pageVersion=1;
let phase=0, statusReads=0, checks=0, finishStatus;
const j=async(url)=>{
  if(url==='/api/v1/command'){
    checks++;
    return {ok:false,busy:true};
  }
  if(!phase)return data;
  if(++statusReads===1)return {...data,check_status:{
    ...data.check_status,state:'unknown',reason:'build_or_channel_changed'}};
  if(statusReads===2)return new Promise(resolve=>{finishStatus=resolve;});
  return data;
};
""", """
phase=1;
pageVersion++;
const deferred={channel:'stable'};
RENDER.update.channelSave=deferred;
RENDER.update.deferredChannelCheck=deferred;
await RENDER.update();
const timer=timers.find(entry=>entry.delay===0);
timer.callback();
await new Promise(resolve=>setImmediate(resolve));
const retained=RENDER.update.deferredChannelCheck===deferred;
activePage='status';
finishStatus(data);
await new Promise(resolve=>setImmediate(resolve));
return {checks,retained};
""", _payload(worker_reserved=False),
        timer="const timers=[];const setTimeout=(callback,delay)=>timers.push({callback,delay});")
    assert result == {"checks": 1, "retained": True}


def test_unverified_worker_status_disables_plugin_writes():
    """A failed update response and status read leave plugin writes blocked."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let unavailable=false,writes=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    const command=JSON.parse(options.body).name;
    if(command==='ApplyPluginUpdates'){
      writes++;
      return {ok:true};
    }
    unavailable=true;
    throw Error('Update reply lost');
  }
  if(unavailable)throw Error('Status unavailable');
  return data;
};
""", """
await click('#up-apply');
const blocked=$('#up-plugins').disabled;
await click('#up-plugins');
const beforeRecovery=writes;
unavailable=false;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
const unlocked=!$('#up-plugins').disabled;
await click('#up-plugins');
return {blocked,beforeRecovery,unlocked,writes};
""", _payload(worker_reserved=False, plugin_update_pending=False,
              install={"kind":"git","can_apply":True}, latest_version="2.0.0",
              plugins={"Example":{"source":"fixture"}},
              check_status={"state":"available","channel":"stable",
                            "last_success_channel":"stable","last_success_id":"checked"}), plugin_update=True)
    assert result == {"blocked": True, "beforeRecovery": 0, "unlocked": True, "writes": 1}


@pytest.mark.parametrize("action", ["#up-check", "#up-channel-save"])
def test_failed_check_reply_does_not_hide_another_running_check(action):
    """Honor a confirmed active check even if the preceding command failed."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0;
const j=async url=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command')return {ok:false,message:'Earlier check failed'};
  if(++reads===1)return data;
  return {...data,check_status:{state:'unknown',channel:'stable',in_progress:true}};
};
""", """
$('#up-channel').value='stable';
await click(data.action);
return {heading:$('#up-update-heading').innerHTML,poll:timers.length>0,
  checkDisabled:$('#up-check').disabled,apply:!!$('#up-apply')};
""", _payload(action=action,worker_reserved=False,
              install={"kind":"git","can_apply":True},
              check_status={"state":"available","last_success_id":"old"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert "Checking for Updates" in result["heading"]
    assert result["poll"] and result["checkDisabled"] and not result["apply"]


@pytest.mark.parametrize("action", ["#up-check", "#up-channel-save"])
@pytest.mark.parametrize("latest_receipt", ["old", "new"])
def test_failed_check_reply_preserves_only_a_new_verified_receipt(action, latest_receipt):
    """An older command failure cannot invalidate a successful newer check."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0;
const j=async url=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command')return {ok:false,message:'Earlier check failed'};
  if(++reads===1)return data;
  return {...data,check_status:{...data.check_status,last_success_id:data.latestReceipt}};
};
""", """
$('#up-channel').value='stable';
await click(data.action);
const message='#up-msg';
return {apply:!!$('#up-apply'),message:$(message).innerHTML};
""", _payload(action=action, latestReceipt=latest_receipt, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable",
                            "last_success_channel": "stable", "last_success_id": "old"}))
    assert result["apply"] is (latest_receipt == "new")
    assert "Earlier check failed" in result["message"]


@pytest.mark.parametrize("edited", [False, True])
def test_external_saves_do_not_replace_an_unsaved_channel_choice(edited):
    """A temporary match with server state cannot erase a user's edit."""
    result = _update_actions("""
let reads=0;
const j=async()=>({...data,settings:{update_channel:['stable','alpha','beta'][Math.min(reads++,2)]}});
""", """
const channel=$('#up-channel');
channel.value='stable';
if(data.edited){channel.value='alpha';channel.onchange();}
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
const first=channel.value;
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
return {first,second:channel.value,reads};
""", _payload(edited=edited, worker_reserved=False, plugin_update_pending=True),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"first": "alpha", "second": "alpha" if edited else "beta", "reads": 3}


def test_poll_recovery_clears_warning_but_keeps_previous_command_result():
    """An idle interval read clears only the dedicated poll message."""
    result = _update_actions("""
let ready=false, tick;
const window={setInterval(callback){tick=callback;return 1;},clearInterval(){}};
const document={hidden:false};
const j=async()=>({...data,worker_reserved:ready?false:null});
""", """
$('#up-msg').innerHTML='Previous command result';
now+=46000;
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
const warning=$('#up-poll-msg').innerHTML;
ready=true;
tick();
await new Promise(resolve=>setImmediate(resolve));
return {warning,after:$('#up-poll-msg').innerHTML,command:$('#up-msg').innerHTML,
  retry:!!$('#up-status-retry')};
""", _payload(worker_reserved=None, settings={"update_check":False}),
        timer="let now=Date.now();Date.now=()=>now;const timers=[];const setTimeout=cb=>timers.push(cb);")
    assert '<h2 class="update-action-error">Update Status Unavailable</h2>' in result["warning"]
    assert result["after"] == "" and result["command"] == "Previous command result"
    assert not result["retry"]


@pytest.mark.parametrize("edited_again", [False, True])
def test_later_status_confirms_a_lost_channel_save_without_discarding_new_edits(edited_again):
    """Verify and check the saved channel while preserving any newer unsaved selection."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let read=0,commands=0,finishCheck;
const j=async url=>{
  if(url==='/api/v1/config')throw Error('Save reply lost');
  if(url==='/api/v1/command'){
    commands++;
    return new Promise(resolve=>{finishCheck=()=>resolve({ok:true,state:'current'});});
  }
  if(++read===2)throw Error('First status read unavailable');
  return {...data,settings:{update_channel:read===1?'stable':read===3?'beta':'alpha'}};
};
""", """
const channel=$('#up-channel');
channel.value='beta';
channel.onchange();
await click('#up-channel-save');
if(data.editedAgain){channel.value='rc';channel.onchange();}
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
const reconciled=channel.value;
finishCheck?.();
await new Promise(resolve=>setImmediate(resolve));
for(let i=0;i<3&&read<4;i++){
  timers.shift()?.();
  await new Promise(resolve=>setImmediate(resolve));
}
return {reconciled,final:channel.value,read,commands};
""", _payload(editedAgain=edited_again, worker_reserved=False, plugin_update_pending=True),
        timer="const timers=[];const setTimeout=cb=>timers.push(cb);")
    assert result == {"reconciled": "rc" if edited_again else "beta",
                      "final": "rc" if edited_again else "alpha", "read": 4,
                      "commands": 1}


def test_preview_retry_requires_an_idle_status_read_after_the_failed_post():
    """The pre-request idle snapshot cannot make Retry Preview Action available."""
    result = _update_actions("""
let blocked=false,checkActive=false,attempts=0;
const j=async url=>{
  if(url==='/api/v1/update/pr')return {number:22,title:'Review',head:'a'.repeat(40),
    base:'c'.repeat(40),checks_passed:true};
  if(url==='/api/v1/update/pr/apply'){
    attempts++;
    blocked=true;
    throw Error('Reply lost');
  }
  if(blocked)throw Error('Status unavailable');
  return {...data,check_status:{...data.check_status,in_progress:checkActive}};
};
""", """
await inspectListedPr(22);
$('#up-pr-ack').value='APPLY PR #22';
await click('#up-pr-apply');
const before=!!$('#up-preview-retry'),refresh=!!$('#up-status-retry');
blocked=false;
checkActive=true;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
const whileChecking=!!$('#up-preview-retry');
checkActive=false;
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {before,refresh,whileChecking,after:!!$('#up-preview-retry'),attempts};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              preview_request_pending=False),
        timer="const timers=[];const setTimeout=cb=>timers.push(cb);")
    assert result == {"before": False, "refresh": False, "whileChecking": False,
                      "after": True, "attempts": 1}


@pytest.mark.parametrize("moved_focus", [False, True])
@pytest.mark.parametrize("launched", [False, True])
def test_update_launch_preserves_keyboard_focus_on_an_available_control(moved_focus, launched):
    """Restore displaced focus after Update Now without stealing focus the user moved."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finish;
const j=async url=>url==='/api/v1/command'?new Promise(resolve=>{finish=resolve;}):data;
""", """
const other=$('#up-channel');
$('#up-apply').focus();
const pending=click('#up-apply');
if(data.movedFocus)document.activeElement=other;
finish(data.launched?{ok:true,state:'launched',run_id:'run'}:{ok:false,error:'Update was declined'});
await pending;
return {retryFocused:!!$('#up-status-retry')&&document.activeElement===$('#up-status-retry'),
  applyFocused:document.activeElement===$('#up-apply'),
  otherFocused:document.activeElement===other,applyVisible:!!$('#up-apply')};
""", _payload(movedFocus=moved_focus, launched=launched, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    assert result == {"retryFocused": False, "otherFocused": moved_focus,
                      "applyFocused": not launched and not moved_focus,
                      "applyVisible": not launched}


@pytest.mark.parametrize("enabled", [True, False])
def test_invalidated_check_waits_for_updater_reservation_to_clear(enabled):
    """Schedule at most one opted-in check when a worker stops blocking it."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reserved=true, commands=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){commands++;return {ok:true,state:'unknown'};}
  return {...data,worker_reserved:reserved,
    check_status:{state:'unknown',channel:'stable',reason:'build_or_channel_changed'}};
};
""", """
const before=timers.filter(x=>x.delay===0).length;
reserved=false;
timers.shift().callback();
await new Promise(resolve=>setImmediate(resolve));
const scheduled=timers.filter(x=>x.delay===0);
for(const timer of scheduled)timer.callback();
await new Promise(resolve=>setImmediate(resolve));
return {before,scheduled:scheduled.length,commands};
""", _payload(settings={"update_channel": "stable", "update_check": enabled}),
        timer="const timers=[];const setTimeout=(callback,delay)=>timers.push({callback,delay});")
    assert result == {"before": 0, "scheduled": int(enabled), "commands": int(enabled)}


def test_check_now_stays_available_when_installation_tools_are_missing():
    """A status without an installation method still permits a read-only check."""
    html = _update(_payload(worker_reserved=False,
                            install={"kind": "none", "worker_tools_available": False},
                            check_status={"state": "available", "last_success_id": "checked"}))["html"]
    assert 'id="up-check">Check Now' in html
    assert 'id="up-apply"' not in html


def test_preview_ack_field_exists_only_while_an_eligible_result_is_rendered():
    """An absent acknowledgment field must never be synthesized by the fixture."""
    result = _update_actions("""
const j=async url=>url==='/api/v1/update/pr'
  ?{number:22,title:'Preview',head:'a'.repeat(40),base:'b'.repeat(40),checks_passed:true}:data;
""", """
const before=!!$('#up-pr-ack');
await inspectListedPr(22);
const inspected=!!$('#up-pr-ack');
await inspectListedPr(22);
return {before,inspected,after:!!$('#up-pr-ack')};
""", _payload(install={"kind": "git", "can_apply": True}))
    assert result == {"before": False, "inspected": True, "after": False}


@pytest.mark.parametrize("moved_focus", [False, True])
def test_preview_retry_preserves_keyboard_focus(moved_focus):
    """Keep focus on an available control when preview retry blurs its button."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let attempts=0, finish;
const j=async url=>{
  if(url==='/api/v1/update/pr/restore'){
    if(++attempts===1)throw Error('Preview response lost');
    return new Promise(resolve=>{finish=resolve;});
  }
  return data;
};
""", """
await click('#up-pr-restore');
const panel=$('#up-update-actions'), other=$('#up-channel'), retry=$('#up-preview-retry');
let disabled=retry.disabled, markup=panel.innerHTML;
Object.defineProperty(retry,'disabled',{get:()=>disabled,set:value=>{
  disabled=value;
  if(value&&document.activeElement===retry)document.activeElement=document.body;
}});
Object.defineProperty(panel,'innerHTML',{get:()=>markup,set:value=>{
  markup=value;
  delete controls['#up-status-retry'];
  const replacement=$('#up-status-retry');
  if(replacement)replacement.focus=()=>{document.activeElement=replacement;};
}});
document.activeElement=retry;
const resumed=click('#up-preview-retry');
if(data.movedFocus)document.activeElement=other;
finish({ok:true,run_id:'preview'});
await resumed;
return {attempts,refresh:!!$('#up-status-retry')&&document.activeElement===$('#up-status-retry'),
  other:document.activeElement===other,
  advanced:document.activeElement===$('#up-advanced-toggle')&&!$('#up-advanced-toggle').disabled};
""", _payload(install={"kind": "git", "can_apply": True},
              movedFocus=moved_focus, worker_reserved=False, preview_request_pending=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}))
    assert result == {"attempts": 2, "refresh": False, "other": moved_focus, "advanced": not moved_focus}


@pytest.mark.parametrize("restore", [False, True])
def test_plugin_batch_disables_preview_worker_controls(restore):
    """Block preview writes while the current page is updating plugins."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finish, writes=0;
const j=async url=>{
  if(url==='/api/v1/update/pr')return {number:22,title:'Preview',head:'a'.repeat(40),
    base:'b'.repeat(40),checks_passed:true};
  if(url==='/api/v1/command')return new Promise(resolve=>{finish=resolve;});
  if(url==='/api/v1/update')return data;
  writes++;
  return {ok:false};
};
""", """
if(!data.preview){
  await inspectListedPr(22);
  $('#up-pr-ack').value='APPLY PR #22';
}
const action=data.preview?'#up-pr-restore':'#up-pr-apply';
const batch=click('#up-plugins');
const blocked=$(action).disabled;
await click(action);
finish({ok:true,updated:[]});
await batch;
return {blocked,writes,enabled:!$(action).disabled};
""", _payload(plugins={"Example": {"source": "test"}},
              install={"kind": "git", "can_apply": True}, worker_reserved=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}
              if restore else None), plugin_update=True)
    assert result == {"blocked": True, "writes": 0, "enabled": True}


@pytest.mark.parametrize("replacement", ["plugin", "check", "moved"])
def test_plugin_update_restores_displaced_keyboard_focus(replacement):
    """Restore focus after blur and preserve deliberate keyboard navigation."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finish, completed=false;
const j=async url=>{
  if(url==='/api/v1/command')return new Promise(resolve=>{finish=resolve;});
  return completed&&data.replacement==='check'?{...data,plugins:{}}:data;
};
""", """
const button=$('#up-plugins'), other=$('#up-channel'), check=$('#up-check');
button.focus=()=>{document.activeElement=button;};
check.focus=()=>{document.activeElement=check;};
let disabled=button.disabled;
Object.defineProperty(button,'disabled',{get:()=>disabled,set:value=>{
  disabled=value;
  if(value&&document.activeElement===button)document.activeElement=document.body;
}});
document.activeElement=button;
const batch=click('#up-plugins');
if(data.replacement==='moved')document.activeElement=other;
completed=true;
finish({ok:true,updated:[]});
await batch;
return {target:document.activeElement===$('#up-plugins')?'plugin':
  document.activeElement===$('#up-check')?'check':document.activeElement===other?'moved':'missing'};
""", _payload(replacement=replacement, plugins={"Example": {"source": "test"}},
              worker_reserved=False, check_status={"state": "current"}), plugin_update=True)
    assert result == {"target": replacement}


@pytest.mark.parametrize("worker_reserved", [False, True, None])
def test_server_operation_status_disables_conflicting_worker_buttons(worker_reserved):
    """Use server activity to guard install actions without disabling checks during plugin work."""
    plugin_pending = worker_reserved is False
    result = _update_actions("""
const j=async()=>data;
""", """
const markup=$('#up-update-actions').innerHTML;
return {apply:markup.includes('id="up-apply" disabled'),
  check:!$('#up-check').disabled,plugin:$('#up-plugins').disabled};
""", _payload(plugins={"Example": {"source": "test"}}, worker_reserved=worker_reserved,
              plugin_update_pending=plugin_pending, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    assert result == {"apply": True, "check": plugin_pending, "plugin": True}


def test_update_fixture_replaces_controls_with_their_rendered_state():
    """A replacement Restore button must not inherit the old button's state."""
    result = _update_actions("""
const j=async()=>data;
""", """
const panel=$('#up-active-preview');
panel.innerHTML='<button id="up-pr-restore">Restore</button>';
const old=$('#up-pr-restore');
panel.innerHTML='<button id="up-pr-restore" disabled>Restore</button>';
const replacement=$('#up-pr-restore');
return {replaced:old!==replacement,disabled:replacement.disabled};
""", _payload())
    assert result == {"replaced": True, "disabled": True}


@pytest.mark.parametrize("matches", [False, True])
def test_idle_lost_check_reply_polls_for_same_request(matches):
    """An idle recovery snapshot cannot verify a delayed check or another receipt."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let requestId, reads=0;
const j=async(url, options)=>{
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    throw Error('Check reply lost');
  }
  if(++reads===1)return data;
  return {...data,check_status:{...data.check_status,last_success_channel:'stable',
    last_success_id:reads===2?'old':'new',in_progress:false,
    last_success_request_id:reads===2?'':data.matches?requestId:'another'}};
};
""", """
await click('#up-check');
const scheduled=timers.length>0;
timers.shift()?.();
await new Promise(resolve=>setImmediate(resolve));
return {scheduled,reads,apply:!!$('#up-apply')};
""", _payload(matches=matches, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable", "last_success_id": "old"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"scheduled": True, "reads": 3, "apply": matches}


@pytest.mark.parametrize("action,reply_lost", [
    ("#up-check", False), ("#up-channel-save", False), ("#up-channel-save", True),
])
def test_check_recovery_waits_for_its_receipt_after_status_cannot_verify(action, reply_lost):
    """Recover the same request after a failed status read or an initially idle read."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let requestId, reads=0, checks=0;
const j=async(url, options)=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    checks++;
    if(data.reply_lost)throw Error('Check reply lost');
    return {ok:true,state:'available'};
  }
  if(++reads===1)return data;
  if(reads===2){
    if(!data.reply_lost)throw Error('Status unavailable');
    return data;
  }
  return {...data,check_status:{...data.check_status,last_success_channel:'stable',
    last_success_id:'new',last_success_request_id:reads===3?'other-request':requestId}};
};
""", """
$('#up-channel').value='stable';
await click(data.action);
const region='#up-msg';
const offered=!!$('#up-status-retry'), startApply=!!$('#up-apply');
timers.shift()?.();
await new Promise(resolve=>setImmediate(resolve));
const unrelatedApply=!!$('#up-apply');
timers.shift()?.();
await new Promise(resolve=>setImmediate(resolve));
return {offered,startApply,unrelatedApply,checks,endApply:!!$('#up-apply'),
  recovered:$(region).innerHTML.includes('Update check complete.')};
""", _payload(action=action, reply_lost=reply_lost, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "channel": "stable", "last_success_id": "old"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"offered": False, "startApply": False, "unrelatedApply": False,
                      "checks": 1, "endApply": True, "recovered": True}


def test_unverified_plugin_reply_keeps_worker_actions_blocked_until_explicit_idle():
    """Keep Apply gated across a status without plugin activity information."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0, applies=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='ApplyPluginUpdates')throw Error('Reply lost');
    applies++;
    return {ok:false};
  }
  return {...data,plugin_update_pending:++reads===2?undefined:false};
};
""", """
await click('#up-plugins');
const disabled=$('#up-apply').disabled, checkEnabled=!$('#up-check').disabled;
await click('#up-apply');
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {disabled,checkEnabled,applies,enabled:!$('#up-apply').disabled};
""", _payload(plugins={"Example": {"source": "test"}}, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}), plugin_update=True)
    assert result == {"disabled": True, "checkEnabled": True, "applies": 0, "enabled": True}


def test_preview_restore_checks_worker_capability_again_after_status_refresh():
    """Restore follows changing worker capability without replacing the preview."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0,writes=0;
const j=async(url)=>{
  if(url==='/api/v1/update/pr/restore'){writes++;return {ok:true,run_id:'restore'};}
  return {...data,worker_reserved:false,
    install:{kind:'git',can_apply:true,worker_tools_available:++reads>1}};
};
""", """
const restore=$('#up-pr-restore');
const initial=restore.disabled;
const guidance=$('#up-active-preview').innerHTML.includes('Restore the updater tools');
await click('#up-pr-restore');
await pollUpdateStatus(true);
const enabled=!restore.disabled;
await click('#up-pr-restore');
return {initial,guidance,enabled,writes};
""", _payload(preview={"number":11,"head":"a"*40,"backup_id":"backup"},
              settings={"update_channel":"stable","update_check":False}),
        expose_poll=True, timer="const timers=[];const setTimeout=cb=>timers.push(cb);")
    assert result == {"initial": True, "guidance": True, "enabled": True, "writes": 1}


def test_dismiss_preview_retry_releases_controls_without_reposting():
    """Dismiss only after idle verification, and restore focus without submitting."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0, writes=0;
const j=async url=>{
  if(url==='/api/v1/update/pr/restore'){
    writes++;
    throw Error('Preview reply lost');
  }
  return {...data,worker_reserved:++reads===2};
};
""", """
await click('#up-pr-restore');
const initiallyHidden=!$('#up-preview-dismiss');
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
const dismiss=$('#up-preview-dismiss');
document.activeElement=dismiss;
await click('#up-preview-dismiss');
return {initiallyHidden,writes,hidden:!$('#up-preview-dismiss'),
  checkEnabled:!$('#up-check').disabled,saveEnabled:!$('#up-channel-save').disabled,
  checkFocused:document.activeElement===$('#up-check')};
""", _payload(install={"kind": "git", "can_apply": True},
              preview_request_pending=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}))
    assert result == {"initiallyHidden": True, "writes": 1, "hidden": True,
                      "checkEnabled": True, "saveEnabled": True, "checkFocused": True}

def test_github_error_moves_to_the_most_recent_update_action():
    """Show the failed lookup once and keep its status with the clicked control."""
    result = _update_actions("""
const failure='Update check failed';
const j=async url=>url==='/api/v1/update'?data:{error:failure};
""", """
$('#up-lxc-channel').value='stable';
await click('#up-lxc-check');
const lxcOnly=$('#up-lxc-retry-detail').textContent.includes('Click Switch Now to try again.')
  &&!$('#up-lxc-status').innerHTML;
$('#up-channel').value='stable';
$('#up-channel').onchange();
await click('#up-releases');
const releaseOnly=$('#up-release-message').innerHTML.includes(failure)&&!$('#up-lxc-status').innerHTML;
await click('#up-pr-list');
const prOnly=$('#up-pr-catalogue-message').innerHTML.includes(failure)&&!$('#up-release-message').innerHTML;
await inspectListedPr(77);
return {lxcOnly,releaseOnly,prOnly,inspectOnly:$('#up-pr-inspection-message').innerHTML.includes(failure)
  &&!$('#up-pr-catalogue-message').innerHTML};
""", _payload(lxc_channel_switch=True))
    assert result == {"lxcOnly": True, "releaseOnly": True, "prOnly": True, "inspectOnly": True}


def test_initial_catalogue_failure_stays_quiet_until_an_explicit_action():
    """A failed picker lookup stays quiet until the user clicks Browse Releases."""
    observed = _update_actions("""
const failure='Update check failed';
let reads=0;
const j=async url=>{
  if(url==='/api/v1/update'){
    $('#up-lxc-channel').options=[{value:'stable'}];
    return data;
  }
  if(url.startsWith('/api/v1/update/releases'))reads++;
  return {error:failure};
};
""", """
await new Promise(resolve=>setImmediate(resolve));
const before=reads;
await $('#up-lxc-channel').events.pointerdown();
const quiet=!$('#up-lxc-status').innerHTML&&!$('#up-msg').innerHTML;
$('#up-channel').value='stable';
$('#up-channel').onchange();
await click('#up-releases');
return {before,quiet,reads,manual:$('#up-release-message').innerHTML.includes(failure)};
""", _payload(lxc_channel_switch=True))
    assert observed == {"before": 0, "quiet": True, "reads": 2, "manual": True}


def test_lxc_install_channels_require_exact_stage():
    """Both browse-only pickers offer only release stages with published builds."""
    result = _update_actions("""
const channels=['stable','rc','beta','alpha','nightly'];
let select, releaseReads=0;
const j=async url=>{
  if(url==='/api/v1/update'){
    select=$('#up-lxc-channel');
    select.value='beta';
    select.options=channels.map(value=>({value,hidden:false,disabled:false}));
    Object.defineProperty(select,'selectedOptions',{get(){
      return select.options.filter(option=>option.value===select.value);
    }});
  }
  if(url==='/api/v1/update/releases?channel=alpha'){
    releaseReads++;
    return {items:[{stage:'stable'},{stage:'rc'}]};
  }
  return data;
};
""", """
const browse=$('#up-channel');
browse.options=channels.filter(value=>value!=='nightly').map(value=>({value,hidden:false,disabled:false}));
const before=releaseReads;
await select.events.pointerdown();
await browse.events.pointerdown();
return {before,releaseReads,browse:browse.options.filter(option=>!option.hidden).map(option=>option.value),
  selected:select.value, switchDisabled:$('#up-lxc-check').disabled,
  placeholder:$('#page').innerHTML.includes('id="up-lxc-channel" aria-label="LXC channel"><option value="" selected hidden>Choose a channel</option>'),
  visible:select.options.filter(option=>!option.hidden).map(option=>option.value),
  disabled:select.options.filter(option=>option.disabled).map(option=>option.value)};
""", _payload(lxc_channel_switch=True))
    assert result == {"before": 0, "releaseReads": 1, "browse": ["stable", "rc"],
                      "selected": "", "switchDisabled": True, "placeholder": True,
                      "visible": ["stable", "rc", "nightly"], "disabled": ["beta", "alpha"]}



@pytest.mark.parametrize("beta_available", [False, True])
def test_lxc_catalogue_only_keeps_an_offer_for_the_selected_channel(beta_available):
    """A late catalogue must invalidate an offer when it clears the selection."""
    result = _update_actions("""
let finishCatalogue, finishCheck, applyCalls=0;
const checked=new Promise(resolve=>{finishCheck=resolve;});
const catalogue=new Promise(resolve=>{finishCatalogue=resolve;});
const j=async url=>{
  if(url==='/api/v1/update'){
    const channel=$('#up-lxc-channel');
    channel.value='beta';
    channel.options=['stable','beta','nightly'].map(value=>({value,hidden:false,disabled:false}));
    Object.defineProperty(channel,'selectedOptions',{get(){
      return channel.options.filter(option=>option.value===channel.value);
    }});
  }
  if(url==='/api/v1/update/releases?channel=alpha')return catalogue;
  if(url.endsWith('/lxc/check'))return checked;
  if(url.endsWith('/lxc/apply')){applyCalls++;return {ok:true};}
  return data;
};
globalThis.confirm=()=>true;
""", """
const loading=$('#up-lxc-channel').events.pointerdown();
const switching=click('#up-lxc-check');
await new Promise(resolve=>setImmediate(resolve));
finishCatalogue({items:data.beta_available?[{stage:'stable'},{stage:'beta'}]:[{stage:'stable'}]});
await loading;
finishCheck({ok:true,channel:'beta',tag:'v1.9.0-beta.1',label:'v1.9.0-beta.1',
  revision:'a'.repeat(40),receipt:'b'.repeat(32)});
await switching;
return {selected:$('#up-lxc-channel').value,applyCalls};
""", _payload(lxc_channel_switch=True, beta_available=beta_available))
    assert result == {"selected": "beta" if beta_available else "",
                      "applyCalls": int(beta_available)}


@pytest.mark.parametrize("message,expected", [
    ("The checked LXC build started successfully.", ""),
    ("The LXC update stopped. Inspect the worker journal.",
     "<h2>The LXC update stopped. Inspect the worker journal.</h2>"),
])
def test_lxc_worker_does_not_display_successful_startup_notice(message, expected):
    rendered = _update_actions("const j=async()=>data;", """
return $('#up-lxc-result').innerHTML;
""", _payload(lxc_channel_switch=True, worker_reserved=False, lxc_update_result=message))
    assert rendered == expected

def test_lxc_details_report_in_app_updates_without_git_tools():
    result = _update_actions("""
root.dataset={romarrUpdateMethod:'lxc'};
const j=async()=>data;
""", """
return {html:$('#up-settings-card').innerHTML};
""", _payload(lxc_channel_switch=True, install={"kind": "git", "can_apply": False}))
    assert '<th scope="row">Update method</th><td>In-app</td>' in result["html"]
    assert 'update-package-mobile' not in result["html"]
    assert result["html"].count('Use Check Now for updates or Switch LXC Channel to change channels.') == 1
    assert 'Official upgrade guide' not in result["html"]


@pytest.mark.parametrize("channel,tag,date,build_at,detail", [
    ("stable", "v1.21.3", "2026-12-03", "2026-12-03T01:00:00+00:00", "Version 1.21.3 · 12-2-2026"),
    ("beta", "v1.9.0-beta.1", "", "", "Version 1.9.0-beta.1"),
    ("nightly", "", "2026-12-04", "", "Build aaaaaaaa · 12-4-2026"),
])
def test_lxc_check_shows_channel_specific_copy_and_confirms_the_exact_build(
    channel, tag, date, build_at, detail, english_update_dates, monkeypatch,
):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    result = _update_actions("""
const label=data.tag||'Nightly '+'a'.repeat(40);
let prompt;
globalThis.confirm=text=>{prompt=text;return false;};
const j=async url=>url.endsWith('/lxc/check')?{
  ok:true,receipt:'b'.repeat(32),channel:data.selected,tag:data.tag,revision:'a'.repeat(40),label,date:data.date,
  build_at:data.build_at,
}:data;
""", """
const channel=$('#up-lxc-channel'),check=$('#up-lxc-check');
channel.value=data.selected;
await click('#up-lxc-check');
const status=$('#up-lxc-status').innerHTML;
channel.value=data.selected==='stable'?'beta':'stable';
channel.onchange();
return {status,extra:$('#page').innerHTML.includes('id="up-lxc-message"'),prompt,
  reset:!check.disabled&&!$('#up-lxc-status').innerHTML};
""", _payload(lxc_channel_switch=True, selected=channel, tag=tag, date=date,
              build_at=build_at, worker_reserved=False))
    assert result["status"] == "" and not result["extra"]
    assert result["reset"]
    revision = " · aaaaaaaa" if tag else ""
    assert result["prompt"] == f"Switch to {channel.title()}?\n\n{detail}{revision}\nROMarr will restart briefly."


def test_preview_browses_releases_without_changing_the_update_channel():
    result = _update_actions("""
const requests=[];
const j=async (url,options)=>{
  if(url==='/api/v1/update')return data;
  requests.push([url,options?.method||'GET']);
  return {items:[{tag:'v1.21.6',stage:'stable',published:'2026-12-06',
    url:'https://github.com/BlizzHacker/romarr/releases/tag/v1.21.6'}]};
};
""", """
$('#up-channel').value='stable';
await click('#up-channel-save');
await click('#up-releases');
return {requests, saveHidden:root.innerHTML.includes('id="up-channel-save" hidden disabled'),
  previewPresent:root.innerHTML.includes('id="up-pr-list"'),
  pluginsPresent:root.innerHTML.includes('id="up-plugin-panel"'),
  version:$('#up-release-list').innerHTML, message:$('#up-advanced-message').innerHTML};
""", _payload(
        worker_reserved=False,
        install={"kind": "git", "can_apply": False},
        settings={"update_channel": "beta"},
        build={"type": "development", "source_ref": "refs/pull/77/head",
               "source_repository": "TenchiMisaki/romarr", "source_revision": "a"*40},
        plugins={"preview-demo-plugin": {"source": ""}},
    ))
    assert result["requests"] == [["/api/v1/update/releases?channel=stable", "GET"]]
    assert result["saveHidden"] and result["previewPresent"] and result["pluginsPresent"]
    assert "1.21.6" in result["version"]
    assert "is available" not in result["message"]


def test_lxc_advanced_channel_browses_releases_without_saving_settings():
    result = _update_actions("""
const requests=[];
const j=async(url,options)=>{
  if(url==='/api/v1/update')return data;
  requests.push([url,options?.method||'GET']);
  return {items:[]};
};
""", """
const channel=$('#up-channel');
const browse=$('#up-releases');
const visibleBeforeChoice=!browse.hidden,disabledBeforeChoice=browse.disabled;
channel.value='';
await click('#up-releases');
channel.value='beta';
channel.onchange();
const enabledAfterChoice=!browse.disabled;
await click('#up-channel-save');
await click('#up-releases');
const markup=$('#page').innerHTML;
const picker=id=>markup.split('id="'+id+'"')[1].split('</select>')[0];
return {requests,heading:markup.includes('Browse Releases by Channel'),
  label:markup.includes('<label for="up-channel" id="up-release-mode-label">Release Channel</label>'),
  saveHidden:markup.includes('id="up-channel-save" hidden disabled'),
  visibleBeforeChoice,disabledBeforeChoice,enabledAfterChoice,placeholder:picker('up-channel').includes('<option value="" selected hidden>Choose a channel</option>'),
  advancedNightly:picker('up-channel').includes('value="nightly"'),
  switchNightly:picker('up-lxc-channel').includes('value="nightly"')};
""", _payload(lxc_channel_switch=True, worker_reserved=False))
    assert result == {
        "requests": [["/api/v1/update/releases?channel=beta", "GET"]],
        "heading": True, "label": True, "saveHidden": True,
        "visibleBeforeChoice": True, "disabledBeforeChoice": True,
        "enabledAfterChoice": True, "placeholder": True,
        "advancedNightly": False, "switchNightly": True,
    }


@pytest.mark.parametrize("ref,expected", [
    ("refs/tags/v1.9.0", "Stable"),
    ("refs/tags/v1.9.0-rc.1", "Release candidate"),
    ("refs/tags/v1.9.0-alpha.1", "Alpha"),
    ("refs/tags/v1.9.0-beta.1", "Beta"),
    ("refs/heads/main", "Nightly"),
    ("refs/pull/77/head", "Development"),
])
def test_installed_channel_uses_the_build_instead_of_a_saved_choice(ref, expected):
    result = _update(_payload(
        settings={"update_channel": "beta"},
        build={"type":"release" if ref.startswith("refs/tags/") else "development",
               "source_ref":ref,"source_repository":"BlizzHacker/romarr","source_revision":"a"*40},
    ))
    assert f"Installed channel</th><td>{expected}</td>" in result["html"]


def test_plugin_inventory_shows_distinct_outcomes_without_a_summary():
    result = _update_actions("""
let updated=false;
const j=async url=>{
  if(url==='/api/v1/command'){
    updated=true;
    return {ok:false,updated:['fresh'],unchanged:['same'],
      failed:{demo:'no recorded source',broken:'service failure'},unverified:['uncertain']};
  }
  return updated?{...data,plugins:{...data.plugins,
    fresh:{...data.plugins.fresh,commit:'a'.repeat(40),update_check:undefined},
    same:{...data.plugins.same,update_check:{status:'current'}}}}:data;
};
""", """
await click('#up-plugins');
return {rows:$('#up-plugin-panel').innerHTML,summary:$('#up-plugin-msg').innerHTML};
""", _payload(plugins={"fresh":{"source":"fixture"},"same":{"source":"fixture"},
    "demo":{},"broken":{"source":"fixture"},"uncertain":{"source":"fixture"}}), plugin_update=True)
    outcomes = {"fresh": "Updated", "same": "Up to Date", "demo": "No update source",
                "broken": "Update failed", "uncertain": "Result unconfirmed"}
    for plugin, status in outcomes.items():
        row = next(row for row in result["rows"].split("</tr>") if f"<td>{plugin}</td>" in row)
        assert f"{status}</span></td>" in row
    assert not result["summary"]


@pytest.mark.parametrize("reply", ["acknowledged", "lost"])
@pytest.mark.parametrize("returned_tag", ["v1.8.2", "v1.8.3"])
def test_lxc_check_now_offers_the_exact_release_selected_by_the_update_check(returned_tag, reply):
    """A managed Beta install can accept the Stable build that its update check selected."""
    result = _update_actions("""
const heading={}, close={}, note={}, cancel={focus(){}}, confirmButton={};
const actions={querySelectorAll:()=>[cancel,confirmButton]};
const events=new EventTarget();
const dialog={isConnected:false,open:false,setAttribute(){},
  addEventListener:(...args)=>events.addEventListener(...args),
  removeEventListener:(...args)=>events.removeEventListener(...args),
  querySelector(selector){return {'h2':heading,'[data-install-close]':close,
    '[data-switch-note]':note,'.update-install-actions':actions}[selector];},
  showModal(){this.open=true;},
  close(){this.open=false;events.dispatchEvent(new Event('close'));},
  remove(){this.isConnected=false;}};
const document={activeElement:null,body:{append(node){node.isConnected=true;}},createElement:()=>dialog};
const window={addEventListener(){},removeEventListener(){}};
const checks=[], applies=[];
let requestId;
globalThis.confirm=()=>{throw Error('Unexpected browser confirmation');};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    if(data.reply==='lost')throw Error('Check reply lost');
    return {ok:true,state:'available'};
  }
  if(url.endsWith('/lxc/check')){
    const {channel}=JSON.parse(options.body);
    checks.push(channel);
    const tag=channel==='stable'?data.returned_tag:'v1.8.2-beta.1';
    return {ok:true,channel,tag,label:tag,revision:'a'.repeat(40),receipt:'b'.repeat(32)};
  }
  if(url.endsWith('/lxc/apply')){
    applies.push(JSON.parse(options.body));
    return {ok:false,error:'Stopped after checking the apply request'};
  }
  if(url.includes('/update/releases'))return {items:[]};
  if(!requestId)return data;
  return {...data,check_status:{state:'available',channel:'beta',last_success_channel:'beta',
    last_success_id:'new-check',last_success_request_id:requestId}};
};
""", """
await click('#up-check');
const offered=!$('#up-lxc-update').hidden;
let prompt=null, cancelled=null;
if(offered){
  const first=click('#up-lxc-update');
  prompt={title:heading.textContent,note:note.innerHTML,action:confirmButton.textContent};
  cancel.onclick();
  await first;
  cancelled=applies.length===0&&!dialog.open;
  const second=click('#up-lxc-update');
  confirmButton.onclick();
  await second;
}
return {checks, applies, offered, prompt, cancelled};
""", _payload(
        returned_tag=returned_tag, reply=reply, lxc_channel_switch=True, worker_reserved=False,
        running_version="1.8.1b1", latest_version="1.8.2",
        install={"kind": "none", "method": "lxc", "can_apply": False},
        settings={"update_channel": "beta", "update_channel_managed": True},
    ))
    assert result["checks"] == ["stable"]
    assert result["offered"] is (returned_tag == "v1.8.2")
    assert result["prompt"] == ({
        "title": "Update ROMarr?",
        "note": f'Version 1.8.2 · <code title="{"a" * 40}">aaaaaaaa</code><br>ROMarr will restart briefly.',
        "action": "Update Now",
    } if returned_tag == "v1.8.2" else None)
    assert result["cancelled"] is (True if returned_tag == "v1.8.2" else None)
    assert result["applies"] == ([{
        "channel": "stable", "tag": returned_tag, "revision": "a" * 40,
        "receipt": "b" * 32, "confirm": True,
    }] if returned_tag == "v1.8.2" else [])



def test_new_check_invalidates_pending_recovered_lxc_offer():
    """A late offer for an older recovered receipt cannot replace a newer failure."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let commands=0, reads=0, requestId, finishOffer;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(++commands===1)requestId=JSON.parse(options.body).request_id;
    throw Error(commands===1?'First check reply lost':'New check failed');
  }
  if(url.endsWith('/lxc/check')){
    return new Promise(resolve=>{finishOffer=resolve;});
  }
  if(url.includes('/update/releases'))return {items:[]};
  if(++reads===1)return data;
  if(reads===2)throw Error('Status unavailable');
  return {...data, check_status:{state:'available',channel:'beta',last_success_channel:'beta',
    last_success_id:'checked',last_success_request_id:requestId}};
};
""", """
await click('#up-check');
void globalThis.pollUpdateStatus(true);
for(let attempt=0;attempt<5&&!finishOffer;attempt++)await new Promise(resolve=>setImmediate(resolve));
if(!finishOffer)throw Error('The recovered check did not request an offer');
await click('#up-check');
finishOffer({ok:true,channel:'stable',tag:'v1.8.2',revision:'a'.repeat(40),receipt:'b'.repeat(32)});
await new Promise(resolve=>setImmediate(resolve));
return {commands,hidden:$('#up-lxc-update').hidden,message:$('#up-msg').innerHTML};
""", _payload(lxc_channel_switch=True, worker_reserved=False,
              running_version="1.8.1b1", latest_version="1.8.2",
              install={"kind":"none","method":"lxc","can_apply":False},
              settings={"update_channel":"beta","update_channel_managed":True}),
        expose_poll=True)
    assert result["commands"] == 2
    assert result["hidden"]
    assert "New check failed" in result["message"]


def test_lxc_channel_switch_checks_separately_and_sends_exact_confirmed_target():
    """The shipped controls send an install only after confirming the checked build."""
    result = _update_actions("""
const calls=[];
const revision='a'.repeat(40);
let allowLxcInstall=false;
globalThis.confirm=()=>Boolean(allowLxcInstall);
const j=async(url,options)=>{
  if(url.endsWith('/lxc/check')){
    calls.push(JSON.parse(options.body));
    return {ok:true,receipt:'b'.repeat(32),channel:'beta',tag:'v1.9.0-beta.1',
      label:'v1.9.0-beta.1',revision};
  }
  if(url.endsWith('/lxc/apply')){
    calls.push(JSON.parse(options.body));
    return {ok:true,message:'Installing'};
  }
  return data;
};
""", """
$('#up-lxc-channel').value='beta';
await click('#up-lxc-check');
const cancelled=calls.length===1;
allowLxcInstall=true;
await click('#up-lxc-check');
return {cancelled,calls,running:$('#up-version-comparison').innerHTML};
""", _payload(
        lxc_channel_switch=True, worker_reserved=False,
        install={"kind": "none", "method": "lxc", "can_apply": False},
        settings={"update_channel": "stable", "update_channel_managed": True},
    ))
    assert result["cancelled"]
    assert result["calls"] == [{"channel": "beta"}, {"channel": "beta"}, {
        "receipt": "b" * 32, "channel": "beta", "tag": "v1.9.0-beta.1",
        "revision": "a" * 40, "confirm": True,
    }]
    assert "1.8.1" in result["running"]


@pytest.mark.parametrize("channel,label", [("rc", "Release candidate"), ("beta", "Beta"), ("alpha", "Alpha")])
def test_lxc_missing_build_keeps_installed_identity_and_shows_neutral_status(channel, label):
    """Unavailable prereleases leave the installed build and selected channel distinct."""
    result = _update_actions("""
const j=async url=>{
  if(url.endsWith('/lxc/check')){
    commandResponseStatus=409;
    return {ok:false,code:'no_channel_build',error:'No official release was found for that channel.'};
  }
  return data;
};
""", """
const channel=$('#up-lxc-channel');
const unavailable={value:data.selected_channel,disabled:false};
channel.options=[{value:'stable',disabled:true},unavailable,{value:'nightly',disabled:false}];
Object.defineProperty(channel,'selectedOptions',{get:()=>channel.options.filter(option=>option.value===channel.value)});
channel.value=data.selected_channel;
await click('#up-lxc-check');
const lxcCard=$('#page').innerHTML.split('id="up-lxc-section"')[1].split('</section>')[0];
return {channel:channel.value,unavailable:unavailable.disabled&&unavailable.hidden,
  showsInstalledBuild:$('#up-version-comparison').innerHTML.includes('<span>Installed build</span><strong>1.8.1</strong>'),
  showsChannelCopy:lxcCard.includes('aria-label="LXC channel"')&&lxcCard.includes('Switch LXC Channel')
    &&lxcCard.includes('Choose a different channel and click Switch Now.')
    &&!lxcCard.includes('>Confirm switch</button>'),
  cleanCopy:!lxcCard.includes('<strong>')&&!lxcCard.includes('Installed build'),
  message:$('#up-lxc-status').innerHTML,extra:$('#page').innerHTML.includes('id="up-lxc-message"')};
""", _payload(
        lxc_channel_switch=True, worker_reserved=False, selected_channel=channel,
        install={"kind": "none", "method": "lxc", "can_apply": False},
        settings={"update_channel": "stable", "update_channel_managed": True},
        build={"type": "release", "source_ref": "refs/tags/v1.8.1", "source_revision": "a" * 40,
               "source_repository": "BlizzHacker/romarr", "version_known": True},
    ))
    assert not result.pop("message")
    assert result == {
        "channel": "", "unavailable": True, "showsInstalledBuild": True, "showsChannelCopy": True,
        "cleanCopy": True, "extra": False,
    }


def test_lxc_apply_recovers_status_after_a_lost_reply():
    """A background status read unlocks the channel without retrying the apply."""
    result = _update_actions("""
const revision='a'.repeat(40);
globalThis.confirm=()=>Boolean(revision);
let unreachable=false,lxcChecks=0,applies=0,reads=0;
const j=async(url,options)=>{
  if(url.endsWith('/lxc/check')){
    lxcChecks++;
    return {ok:true,receipt:'b'.repeat(32),channel:'beta',tag:'v1.9.0-beta.1',
      label:'v1.9.0-beta.1',revision};
  }
  if(url.endsWith('/lxc/apply')){unreachable=true;applies++;}
  if(url==='/api/v1/update')reads++;
  if(unreachable)throw Error('Could not reach ROMarr.');
  return data;
};
""", """
const switchButton=$('#up-lxc-check');
$('#up-lxc-channel').value='beta';
await click('#up-lxc-check');
await click('#up-lxc-check');
const first=timers.shift();
if(!first)throw Error('The update did not schedule a status read');
first();
await new Promise(resolve=>setImmediate(resolve));
const blocked=switchButton.disabled, failedReads=reads;
unreachable=false;
const retry=timers.shift();
if(!retry)throw Error('The update did not schedule another status read');
retry();
await new Promise(resolve=>setImmediate(resolve));
return {blocked,unlocked:!switchButton.disabled,lxcChecks,applies,failedReads,reads};
""", _payload(
        lxc_channel_switch=True, worker_reserved=False,
        install={"kind": "none", "method": "lxc", "can_apply": False},
        settings={"update_channel": "stable", "update_channel_managed": True},
    ), timer="const timers=[];const setTimeout=(fn,ms)=>{if(ms===1000)timers.push(fn);};")
    assert result == {"blocked": True, "unlocked": True, "lxcChecks": 1, "applies": 1,
                      "failedReads": 2, "reads": 3}


def test_advanced_release_pages_replace_rows_and_reset_for_new_channel(english_update_dates):
    """Keep long release histories compact and use one result list per channel."""
    result = _update_actions("""
let requests=0;
const j=async url=>{
  if(url.startsWith('/api/v1/update/releases')){
    requests++;
    if(url.endsWith('stable'))return {items:data.rows,stale:true};
    if(url.endsWith('beta'))return {items:data.rows.map(row=>({
      ...row,tag:row.tag.replace('v2.0.','v3.0.'),url:row.url.replace('v2.0.','v3.0.')
    }))};
    return {items:[]};
  }
  return data;
};
""", """
const channel=$('#up-channel'), list=$('#up-release-list'), pages=$('#up-release-pages');
const range=$('#up-releases-range'), newer=$('#up-releases-newer'), older=$('#up-releases-older');
const snapshot=()=>({html:list.innerHTML,range:range.textContent,newer:newer.disabled,older:older.disabled});
channel.value='stable';
await click('#up-releases');
const first=snapshot(), staleWarning=$('#up-release-message').innerHTML;
await click('#up-releases-older');
const last=snapshot();
await click('#up-releases-newer');
const returned=snapshot();
await click('#up-releases-older');
const beforeSwitch=snapshot();
channel.value='beta';
channel.onchange();
const cleared=pages.hidden&&!list.innerHTML;
await click('#up-releases');
const switched=snapshot();
channel.value='rc';
channel.onchange();
await click('#up-releases');
return {first,last,returned,beforeSwitch,cleared,switched,requests,staleWarning,empty:$('#up-release-message').innerHTML};
""", _payload(rows=[{"tag": f"v2.0.{index}", "stage": "stable",
                      "url": f"https://github.com/BlizzHacker/romarr/releases/tag/v2.0.{index}",
                      "published": {7: "2026-12-03T17:05:00Z", 6: "2026-12-02T12:00:00Z",
                                    2: "2026-12-03T14:00:00Z", 1: "2026-12-03"}.get(index)}
                     for index in range(7, 0, -1)]))
    assert result["first"]["html"].count('aria-label="Details for ') == 5
    assert re.findall(r'<td>(v[\d.]+)</td>', result["first"]["html"]) == [
        "v2.0.7", "v2.0.6", "v2.0.5", "v2.0.4", "v2.0.3",
    ]
    assert "Showing saved releases" in result["staleWarning"]
    assert result["first"]["range"] == "1–5 of 7"
    assert result["first"]["newer"] and not result["first"]["older"]
    assert result["last"]["html"].count('aria-label="Details for ') == 2
    assert re.findall(r'<td>(v[\d.]+)</td>', result["last"]["html"]) == ["v2.0.2", "v2.0.1"]
    first_dates = re.findall(r'<td data-label="Release Date">(.*?)</td>', result["first"]["html"])
    last_dates = re.findall(r'<td data-label="Release Date">(.*?)</td>', result["last"]["html"])
    assert first_dates == [
        '12-3-2026 <span class="update-release-clock">5:05 PM</span>', "12-2-2026", "—", "—", "—",
    ]
    assert last_dates == ['12-3-2026 <span class="update-release-clock">2:00 PM</span>', "12-3-2026"]
    assert result["last"]["range"] == "6–7 of 7"
    assert result["last"]["older"] and not result["last"]["newer"]
    assert result["returned"] == result["first"]
    assert result["beforeSwitch"] == result["last"]
    assert result["cleared"] and result["requests"] == 3
    assert re.findall(r'<td>(v[\d.]+)</td>', result["switched"]["html"]) == [
        "v3.0.7", "v3.0.6", "v3.0.5", "v3.0.4", "v3.0.3",
    ]
    assert result["switched"]["range"] == "1–5 of 7"
    assert result["switched"]["newer"] and not result["switched"]["older"]
    assert "Release candidate is no longer available." in result["empty"]


@pytest.mark.parametrize("latest_at,installed_suffix,latest_suffix", [
    ("2026-12-05T17:00:00Z", None, None),
    ("2026-12-04T17:00:00Z", "3:00 PM", "5:00 PM"),
    ("2026-12-04T15:00:00Z", "aaaaaaaa", "bbbbbbbb"),
    ("", "aaaaaaaa", "bbbbbbbb"),
])
def test_pr_preview_comparison_keeps_dates_in_four_ordered_columns(
        latest_at, installed_suffix, latest_suffix, english_update_dates):
    result = _update_actions("""
const j=async url=>url.endsWith('/pr-preview/check')?{
  state:'available',latest_revision:'b'.repeat(40),
  latest_date:data.latest_at.slice(0,10)||'2026-12-04',latest_at:data.latest_at
}:data;
""", """
await click('#up-check');
return $('#up-version-comparison').innerHTML;
""", _payload(
        latest_at=latest_at,
        build={"type":"development", "source_ref":"refs/pull/42/head",
               "source_repository":"Example/romarr", "source_revision":"a"*40,
               "source_committed_at":"2026-12-04T15:00:00Z"},
    ))
    assert re.findall(r'<div><span>([^<]+)</span>', result) == [
        "Installed build", "Installed Build Date", "Latest Preview Build", "Source revision",
    ]
    before = result.split("Installed Build Date", 1)[1].split("</div>", 1)[0]
    after = result.split("Latest Preview Build", 1)[1].split("</div>", 1)[0]
    assert "12-4-2026" in before
    assert ("12-5-2026" if latest_at.startswith("2026-12-05") else "12-4-2026") in after
    assert 'class="update-newer"' in after
    for value, suffix in ((before, installed_suffix), (after, latest_suffix)):
        if suffix:
            assert suffix in value
        else:
            assert "update-build-clock" not in value and "update-build-revision" not in value


def test_preview_check_uses_pull_request_endpoint_and_preserves_source_revision():
    """Keep the installed preview visible and send only the preview status request."""
    result = _update_actions("""
const calls=[];
const j=async url=>{
  if(url==='/api/v1/update')return data;
  calls.push(url);
  return {state:'current',message:'Confirmed current preview.'};
};
""", """
await click('#up-check');
return {calls,heading:$('#up-update-heading').innerHTML,
  identity:$('#up-version-comparison').innerHTML,status:$('#up-msg').innerHTML,
  apply:!!$('#up-apply')};
""", _payload(
        build={"type": "development", "source_ref": "refs/pull/42/head",
               "source_repository": "Example/romarr", "source_revision": "a" * 40},
        install={"kind": "git", "can_apply": True},
        check_status={"state": "available", "last_success_id": "older-release-check"},
    ))
    assert result["calls"] == ["/api/v1/update/pr-preview/check"]
    assert "Updates</h2>" in result["heading"]
    assert "<span>Installed build</span><strong>Development</strong>" in result["identity"]
    assert "<span>Source revision</span>" in result["identity"] and "aaaaaaaa" in result["identity"]
    latest = result["identity"].split("Latest Preview Build", 1)[1].split("</div>", 1)[0]
    assert "update-newer" not in latest
    assert 'data-state="current"' in result["status"] and "Updates" in result["status"]
    assert not result["apply"]


def test_preview_last_checked_tracks_success_for_the_installed_build(english_update_dates):
    result = _update_actions("""
let now=Date.parse('2026-12-06T16:01:00Z'),count=0;
Date.now=()=>now;
let saved=null;
const j=async url=>{
  if(url==='/api/v1/update')return {...data,preview_check:saved};
  count++;
  if(count>2)throw Error('Check failed');
  const checked_at=new Date(Date.now()).toISOString();
  saved=count===1?{state:'current',installed_at:'2026-12-05T15:00:00Z',checked_at}
    :{state:'available',installed_at:'2026-12-05T15:00:00Z',latest_revision:'b'.repeat(40),
      latest_date:'2026-12-06',latest_at:'2026-12-06T15:00:00Z',checked_at};
  return saved;
};
""", """
const comparison=()=>$('#up-version-comparison').innerHTML;
const installed=()=>comparison().split('<p class="help update-install">',2)[1];
const before=installed();
const browseOnly=$('#page').innerHTML.includes('id="up-channel-save" hidden disabled');
await click('#up-check');
const current=installed();
now+=60000;
await click('#up-check');
const newer=installed();
now+=60000;
await click('#up-check');
const failed=installed();
delete RENDER.update.view;
await RENDER.update();
const reopened=installed(), available= comparison().includes('class="update-newer"');
saved=null;
data.build.source_revision='c'.repeat(40);
await RENDER.update();
return {before,current,newer,failed,reopened,browseOnly,available,nextBuild:installed(),comparison:comparison()};
""", _payload(
        install={"kind": "lxc"},
        build={"type": "development", "source_ref": "refs/pull/42/head",
               "source_repository": "Example/romarr", "source_revision": "a" * 40},
    ))
    assert "Proxmox LXC · Last checked —" in result["before"]
    assert result["browseOnly"]
    assert '</div></div><p class="help update-install">Proxmox LXC · Last checked ' in result["comparison"]
    assert result["available"]
    assert 'datetime="2026-12-06T16:01:00.000Z"' in result["current"]
    assert 'datetime="2026-12-06T16:02:00.000Z"' in result["newer"]
    assert result["failed"] == result["reopened"] == result["newer"]
    assert "Last checked —" in result["nextBuild"]


def test_preview_check_flushes_a_deferred_plugin_inventory_refresh():
    """Finish a plugin refresh once an overlapping preview check releases the controls."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finishPlugin,finishCheck,reads=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'&&JSON.parse(options.body).name==='ApplyPluginUpdates')
    return new Promise(resolve=>{finishPlugin=resolve;});
  if(url==='/api/v1/update/pr-preview/check')
    return new Promise(resolve=>{finishCheck=resolve;});
  reads++;
  return data;
};
""", """
const plugin=click('#up-plugins');
const check=click('#up-check');
await new Promise(resolve=>setImmediate(resolve));
if(!finishPlugin||!finishCheck)throw Error('Expected both requests to be waiting');
finishPlugin({ok:true,updated:[]});
await plugin;
const before={reads,blocked:$('#up-plugins').disabled};
finishCheck({state:'current',message:'Confirmed current preview.'});
await check;
await new Promise(resolve=>setImmediate(resolve));
return {before,after:{reads,blocked:$('#up-plugins').disabled},
  status:$('#up-msg').innerHTML};
""", _payload(
        build={"type": "development", "source_ref": "refs/pull/42/head",
               "source_repository": "Example/romarr", "source_revision": "a" * 40},
        install={"kind": "git", "can_apply": True}, worker_reserved=False,
        plugin_update_pending=False, plugins={"Example": {"source": "fixture"}},
    ), plugin_update=True)
    assert result["before"] == {"reads": 1, "blocked": True}
    assert result["after"] == {"reads": 2, "blocked": False}
    assert "Updates" in result["status"]


def test_channel_save_clears_the_previous_inline_release_verdict():
    """The previous channel's successful verdict must not stay beside Check Now."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let channel='stable', requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config'){
    channel=JSON.parse(options.body).update_channel;
    return {};
  }
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:channel==='stable'?'current':'available'};
  }
  return requestId?{...data,settings:{update_channel:channel},
    check_status:{state:channel==='stable'?'current':'available',channel,last_success_channel:channel,
      last_success_id:channel,last_success_request_id:requestId}}:data;
};
""", """
await click('#up-check');
const before=$('#up-update-heading').innerHTML;
$('#up-channel').value='beta';
await click('#up-channel-save');
return {before,after:$('#up-check-indicator').innerHTML,heading:$('#up-update-heading').innerHTML,
  confirmation:$('#up-channel-saved').innerHTML};
""", _payload())
    assert "ROMarr is up to date" in result["before"]
    assert not result["after"]
    assert "New Update Available" in result["heading"]
    assert "✓</span> Channel saved" in result["confirmation"]


def test_advanced_current_channel_result_keeps_update_verdict_in_overview():
    """Confirm the save in Advanced and display the update verdict in the overview."""
    result = _update_actions("""
let requestId;
const j=async(url,options)=>{
  if(url==='/api/v1/config')return {};
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    return {ok:true,state:'current',message:'Up to date for beta'};
  }
  return requestId?{...data,settings:{update_channel:'beta'},latest_version:'1.8.1',
    check_status:{state:'current',channel:'beta',last_success_channel:'beta',
      last_success_id:'new',last_success_request_id:requestId}}:data;
};
""", """
$('#up-channel').value='beta';
await click('#up-channel-save');
return {heading:$('#up-update-heading').innerHTML, status:$('#up-channel-saved').innerHTML};
""", _payload())
    assert "ROMarr is up to date" in result["heading"]
    assert "✓</span> Channel saved" in result["status"]
    assert "ROMarr is up to date" not in result["status"]


def test_advanced_inspection_replaces_previous_result_and_explains_missing_pr():
    """Retire previous PR details when an inspection returns a missing PR."""
    result = _update_actions("""
const j=async(url,options)=>{
  if(url!=='/api/v1/update/pr')return data;
  const {number}=JSON.parse(options.body);
  if(number===23){
    commandResponseStatus=400;
    return {error:'No official ROMarr PR found for #23.'};
  }
  commandResponseStatus=200;
  return {number,title:'Review '+number,author:'Example',checks_passed:true};
};
""", """
const result=$('#up-pr-result'), message=$('#up-pr-inspection-message');
await inspectListedPr(22);
const first=result.innerHTML;
await inspectListedPr(23);
const missing={details:result.innerHTML,notice:message.innerHTML};
await inspectListedPr(24);
return {first,missing,details:result.innerHTML,notice:message.innerHTML};
""", _payload())
    assert "Review 22" in result["first"]
    assert not result["missing"]["details"]
    assert "No official ROMarr PR found for #23." in result["missing"]["notice"]
    assert "Review 24" in result["details"]
    assert not result["notice"]

def test_closed_pr_displays_plain_feedback_without_a_result_card():
    """A closed PR should leave the results empty beside a concise explanation."""
    got = _update_actions("""
const j=async url=>url==='/api/v1/update/pr'?{error:'PR #377 is closed.'}:data;
""", """
await inspectListedPr(377);
return {message:$('#up-pr-inspection-message').innerHTML,
  result:$('#up-pr-result').innerHTML, enabled:!prButton(377).disabled};
""", _payload())
    assert "PR #377 is closed. Choose another PR." in got["message"]
    assert "update-check-icon" not in got["message"]
    assert not got["result"] and got["enabled"]

@pytest.mark.parametrize("rate_limited", [False, True])
@pytest.mark.parametrize("browser_picker", [False, True])
def test_release_catalogue_loads_on_picker_open_and_errors_only_on_browse(rate_limited, browser_picker):
    got = _update_actions("""
const requests=[];
const document={addEventListener(){},removeEventListener(){},activeElement:null};
const window={addEventListener(){},removeEventListener(){}};
const HTMLElement=data.browser_picker?class{
  static [Symbol.hasInstance](element){
    if(element!==controls['#up-channel'])return false;
    element.selectedOptions=[];
    element.options=[];
    element.getAttribute=name=>element[name];
    root.querySelector=()=>null;
    $('#up-release-picker').closest=()=>null;
    $('#up-release-trigger').removeAttribute=()=>{};
    const options=$('#up-release-options');
    options.hidden=true;
    options.contains=()=>false;
    return true;
  }
}:undefined;
const j=async url=>{
  if(url.startsWith('/api/v1/update/releases')){
    requests.push(url);
    if(data.rate_limited){
      commandResponseStatus=429;
      return {error:'GitHub rate limit · Retry in 11 min'};
    }
    return {items:[{stage:'stable',tag:'v1.21.7',published:'2026-12-06'}]};
  }
  return data;
};
""", """
$('#up-advanced-card').events.updateadvancedshown?.();
const channel=$('#up-channel');
const openPicker=data.browser_picker?$('#up-release-trigger').onclick:channel.events.pointerdown;
channel.value='stable';
channel.options=['stable','rc','beta','alpha','nightly'].map(value=>({value,textContent:value}));
Object.defineProperty(channel,'selectedOptions',{
  get:()=>channel.options.filter(option=>option.value===channel.value),
});
await new Promise(resolve=>setImmediate(resolve));
const before=[...requests], openingMessage=$('#up-release-message').innerHTML;
openPicker();
await new Promise(resolve=>setImmediate(resolve));
const afterPicker=[...requests], pickerMessage=$('#up-release-message').innerHTML;
if(!data.rate_limited){
  openPicker();
  await new Promise(resolve=>setImmediate(resolve));
}
await click('#up-releases');
return {before,openingMessage,afterPicker,pickerMessage,requests,result:$('#up-release-message').innerHTML};
""", _payload(rate_limited=rate_limited, browser_picker=browser_picker))
    assert got["before"] == []
    assert not got["openingMessage"] and not got["pickerMessage"]
    assert got["afterPicker"] == ["/api/v1/update/releases?channel=alpha"]
    assert got["requests"] == ["/api/v1/update/releases?channel=alpha",
                               "/api/v1/update/releases?channel=stable"]
    assert ("GitHub rate limit · Retry in 11 min" in got["result"]) is rate_limited


def test_failed_release_refresh_keeps_the_last_rendered_results():
    got = _update_actions("""
let calls=0;
const j=async url=>{
  if(!url.startsWith('/api/v1/update/releases'))return data;
  if(++calls===2)return {error:'GitHub rate limit'};
  return {items:[{stage:'stable',tag:'v1.21.7',published:'2026-12-06'}]};
};
""", """
$('#up-channel').value='stable';
await click('#up-releases');
const before=$('#up-release-list').innerHTML;
await click('#up-releases');
return {before,after:$('#up-release-list').innerHTML,message:$('#up-release-message').innerHTML};
""", _payload())
    assert "v1.21.7" in got["before"] and got["after"] == got["before"]
    assert "GitHub rate limit" in got["message"]


def test_status_refresh_updates_nightly_release_controls():
    """A channel saved elsewhere also updates the controls on this page."""
    got = _update_actions("""
let reads=0;
const j=async url=>{
  if(url==='/api/v1/update')return ++reads===1?data:{...data,worker_reserved:false,
    settings:{...data.settings,update_channel:'nightly'}};
  throw Error('Unexpected request '+url);
};
""", """
await startStatusRead();
await new Promise(resolve=>setImmediate(resolve));
return {selected:$('#up-channel').value,hidden:$('#up-releases').hidden,
  guidance:$('#up-nightly-guidance').textContent};
""", _payload(worker_reserved=None, settings={"update_channel": "stable"}))
    assert got["selected"] == "nightly" and got["hidden"]
    assert "Click Check Now to look for a Nightly build." == got["guidance"]


def test_late_release_failure_keeps_the_newer_inspection_error():
    """A slow GitHub reply must leave the latest clicked action's warning in place."""
    got = _update_actions("""
const failure='Update check failed';
let release;
const pending=new Promise(resolve=>{release=resolve;});
const j=async url=>{
  if(url.startsWith('/api/v1/update/releases?'))return pending;
  if(url==='/api/v1/update/pr')return {error:failure};
  return data;
};
""", """
const loading=click('#up-releases');
await inspectListedPr(77);
release({error:failure});
await loading;
return {inspect:$('#up-pr-inspection-message').innerHTML,release:$('#up-release-message').innerHTML};
""", _payload())
    assert "Update check failed" in got["inspect"]
    assert not got["release"]


def test_lxc_switch_receipt_expires_during_confirmation():
    """An expired offer restores Check Now, including during a confirmation."""
    got = _update_actions("""
let time=1000, applies=0;
Date.now=()=>time;
globalThis.confirm=()=>{time+=2000;return true;};
const j=async url=>{
  if(url.endsWith('/lxc/check'))return {ok:true,channel:'stable',tag:'v1.21.0',
    label:'v1.21.0',revision:'a'.repeat(40),receipt:'b'.repeat(32),expires_in:2};
  if(url.endsWith('/lxc/apply'))applies++;
  return data;
};
""", """
const check=$('#up-lxc-check');
$('#up-lxc-channel').value='stable';
await click('#up-lxc-check');
return {restored:!check.disabled,applies,status:$('#up-lxc-retry-detail').textContent};
""", _payload(lxc_channel_switch=True, worker_reserved=False))
    assert got["restored"] and not got["applies"]
    assert got["status"] == "Couldn’t switch channels. Click Switch Now to try again."


@pytest.mark.parametrize("move_focus", [False, True])
def test_preview_check_only_restores_keyboard_focus_if_it_was_lost(move_focus):
    """Keep keyboard focus on Check Now unless the user has moved elsewhere."""
    got = _update_actions("""
const document={activeElement:null,body:{}};
let finish;
const pending=new Promise(resolve=>{finish=resolve;});
const j=async url=>url.endsWith('/pr-preview/check')?pending:data;
""", """
const previous=$('#up-check'), other=$('#up-pr-list');
document.activeElement=previous;
const checking=click('#up-check');
const wasDisabled=previous.disabled;
document.activeElement=data.move_focus?other:document.body;
finish({state:'current',message:'Up to date.'});
await checking;
const focused=data.move_focus?other:$('#up-check');
return {wasDisabled,enabled:!focused.disabled,focused:document.activeElement===focused};
""", _payload(move_focus=move_focus, worker_reserved=False,
              build={"type":"development", "source_ref":"refs/pull/77/head",
                     "source_repository":"TenchiMisaki/romarr", "source_revision":"a"*40}))
    assert got == {"wasDisabled": True, "enabled": True, "focused": True}


def test_plugin_details_show_saved_status_before_manually_checking():
    html = _update(_payload(plugins={
        "if-archive": {"source": "https://github.com/example/if-archive.git",
                       "version": "0.2.1", "ref": "main", "commit": "a" * 40,
                       "update_check": {"status": "available", "last_success": 1700000000}},
    }))["html"]
    assert '<th scope="col">Status</th>' in html
    assert 'Update available</span>' in html
    assert 'class="btn ghost" id="up-plugins">Check Now</button>' in html
    assert 'id="up-plugins-check"' not in html
    assert 'class="update-plugin-details-box" id="up-plugin-details-0" hidden>' in html
    assert '>example/if-archive</a>' in html
    assert "Last successful check" in html


def test_plugin_check_reports_failed_inventory_refresh():
    """A completed check with a failed inventory read exposes refresh recovery."""
    got = _update_actions("""
let checks=0, reads=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name!=='PluginUpdateCheck')throw Error('Unexpected command');
    checks++;
    return {ok:true};
  }
  if(++reads>1)throw Error('Status offline');
  return data;
};
""", """
await click('#up-plugins');
const inventory=$('#up-plugin-inventory-note');
return {checks,retry:!!$('#up-status-retry'),stale:!inventory.hidden,note:inventory.textContent};
""", _payload(plugins={"fixture":{"source":"fixture"}},worker_reserved=False,plugin_update_pending=False))
    assert got["checks"] == 1 and not got["retry"] and got["stale"]
    assert "could not be refreshed" in got["note"]


def test_catalogue_only_install_can_check_before_any_plugin_rows_are_available():
    """Checking an unresolved catalogue source is possible without showing an unverified row."""
    result = _update_actions("""
let checked=false;
const j=async url=>{
  if(url==='/api/v1/command'){checked=true;return {ok:true};}
  if(!checked)return data;
  return {...data,plugins:{example:{source:'catalogue-slug',
    update_check:{status:'available',offered_revision:'b'.repeat(40)}}}};
};
""", """
const initial=root.innerHTML;
await click('#up-plugins');
return {checked,check:initial.includes('id="up-plugins">Check Now</button>'),
  table:initial.includes('aria-label="Installed plugin details"'),
  offer:$('#up-plugin-panel').innerHTML.includes('id="up-plugins">Update Plugins</button>')};
""", _payload(plugins={}, plugin_catalogue_check_available=True, worker_reserved=False,
              settings={"update_check": False}))
    assert result == {"checked": True, "check": True, "table": False, "offer": True}


@pytest.mark.parametrize("supported,hidden", [(True, False), (True, True), (False, False)])
def test_background_refresh_tracks_plugin_updates_with_app_checks_off(supported, hidden):
    got = _update_actions("""
let reads=0, tick, after=false, checked=false;
const document={hidden:data.hidden};
const window={setInterval(callback){tick=callback;return 1;},clearInterval(){}};
const j=async url=>{
  if(url!=='/api/v1/update')throw Error('Background refresh must read status only');
  reads++;
  if(!after)return data;
  return {...data,plugins:{example:{...data.plugins.example,commit:'b'.repeat(40),version:'0.3.1',
    update_check:checked?{status:'current'}:undefined}}};
};
""", """
after=true;
tick();
await new Promise(resolve=>setImmediate(resolve));
const afterInstall=$('#up-plugin-panel').innerHTML||'';
checked=true;
tick();
await new Promise(resolve=>setImmediate(resolve));
return {reads,updated:afterInstall.includes('Updated from 0.2.0'),
  current:($('#up-plugin-panel').innerHTML||'').includes('Up to Date')};
""", _payload(plugins={"example":{"source":"fixture","ref":"main","version":"0.2.0","commit":"a"*40}},
              plugin_update_supported=supported, worker_reserved=False, plugin_update_pending=False,
              hidden=hidden, settings={"update_check": False}))
    refreshes = supported and not hidden
    assert got == {"reads": 3 if refreshes else 1, "updated": refreshes, "current": refreshes}


@pytest.mark.parametrize("reply_lost", [False, True])
def test_stale_plugin_offer_rejects_the_whole_batch(reply_lost):
    """Show the batch rejection when the command or its saved receipt reports it."""
    got = _update_actions("""
let request=null, publishReceipt=false;
const rejection={ok:false,offer_rejected:true,updated:[],
  failed:{stale:'The verified update offer changed. Check again.'},
  message:'The verified update offers changed. Check again.'};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    request=JSON.parse(options.body);
    if(data.reply_lost)throw Error('Reply lost');
    return rejection;
  }
  return {...data,plugin_update_pending:false,
    plugin_update_result:publishReceipt?{request_id:request.request_id,result:rejection}:null};
};
""", """
await click('#up-plugins');
if(data.reply_lost){
  publishReceipt=true;
  await startStatusRead();
  await new Promise(resolve=>setImmediate(resolve));
}
const html=$('#up-plugin-panel').innerHTML;
return {target:request.target,message:$('#up-plugin-msg').innerHTML,
  unconfirmed:html.includes('Result unconfirmed'),failed:html.includes('Update failed'),
  retry:html.includes('id="up-plugins">Check Now</button>')};
""", _payload(plugins={
        "stale":{"source":"stale-source","commit":"a"*40,"update_check":{"status":"available","offered_revision":"b"*40}},
        "ready":{"source":"ready-source","commit":"a"*40,"update_check":{"status":"available","offered_revision":"c"*40}},
    }, reply_lost=reply_lost, worker_reserved=False, plugin_update_pending=False,
       settings={"update_check":False}))
    assert "No plugins were installed. The verified update offers changed. Check again." in got.pop("message")
    assert got == {
        "target": {"stale": "b"*40, "ready": "c"*40},
        "unconfirmed": False, "failed": False, "retry": True,
    }


def test_a_second_batch_keeps_the_previous_plugin_failure():
    got = _update_actions("""
let offerSecond=false,installed=false;
const writes=[];
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    const target=JSON.parse(options.body).target;
    writes.push(Object.keys(target));
    if(Object.hasOwn(target,'first'))return {ok:false,updated:[],failed:{first:'plugin failed'}};
    installed=true;
    return {ok:true,updated:['second']};
  }
  return {...data,plugins:{first:data.plugins.first,second:{...data.plugins.second,
    commit:installed?'c'.repeat(40):'a'.repeat(40),
    update_check:installed?undefined:offerSecond?{status:'available',offered_revision:'c'.repeat(40)}:{status:'current'}}}};
};
""", """
await click('#up-plugins');
offerSecond=true;
await pollUpdateStatus(true);
await click('#up-plugins');
const rows=$('#up-plugin-panel').innerHTML.split('</tr>');
return {writes,failed:rows.find(row=>row.includes('<td>first</td>')).includes('Update failed'),
  updated:rows.find(row=>row.includes('<td>second</td>')).includes('Updated')};
""", _payload(plugins={
        "first":{"source":"first-source","commit":"a"*40,"update_check":{"status":"available","offered_revision":"b"*40}},
        "second":{"source":"second-source"},
    },worker_reserved=False,plugin_update_pending=False,settings={"update_check":False}),expose_poll=True)
    assert got == {"writes":[["first"],["second"]],"failed":True,"updated":True}


def test_a_new_offer_during_install_refresh_is_not_hidden_by_completion():
    got = _update_actions("""
let applied=false;
const writes=[];
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    const command=JSON.parse(options.body);
    writes.push(command.target);
    applied=true;
    return {ok:true,updated:['example']};
  }
  return applied?{...data,plugins:{example:{...data.plugins.example,commit:'b'.repeat(40),
    version:'0.3.1',update_check:{status:'available',offered_revision:'c'.repeat(40)}}}}:data;
};
""", """
await click('#up-plugins');
const after=$('#up-plugin-panel').innerHTML;
await click('#up-plugins');
return {available:after.includes('Update available'),write:writes};
""", _payload(plugins={"example":{"source":"fixture","ref":"main","version":"0.2.0","commit":"a"*40,
        "update_check":{"status":"available","offered_revision":"b"*40}}},
        worker_reserved=False,plugin_update_pending=False,settings={"update_check":False}))
    assert got == {"available": True, "write": [{"example": "b"*40}, {"example": "c"*40}]}


@pytest.mark.parametrize("status", ["available", "source_moved"])
def test_saved_plugin_offer_is_actionable_without_another_check(status):
    got = _update_actions("""
const writes=[];
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    writes.push(JSON.parse(options.body));
    return {ok:false,failed:{example:'The checked plugin revision changed. Check again.'},updated:[]};
  }
  return data;
};
""", """
const initial=root.innerHTML.includes('id="up-plugins">Update Plugins</button>');
await click('#up-plugins');
const retry=$('#up-plugin-panel').innerHTML.includes('id="up-plugins">Check Now</button>');
return {initial,retry,writes:writes.map(({name,target})=>({name,target}))};
""", _payload(plugins={"example": {"source": "fixture", "update_check": {
        "status": status, "last_success": 1, "last_success_status": status, "offered_revision": "b" * 40,
    }}}, worker_reserved=False, plugin_update_pending=False, settings={"update_check": False}))
    assert got == {
        "initial": True, "retry": True,
        "writes": [{"name": "ApplyPluginUpdates", "target": {"example": "b" * 40}}],
    }


@pytest.mark.parametrize("check_status", ["available", "source_moved"])
def test_plugin_card_uses_one_control_to_check_then_update(check_status):
    """A check never installs, and only the same control starts an available update."""
    got = _update_actions("""
let availability='current',lastSuccess=1;
const writes=[];
const document={activeElement:null,body:{}};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    const name=JSON.parse(options.body).name;
    writes.push(name);
    if(name==='PluginUpdateCheck'){
      availability=data.plugin_check_result;
      lastSuccess++;
      return {ok:true};
    }
    availability='current';
    return {ok:true,updated:['example'],unchanged:[]};
  }
  const source=data.plugins.example;
  return {...data,plugins:{example:{...source,update_check:{status:availability,last_success:lastSuccess,offered_revision:'b'.repeat(40)}}}};
};
""", """
const initial=root.innerHTML.includes('id="up-plugins">Check Now</button>');
$('#up-plugins').focus();
await click('#up-plugins');
const checked=$('#up-plugin-panel').innerHTML.includes('class="btn" id="up-plugins">Update Plugins</button>');
const visibleStatus=$('#up-plugin-panel').innerHTML;
const showedMove=visibleStatus.includes('Source moved</span>');
const showedCurrent=visibleStatus.includes('Up to Date</span>');
const message=$('#up-plugin-msg').innerHTML;
const checkOnly=writes.length===1;
const focused=document.activeElement===$('#up-plugins');
await click('#up-plugins');
const finished=$('#up-plugin-panel').innerHTML.includes('id="up-plugins">Check Now</button>');
availability='available';
lastSuccess++;
await pollUpdateStatus(true);
const newer=$('#up-plugin-panel').innerHTML.includes('id="up-plugins">Update Plugins</button>');
return {initial,checked,showedMove,showedCurrent,checkOnly,focused,finished,newer,writes,message};
""", _payload(plugins={"example":{"source":"fixture"}},worker_reserved=False,
              plugin_check_result=check_status, settings={"update_check": False}), expose_poll=True)
    warning = got.pop("message")
    if check_status in ("available", "source_moved"):
        assert warning == ""
    assert got == {"initial": True, "checked": True, "showedMove": False,
                   "showedCurrent": check_status == "source_moved",
                   "checkOnly": True, "focused": True,
                   "finished": True, "newer": True, "writes": ["PluginUpdateCheck", "ApplyPluginUpdates"]}


@pytest.mark.parametrize("updated", [False, True])
@pytest.mark.parametrize("matches_receipt", [False, True])
def test_plugin_source_migration_displays_only_its_verified_result(updated, matches_receipt):
    got = _update_actions("""
const document={activeElement:null,body:{}};
let checked=false,installed=false,inventoryChanged=false;
const source='https://git.romarr.app/romarr/rom-hub-homebrew';
const commit=(data.updated?'b':'a').repeat(40);
const migrated={source,ref:'main',commit};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    const name=JSON.parse(options.body).name;
    if(name==='PluginUpdateCheck'){checked=true;return {ok:true};}
    installed=true;
    return {ok:true,[data.updated?'updated':'unchanged']:['homebrew'],migrated:{homebrew:migrated}};
  }
  const plugin=installed?{...migrated,commit:data.matchesReceipt&&!inventoryChanged?commit:'c'.repeat(40),
    version:data.updated?'2.0.0':'1.0.0'}:{...data.plugins.homebrew,
    update_check:{status:checked?(data.updated?'available':'source_moved'):'current',
      last_success:checked?2:1,offered_revision:'b'.repeat(40)}};
  return {...data,plugins:{homebrew:plugin}};
};
""", """
await click('#up-plugins');
await click('#up-plugins');
const rendered=$('#up-plugin-panel').innerHTML;
inventoryChanged=true;
await pollUpdateStatus(true);
const afterChange=$('#up-plugin-panel').innerHTML;
return {rendered,afterChange};
""", _payload(plugins={"homebrew": {
        "source": "https://github.com/BlizzHacker/rom-hub-homebrew",
        "ref": "main", "commit": "a"*40, "version": "1.0.0",
    }}, worker_reserved=False, plugin_update_pending=False, settings={"update_check": False},
        updated=updated, matchesReceipt=matches_receipt), expose_poll=True)
    status = "Updated from 1.0.0" if updated else "Up to Date"
    assert (status in got["rendered"]) is matches_receipt
    assert status not in got["afterChange"]


@pytest.mark.parametrize("catalogue_only", [False, True])
def test_install_without_plugin_install_support_hides_plugin_updates(catalogue_only):
    """Hide plugin controls even when a saved offer or catalogue source is present."""
    plugins = {} if catalogue_only else {"example": {
        "source": "https://github.com/example/plugin",
        "update_check": {"status": "available", "offered_revision": "b" * 40},
    }}
    html = _update(_payload(plugins=plugins, plugin_update_supported=False,
                            plugin_catalogue_check_available=catalogue_only))["html"]
    assert 'id="up-plugin-section" hidden' in html
    assert 'id="up-plugin-heading"' not in html
    assert 'id="up-plugins"' not in html


@pytest.mark.parametrize("failure", ["row", "request", "unavailable", "mixed"])
def test_failed_plugin_check_only_offers_retry_without_a_verified_update(failure):
    """Failed checks never offer a reinstall. A verified update can still be applied."""
    got = _update_actions("""
let status='current';
const writes=[], targets=[];
const document={activeElement:null,body:{}};
globalThis.previewConfirm=()=>{throw new Error('Unexpected reinstall confirmation');};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    const name=JSON.parse(options.body).name;
    writes.push(name);
    if(name==='PluginUpdateCheck'){
      if(data.failure==='request')return {ok:false};
      status=data.failure==='unavailable'?'unavailable':'failed';
      return {ok:true};
    }
    targets.push(JSON.parse(options.body).target);
    return {ok:true,updated:[],unchanged:['other']};
  }
  const plugins={example:{...data.plugins.example,update_check:{status,last_success:1}}};
  if(data.failure==='mixed')plugins.other={source:'other',
    update_check:{status:status==='failed'?'available':'current',last_success:1,offered_revision:'b'.repeat(40)}};
  return {...data,plugins};
};
""", """
await click('#up-plugins');
const markup=$('#up-plugin-panel').innerHTML;
const offered=markup.includes('id="up-plugins">Update Plugins</button>');
const retry=markup.includes('id="up-plugins">Check Now</button>');
const fallback=markup.includes('id="up-plugins-fallback"');
const afterCheck=writes.slice();
await click('#up-plugins');
return {offered,retry,fallback,afterCheck,writes,targets};
""", _payload(plugins={"example":{"source":"fixture"}},worker_reserved=False,
              plugin_update_supported=True,failure=failure,settings={"update_check":False}))
    offered = failure == "mixed"
    assert got == {
        "offered": offered, "retry": not offered, "fallback": False,
        "afterCheck": ["PluginUpdateCheck"], "targets": [{"other": "b" * 40}] if offered else [],
        "writes": ["PluginUpdateCheck", "ApplyPluginUpdates" if offered else "PluginUpdateCheck"],
    }


@pytest.mark.parametrize("status,label", [
    ("current", "Up to Date"), ("available", "Update available"),
    ("failed", "Check failed"), ("unavailable", "Check failed"),
])
def test_plugin_check_publishes_row_status_after_feedback_hold(status, label):
    """A fast response must not reveal row results while the check is still showing."""
    got = _update_actions("""
let reads=0, checked=false;
const j=async url=>{
  if(url==='/api/v1/command'){
    checked=true;
    return {ok:true};
  }
  reads++;
  return checked?{...data,plugins:{example:{...data.plugins.example,
    update_check:{status:data.status,last_success:100}}}}:data;
};
""", """
const wait=()=>new Promise(resolve=>setImmediate(resolve));
const pending=click('#up-plugins');
await wait();
const during={reads,checking:$('#up-plugin-progress').innerHTML.includes('Checking plugin updates'),
  disabled:$('#up-plugins').disabled,result:($('#up-plugin-panel').innerHTML||'').includes(data.label)};
timers.shift()();
await pending;
return {during,reads,checking:$('#up-plugin-progress').innerHTML.includes('Checking plugin updates'),
  indicator:$('#up-plugin-progress').innerHTML,
  result:$('#up-plugin-panel').innerHTML.includes(data.label)};
""", _payload(plugins={"example":{"source":"fixture"}}, worker_reserved=False,
              status=status, label=label, settings={"update_check":False}),
              timer="const timers=[];const setTimeout=fn=>timers.push(fn);", hold_feedback=True)
    assert got == {
        "during": {"reads": 1, "checking": True, "disabled": True, "result": False},
        "reads": 2, "checking": False, "indicator": "", "result": True,
    }


@pytest.mark.parametrize("count", [5, 6])
def test_pull_request_paging_matches_release_controls(count):
    """Show shared pager styling only when another page is available."""
    result = _update_actions("""
const j=async url=>url==='/api/v1/update/prs'?{items:data.rows}:data;
""", """
await click('#up-pr-list');
const pages=$('#up-pr-pages'), previous=$('#up-pr-newer'), next=$('#up-pr-older');
const range=$('#up-pr-range'), list=$('#up-pr-choices');
const snapshot=()=>({hidden:pages.hidden,previous:previous.disabled,next:next.disabled,
  range:range.textContent,rows:(list.innerHTML.match(/Details for PR #/g)||[]).length});
const first=snapshot();
await click('#up-pr-older');
const last=snapshot();
await click('#up-pr-newer');
return {first,last,returned:snapshot(),html:root.innerHTML};
""", _payload(rows=[{"number": number, "title": f"Change {number}"} for number in range(count, 0, -1)]))
    assert 'class="btn ghost" id="up-pr-newer" aria-label="Previous pull requests"' in result["html"]
    assert 'class="btn ghost" id="up-pr-older" aria-label="Next pull requests"' in result["html"]
    first = {"hidden": count == 5, "previous": True, "next": count == 5,
             "range": "" if count == 5 else "1–5 of 6", "rows": 5}
    assert result["first"] == result["returned"] == first
    assert result["last"] == (first if count == 5 else {
        "hidden": False, "previous": False, "next": True, "range": "6–6 of 6", "rows": 1,
    })



def test_pull_request_paging_loads_past_the_first_github_page():
    """Keep five visible rows while loading the next batch on demand."""
    result = _update_actions("""
const calls=[];
const j=async url=>{
  if(url==='/api/v1/update/prs'){calls.push(1);return {items:data.rows,next_page:2};}
  if(url==='/api/v1/update/prs?page=2'){
    calls.push(2);
    if(calls.filter(page=>page===2).length===1)throw Error('Temporary catalogue error');
    return {items:[data.rows[29],{number:1,title:'Older PR'}]};
  }
  return data;
};
""", """
await click('#up-pr-list');
const next=$('#up-pr-older'), previous=$('#up-pr-newer'), list=$('#up-pr-choices');
for(let i=0;i<5;i++)await click('#up-pr-older');
const visibleBeforeError=list.innerHTML;
const before={calls:[...calls],next:next.disabled,rows:(visibleBeforeError.match(/Details for PR #/g)||[]).length};
await click('#up-pr-older');
const afterError={next:next.disabled,previous:previous.disabled,range:$('#up-pr-range').textContent,
  rowsPreserved:list.innerHTML===visibleBeforeError,message:$('#up-pr-catalogue-message').innerHTML};
await click('#up-pr-older');
const last={range:$('#up-pr-range').textContent,next:next.disabled,
  older:list.innerHTML.includes('Older PR'),rows:(list.innerHTML.match(/Details for PR #/g)||[]).length};
await click('#up-pr-newer');
return {before,afterError,last,calls,returned:$('#up-pr-range').textContent};
""", _payload(rows=[{"number": number, "title": f"Change {number}"} for number in range(31, 1, -1)]))
    assert result["before"] == {"calls": [1], "next": False, "rows": 5}
    assert "Temporary catalogue error" in result["afterError"]["message"]
    assert result["afterError"]["rowsPreserved"]
    assert result["afterError"]["range"] == "26–30" and not result["afterError"]["next"]
    assert result["last"] == {"range": "31–31 of 31", "next": True, "older": True, "rows": 1}
    assert result["calls"] == [1, 2, 2] and result["returned"] == "26–30 of 31"



@pytest.mark.parametrize("focus_target", ["body", "outside", "details"])
def test_pr_pager_restores_focus_only_when_not_moved(focus_target):
    """Keep keyboard focus on the pager unless the user has moved it."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let complete;
const j=async url=>{
  if(url==='/api/v1/update/prs')return {items:data.rows,next_page:2};
  if(url==='/api/v1/update/prs?page=2')return new Promise(resolve=>{complete=resolve;});
  return data;
};
""", """
await click('#up-pr-list');
const next=$('#up-pr-older'), other=$('#up-advanced-toggle');
const details=prButton(6);
Object.defineProperty($('#up-pr-choices'),'innerHTML',{
  set(){if(document.activeElement===details)document.activeElement=document.body;}
});
next.focus();
const pending=click('#up-pr-older');
while(!complete)await Promise.resolve();
if(data.focus_target==='outside')other.focus();
else document.activeElement=data.focus_target==='details'?details:document.body;
complete({items:[{number:1,title:'Older PR'}]});
await pending;
const expected={body:$('#up-pr-newer'),outside:other,details:document.body};
return {preserved:document.activeElement===expected[data.focus_target],
  range:$('#up-pr-range').textContent};
""", _payload(focus_target=focus_target, rows=[{"number": number, "title": f"Change {number}"}
                                        for number in range(6, 1, -1)]))
    assert result == {"preserved": True, "range": "6–6 of 6"}


def test_rendered_pr_catalogue_row_supplies_the_inspected_number():
    result = _update_actions('''
let inspected;
const j=async(url,options)=>{
  if(url==='/api/v1/update/prs')return {items:[{number:22,title:'First'},{number:23,title:'Second'}]};
  if(url==='/api/v1/update/pr'){
    inspected=JSON.parse(options.body).number;
    return {number:inspected,title:'Inspected change'};
  }
  return data;
};
''', '''
await click('#up-pr-list');
const choices=$('#up-pr-choices');
const row=choices.innerHTML.match(/<button[^>]*aria-label="Details for PR #23"[^>]*>/)?.[0];
if(!row)throw Error('PR #23 detail button did not render');
const number=row.match(/data-pr-number="([0-9]+)"/)?.[1];
const controlsId=row.match(/aria-controls="([^"]+)"/)?.[1];
const button=prButton(Number(number));
if(!choices.innerHTML.includes('id="'+controlsId+'"'))throw Error('The controlled details row did not render');
const details=$('#'+controlsId);
let appended;
details.querySelector=selector=>selector==='.update-plugin-details-box'?{append(result){appended=result;}}:null;
button.setAttribute('aria-controls',controlsId);
choices.contains=element=>element===button&&choices.innerHTML.includes(row);
await choices.onclick({target:button});
return {inspected,expanded:button.getAttribute('aria-expanded'),resultMoved:appended===$('#up-pr-result')};
''', _payload(worker_reserved=False))
    assert result == {"inspected": 23, "expanded": "true", "resultMoved": True}


def test_plugin_check_failure_survives_navigation_and_clears_after_recovery():
    """Keep the last failure on return and replace it with the next check result."""
    result = _update_actions("""
let checks=0;
const j=async url=>{
  if(url==='/api/v1/command')return {ok:++checks>1};
  return checks>1?{...data,plugins:{example:{...data.plugins.example,
    update_check:{status:'current',last_success:100}}}}:data;
};
""", """
await click('#up-plugins');
const failed=$('#up-plugin-msg').innerHTML;
delete controls['#up-plugin-msg'];
await RENDER.update();
const returned=$('#up-plugin-msg').innerHTML;
await click('#up-plugins');
const recovered=$('#up-plugin-msg').innerHTML;
delete controls['#up-plugin-msg'];
await RENDER.update();
return {failed,returned,recovered,cleared:$('#up-plugin-msg').innerHTML==='',
  current:$('#up-plugin-panel').innerHTML.includes('Up to Date'),checks};
""", _payload(plugins={"example": {"source": "fixture"}}, worker_reserved=False,
              settings={"update_check": False}))
    assert "Last check failed" in result["failed"]
    assert result["returned"] == result["failed"]
    assert result["recovered"] == ""
    assert result["cleared"] and result["current"]
    assert result["checks"] == 2


def test_plugin_check_failure_clears_when_installed_plugins_change():
    """An inventory refresh leaves the warning only while it describes those plugins."""
    result = _update_actions("""
let version='1.0';
const j=async url=>{
  if(url==='/api/v1/command')return {ok:false};
  return {...data,plugins:{example:{...data.plugins.example,version}}};
};
""", """
await click('#up-plugins');
const failed=$('#up-plugin-msg').innerHTML;
await pollUpdateStatus(true);
const unchanged=$('#up-plugin-msg').innerHTML;
version='2.0';
await pollUpdateStatus(true);
return {failed,unchanged,cleared:$('#up-plugin-msg').innerHTML==='',
  refreshed:$('#up-plugin-panel').innerHTML.includes('2.0')};
""", _payload(plugins={"example": {"source": "fixture"}}, worker_reserved=False,
              settings={"update_check": False}), expose_poll=True)
    assert "Last check failed" in result["failed"]
    assert result["unchanged"] == result["failed"]
    assert result["cleared"] and result["refreshed"]


@pytest.mark.parametrize("ref_matches", [True, False])
def test_lxc_nightly_verification_matches_the_ref_on_a_shared_commit(ref_matches):
    result = _update_actions("""
const heading={}, close={}, note={}, actions={};
const dialog={isConnected:true,open:false,setAttribute(){},addEventListener(){},
  querySelector(selector){return {'h2':heading,'[data-install-close]':close,
    '[data-switch-note]':note,'.update-install-actions':actions}[selector];},
  showModal(){this.open=true;}};
const document={body:{append(){}},createElement:()=>dialog};
const window={addEventListener(){}};
let pending=JSON.stringify({channel:'nightly',revision:'a'.repeat(40),ref:'refs/heads/main',
  lxc:true,started:Date.now()});
const sessionStorage={getItem:()=>pending,removeItem(){pending=null;},setItem(_,item){pending=item;}};
const j=async()=>data;
""", """
await new Promise(resolve=>setImmediate(resolve));
return {heading:heading.innerHTML,detail:note.textContent,cleared:pending===null};
""", _payload(
        lxc_channel_switch=True, worker_reserved=False,
        build={"type": "development" if ref_matches else "release", "source_repository": "BlizzHacker/romarr",
               "source_ref": "refs/heads/main" if ref_matches else "refs/tags/v1.8.1", "source_revision": "a" * 40},
    ), timer="let clock=0;Date.now=()=>clock;const setTimeout=(fn,ms)=>{if(ms===2000){clock+=25*60*1000;queueMicrotask(fn);}};")
    assert result["cleared"]
    assert result["heading"] == ("ROMarr Is Running" if ref_matches else "Something Went Wrong")
    assert ("The selected build is running." in result["detail"]) is ref_matches


def test_advanced_channel_choice_is_restored_when_leaving_an_unmanaged_preview():
    result = _update_actions("""
let loads=0;
const j=async()=>++loads===1?data:{...data,build:{...data.build,type:'release',
  source_ref:'refs/tags/v1.8.1'}};
""", """
const save=$('#up-channel-save');
const initial=$('#page').innerHTML.includes('id="up-channel-save" hidden disabled');
await pollUpdateStatus(true);
return {initial,restored:!save.hidden&&!save.disabled,selection:$('#up-channel').value,
  hasNightly:$('#up-channel').innerHTML.includes('value="nightly"')};
""", _payload(
        worker_reserved=False, settings={"update_channel": "stable"},
        build={"type": "development", "source_repository": "BlizzHacker/romarr",
               "source_ref": "refs/pull/23/head", "source_revision": "a" * 40},
    ), expose_poll=True)
    assert result == {"initial": True, "restored": True, "selection": "stable", "hasNightly": True}


@pytest.mark.parametrize("worker,reserved,expected,detail", [
    ("git", True, "The update stopped. Check the self-update log.", ""),
    ("git-health", True, "The update stopped. Check the self-update log.", ""),
    ("lxc", True, "Update Failed", "The installation stopped. Check the system log for details."),
    ("lxc", False, "Update Failed", "The installation stopped. Check the system log for details."),
    ("restored", False, "Update Failed", "ROMarr has been restored to the previous build."),
    ("recovery", True, "Recovery Required",
     "ROMarr couldn’t recover after the update failed. Check the system log for details."),
])
def test_install_dialog_reports_terminal_worker_failure(worker, reserved, expected, detail):
    """A terminal worker failure is actionable even when recovery holds a reservation."""
    result = _update_actions("""
const heading={}, close={}, note={}, actions={};
const dialog={isConnected:true,open:false,setAttribute(){},addEventListener(){},
  querySelector(selector){return {'h2':heading,'[data-install-close]':close,
    '[data-switch-note]':note,'.update-install-actions':actions}[selector];},
  showModal(){this.open=true;}};
const document={body:{append(){}},createElement:()=>dialog};
const window={addEventListener(){}};
let pending=JSON.stringify({channel:'stable',version:'1.8.2',runId:data.test_run_id,started:Date.now()});
const sessionStorage={getItem:()=>pending,removeItem(){pending=null;},setItem(_,item){pending=item;}};
const j=async()=>data;
""", """
await new Promise(resolve=>setImmediate(resolve));
return {heading:heading.innerHTML,detail:note.textContent,closeVisible:close.hidden===false,cleared:pending===null};
""", _payload(
        worker_reserved=reserved,
        test_run_id="current" if worker.startswith("git") else None,
        lxc_channel_switch=not worker.startswith("git"),
        install={"kind": "git", "can_apply": True} if worker.startswith("git")
        else {"kind": "none", "method": "lxc", "can_apply": False},
        update_log={
            "git": "START: current; test\nSTATUS: CODE ROLLED BACK; RECOVERY REQUIRED",
            "git-health": "START: current; test\nERROR: post-restart health failed; RECOVERY REQUIRED",
        }.get(worker, ""),
        lxc_update_result="The LXC update stopped. Inspect the worker journal." if worker == "lxc" else detail,
    ))
    assert result == {
        "heading": expected, "detail": detail,
        "closeVisible": True, "cleared": True,
    }

def test_lxc_switch_stops_after_three_failed_starts_for_the_selected_channel():
    """A different channel remains available and the locked channel recovers after cooling down."""
    got = _update_actions("""
const checks=[];
let clock=0;
Date.now=()=>clock;
const j=async(url,options)=>{
  if(url.endsWith('/lxc/check')){
    checks.push(JSON.parse(options.body).channel);
    return {ok:false,error:'Unexpected response'};
  }
  return data;
};
""", """
const channel=$('#up-lxc-channel'),button=$('#up-lxc-check'),message=$('#up-lxc-retry-detail');
channel.value='nightly';
channel.onchange();
const states=[];
for(let attempt=0;attempt<4;attempt++){
  await click('#up-lxc-check');
  states.push({disabled:button.disabled,message:message.textContent});
}
channel.value='beta';
channel.onchange();
const other={disabled:button.disabled,message:message.textContent};
await click('#up-lxc-check');
channel.value='nightly';
channel.onchange();
const lockedAgain=button.disabled;
clock=30001;
const timer=cooldownTimers.pop();
if(!timer)throw Error('No switch recovery timer scheduled');
timer();
return {states,other,checks,lockedAgain,unlocked:!button.disabled};
""", _payload(lxc_channel_switch=True, worker_reserved=False),
        timer="const cooldownTimers=[];const setTimeout=(fn,delay)=>{if(delay===30000)cooldownTimers.push(fn);};")
    retry = {"disabled": False, "message": "Couldn’t switch channels. Click Switch Now to try again."}
    locked = {"disabled": True, "message": "Couldn’t switch channels. Try again in a moment."}
    assert got == {
        "states": [retry, retry, locked, locked],
        "other": {"disabled": False, "message": ""},
        "checks": ["nightly", "nightly", "nightly", "beta"],
        "lockedAgain": True,
        "unlocked": True,
    }


def test_lxc_switch_service_mismatch_explains_the_refusal_without_retry():
    """A service mismatch blocks further switches and shows the warning under the controls."""
    got = _update_actions("""
globalThis.confirm=()=>true;
let applies=0;
const j=async url=>{
  if(url.endsWith('/lxc/check'))return {ok:true,channel:'stable',tag:'v1.21.0',
    revision:'a'.repeat(40),receipt:'b'.repeat(32)};
  if(url.endsWith('/lxc/apply')){
    applies++;
    commandResponseStatus=409;
    return {ok:false,code:'lxc_service_mismatch',error:'This ROMarr instance can’t install updates. No update was started.'};
  }
  return data;
};
""", """
const channel=$('#up-lxc-channel'),button=$('#up-lxc-check');
channel.value='stable';
await click('#up-lxc-check');
const markup=$('#page').innerHTML;
return {applies,disabled:button.disabled,visible:!$('#up-lxc-retry-message').hidden,
  message:$('#up-lxc-retry-detail').textContent,
  icon:markup.includes('data-state="warning" aria-hidden="true">⚠</span><span id="up-lxc-retry-detail">')};
""", _payload(lxc_channel_switch=True, worker_reserved=False))
    assert got == {"applies": 1, "disabled": True, "visible": True, "icon": True,
                   "message": "This ROMarr instance can’t install updates. No update was started."}


@pytest.mark.parametrize("outcome", ["launched", "declined", "superseded"])
def test_git_install_keeps_its_target_across_navigation(outcome):
    """Keep the provisional target before acknowledgement and reconcile only that attempt."""
    result = _update_actions("""
let activePage='update',pageVersion=1,finish,stored=null;
const document={activeElement:null,body:{}};
const sessionStorage={getItem:()=>stored,removeItem(){stored=null;},setItem(_,item){stored=item;}};
const j=async url=>url==='/api/v1/command'?new Promise(resolve=>{finish=resolve;}):data;
""", """
const pending=click('#up-apply');
const provisional=JSON.parse(stored);
pageVersion++;
if(data.outcome==='superseded')
  stored=JSON.stringify({...provisional,attempt:'other',version:'1.8.3'});
finish(data.outcome==='declined'?{ok:false,error:'Update was declined'}
  :{ok:true,state:'launched',run_id:'worker'});
await pending;
const saved=JSON.parse(stored);
return {provisional:provisional.version,wasUnacknowledged:!!provisional.unacknowledged,
  savedVersion:saved?.version||null,runId:saved?.runId||null};
""", _payload(outcome=outcome, worker_reserved=False,
              latest_version="1.8.2", install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    expected_version = {"launched": "1.8.2", "declined": None, "superseded": "1.8.3"}[outcome]
    assert result == {"provisional": "1.8.2", "wasUnacknowledged": True,
                      "savedVersion": expected_version, "runId": "worker" if outcome == "launched" else None}


def test_install_verification_has_time_to_read_the_follow_up_receipt():
    """A build observed near the install deadline has a fresh verification window."""
    result = _update_actions("""
const heading={}, close={}, note={}, actions={};
const dialog={isConnected:true,open:false,setAttribute(){},addEventListener(){},
  querySelector(selector){return {'h2':heading,'[data-install-close]':close,
    '[data-switch-note]':note,'.update-install-actions':actions}[selector];},
  showModal(){this.open=true;}};
const document={body:{append(){}},createElement:()=>dialog};
const window={addEventListener(){}};
let now=Date.now(), requestId='', reloaded=false;
Date.now=()=>now;
let pending=JSON.stringify({channel:'stable',version:'1.8.2',runId:'worker',
  started:now-25*60*1000+1000});
const sessionStorage={getItem:()=>pending,removeItem(){pending=null;},setItem(_,item){pending=item;}};
const location={reload(){reloaded=true;}};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    requestId=JSON.parse(options.body).request_id;
    now+=2000;
    return {ok:true,state:'current'};
  }
  return {...data,check_status:{...data.check_status,last_success_request_id:requestId}};
};
""", """
const turn=()=>new Promise(resolve=>setImmediate(resolve));
await turn();
const saved=JSON.parse(pending);
const pastInstallDeadline=now-saved.started>25*60*1000;
const extended=saved.verificationDeadline>now;
timers.find(([,delay])=>delay===2000)?.[0]();
await turn();
return {pastInstallDeadline,extended,reloaded,cleared:pending===null};
""", _payload(running_version="1.8.2", worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "current", "channel": "stable", "in_progress": False}),
        timer="const timers=[];const setTimeout=(callback,delay)=>timers.push([callback,delay]);")
    assert result == {"pastInstallDeadline": True, "extended": True, "reloaded": True, "cleared": True}


def test_git_install_verifies_a_promotion_on_the_installed_channel():
    """A fresh Stable comparison finishes a Beta-to-Stable promotion."""
    result = _update_actions("""
const heading={}, close={}, note={}, actions={};
const dialog={isConnected:true,open:false,setAttribute(){},addEventListener(){},
  querySelector(selector){return {'h2':heading,'[data-install-close]':close,
    '[data-switch-note]':note,'.update-install-actions':actions}[selector];},
  showModal(){this.open=true;}};
const document={body:{append(){}},createElement:()=>dialog};
const window={addEventListener(){}};
let pending=JSON.stringify({channel:'beta',version:'1.8.2',runId:'promotion',
  started:Date.now(),requestId:'verified'});
const sessionStorage={getItem:()=>pending,removeItem(){pending=null;},setItem(_,item){pending=item;}};
let reloaded=false;
const location={reload(){reloaded=true;}};
const j=async()=>data;
""", """
await new Promise(resolve=>setImmediate(resolve));
return {reloaded,cleared:pending===null};
""", _payload(
        running_version="1.8.2", worker_reserved=False,
        install={"kind": "git", "can_apply": True},
        settings={"update_channel": "stable", "update_channel_managed": True},
        check_status={"state": "current", "channel": "stable",
                      "last_success_request_id": "verified", "in_progress": False},
    ))
    assert result == {"reloaded": True, "cleared": True}


def test_lxc_retry_ignores_a_rollback_message_from_the_previous_attempt():
    """A reload before the launch reply keeps waiting for the selected attempt."""
    result = _update_actions("""
const heading={}, close={}, note={}, actions={};
const dialog={isConnected:true,open:false,setAttribute(){},addEventListener(){},
  querySelector(selector){return {'h2':heading,'[data-switch-note]':note,
    '[data-install-close]':close,'.update-install-actions':actions}[selector];},
  showModal(){this.open=true;}};
const document={body:{append(){}},createElement:()=>dialog};
const window={addEventListener(){}};
const attempt='b'.repeat(32);
let pending=JSON.stringify({channel:'nightly',revision:'c'.repeat(40),lxc:true,attempt,
  started:Date.now(),unacknowledged:Date.now()});
const sessionStorage={getItem:()=>pending,removeItem(){pending=null;},setItem(_,item){pending=item;}};
let matching=false;
const j=async()=>({...data,lxc_update_attempt:matching?attempt:'a'.repeat(32)});
""", """
const turn=()=>new Promise(resolve=>setImmediate(resolve));
await turn();
const waiting=!!pending&&heading.innerHTML.includes('Installing');
matching=true;
timers.find(([,delay])=>delay===2000)?.[0]();
await turn();
return {waiting,heading:heading.innerHTML,detail:note.textContent,cleared:pending===null};
""", _payload(
        worker_reserved=False, lxc_channel_switch=True,
        lxc_update_result="ROMarr has been restored to the previous build.",
    ), timer="const timers=[];const setTimeout=(callback,delay)=>timers.push([callback,delay]);")
    assert result == {
        "waiting": True, "heading": "Update Failed",
        "detail": "ROMarr has been restored to the previous build.", "cleared": True,
    }


def test_moonlight_pin_refresh_stays_with_its_status_view():
    """A successful PIN submission may refresh only its originating Status view."""
    start = ui.JS.index("const wireMoonlight=")
    stop = ui.JS.index("\n};\n", start) + 4
    setup = """
const controls={'#ml-send':{},'#ml-pin':{value:'1234'},'#ml-msg':{}};
const $=selector=>controls[selector];
let refreshes=0, current=true, delayed;
const RENDER={status:()=>refreshes++};
const j=async()=>({ok:true});
const setTimeout=callback=>{delayed=callback;};
"""
    exercise = """
(async()=>{
  wireMoonlight(()=>current);
  await controls['#ml-send'].onclick();
  delayed();
  await controls['#ml-send'].onclick();
  current=false;
  delayed();
  console.log(JSON.stringify(refreshes));
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    assert json.loads(_node(setup + ui.JS[start:stop] + exercise, {})) == 1


@pytest.mark.parametrize("outcome", ["success", "error", "rejected"])
def test_status_restore_does_not_write_after_navigation(outcome):
    """Only a successful restore schedules a reload after leaving Status."""
    source = ui.JS
    start = source.index("$('#bk-file').onchange=async")
    end = source.index("  for(const select", start)
    setup = """
const data=JSON.parse(process.argv[2]);
const field={value:'backup.json',files:[{name:'backup.json',text:async()=>'{}'}]};
let complete, failure, active=true, reloads=0;
const $=()=>field, current=()=>active, confirm=()=>true;
const messages=[];
const msg=(...details)=>{messages.push(details);};
const j=()=>new Promise((resolve,reject)=>{complete=resolve;failure=reject;});
const location={reload:()=>reloads++};
const setTimeout=callback=>callback();
"""
    exercise = """
(async()=>{
  const pending=field.onchange({target:field});
  await Promise.resolve();
  active=false;
  if(data.outcome==='rejected')failure(new Error('request failed'));
  else complete(data.outcome==='success'?{ok:true}:{error:'restore failed'});
  await pending;
  console.log(JSON.stringify({messages,reloads,input:field.value}));
})().catch(error=>{console.error(String(error));process.exitCode=1;});
"""
    result = json.loads(_node(setup + source[start:end] + exercise, {"outcome": outcome}))
    assert result == {
        "messages": [[True, "Restoring settings…"]],
        "reloads": int(outcome == "success"),
        "input": "",
    }


def test_status_nightly_label_prefers_the_checked_installed_date():
    """Use the Update date formatter, with provenance and revision fallbacks."""
    date_helpers = ui.JS[ui.JS.index("const _parseUtc="):ui.JS.index("let PLATFORMS=")]
    result = json.loads(_node(date_helpers + _helpers() + """
const official={type:'development',source_ref:'refs/heads/main',
  source_repository:'BlizzHacker/romarr',source_revision:'a'.repeat(40)};
const checked={installed_build_date:'2026-12-01'};
const committed={...official,source_committed_at:'2026-12-02'};
console.log(JSON.stringify({
  checked:statusVersionLabel(committed,'0.0.0+unknown','nightly',checked),
  committed:statusVersionLabel(committed,'0.0.0+unknown','nightly',{}),
  revision:statusVersionLabel(official,'0.0.0+unknown','nightly',{}),
  expectedChecked:'Nightly · '+publicationBuildDate('2026-12-01').label,
  expectedCommitted:'Nightly · '+publicationBuildDate('2026-12-02').label
}));
""", {}))
    assert result["expectedChecked"] != result["expectedCommitted"]
    assert result["checked"] == result["expectedChecked"]
    assert result["committed"] == result["expectedCommitted"]
    assert result["revision"] == "Nightly · aaaaaaaa"
