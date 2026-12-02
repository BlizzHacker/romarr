"""Rendered System Update and cross-page state regressions for Part 4.

The Node fixture executes the shipped renderer with a small DOM stub. It does
not claim screenshot, layout, browser-engine, Docker or live-service coverage.
"""
import json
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
const root={innerHTML:''}, controls={};
const RENDER={};
const j=async()=>data;
let updateResponseStatus=200;
let commandResponseStatus=200;
// Mock only the Update page's known endpoints without using Node's network fetch.
const fetch=async(url,options)=>{
  if(!['/api/v1/update','/api/v1/command','/api/v1/config','/api/v1/update/pr',
    '/api/v1/update/pr/apply','/api/v1/update/pr/restore','/api/v1/update/prs',
    '/api/v1/update/lxc/check','/api/v1/update/lxc/apply'].includes(url)
      &&!url.startsWith('/api/v1/update/releases?channel=')){
    throw Error('Unexpected fetch: '+url);
  }
  const body=await j(url,options);
  const status=url==='/api/v1/update'?updateResponseStatus:commandResponseStatus;
  return {ok:status>=200&&status<300,status,json:async()=>body};
};
const setTimeout=()=>{};
const controlOwners={
    '#up-check':'#up-update-actions','#up-apply':'#up-update-actions',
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
      textContent:'',onclick:null,disabled:/\sdisabled(?:\s|=|$)/.test(tag),value:'',
      replaceChildren(){this.innerHTML='';},
      focus(){if(typeof document!=='undefined')document.activeElement=this;}
    };
  }
  return controls[selector];
};
const toast=()=>{},go=()=>{},confirm=()=>false;
"""


def _update(payload: dict, *, status: int = 200) -> dict:
    """Execute the real Update renderer, including its conditional controls."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    date_helpers = ui.JS[ui.JS.index("const _parseUtc="):ui.JS.index("let PLATFORMS=")]
    script = (_BASE + date_helpers + _helpers() + ui.JS[start:stop]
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


@pytest.mark.parametrize("state,label", [
    ("current", "Up to date"), ("never_checked", "Update check pending"),
    ("unknown", "Update status unverified"), ("error", "Update check failed"),
])
def test_update_page_renders_each_nonavailable_verdict(state, label):
    """A false Boolean alone must never mean a successful current check."""
    html = _update(_payload(check_status={"state": state}))["html"]
    assert 'id="update-heading">' + label + "</h2>" in html
    assert "<span>Last known release</span>" in html or state == "current"


def test_update_page_available_uses_positive_check_not_legacy_boolean():
    """A validated available state drives the tile, not a cached Boolean."""
    html = _update(_payload(check_status={"state": "available"},
                            update_available=False))["html"]
    assert 'id="update-heading">Update available</h2>' in html
    assert "<span>Latest on GitHub</span>" in html


@pytest.mark.parametrize("status", [401, 503])
def test_update_page_rejects_http_error_even_with_available_status_body(status):
    payload = _payload(
        check_status={"state": "available", "last_success_id": "checked"},
        install={"kind": "git", "can_apply": True},
    )
    assert 'id="up-apply"' in _update(payload, status=200)["html"]
    result = _update(payload, status=status)
    assert "Could not read update status." in result["html"]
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
    """Keep the original Update now action for capable Git installations."""
    html = _update(_payload(
        check_status={"state": "available", "channel": "stable", "last_success_id": "checked"},
        install={"kind": "git", "can_apply": True},
        settings={"auto_update": True, "auto_update_effective": True},
    ))["html"]
    assert "Automatic Stable updates are enabled. Installation requires an active ROMarr systemd service." in html
    assert 'id="up-apply"' in html


@pytest.mark.parametrize("channel,candidate", [("stable", "1.8.2"), ("nightly", "b" * 40)])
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
        settings={"update_channel": channel},
        check_status={"state": "available", "channel": channel,
                      "running_revision": "a" * 40, "latest_revision": candidate,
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
    assert 'id="update-heading">Update status unverified</h2>' in html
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
    assert "&lt;img src=x&gt;" in html and "<img src=x>" not in html
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "ROM Hub plugins" in html and "Last self-update log" in html
    assert 'id="up-plugins"' in html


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


def test_stats_and_status_use_same_verified_build_presentation():
    """Cross-page UI should share one escaped build-identity presenter."""
    source = ui.JS
    assert "buildIdentityLine(h.build)" in source
    assert "const known=hasUpdateBuildIdentity(build)" in source
    assert "if(!hasUpdateBuildIdentity(build))" in source
    assert "up.running_version===s.version?up.build:null" in source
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
const buildIdentityLine=()=>'',ggrequestzCard=()=>'';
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
    script = setup + ui.JS[start:stop] + exercise
    assert json.loads(_node(script, {"phase": phase}))["ok"]


def test_nightly_update_page_shows_verified_revisions_without_stable_tag_fallback():
    """An official Nightly displays commit revisions instead of the stable tag."""
    running, latest = "a" * 40, "b" * 40
    html = _update(_payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "available", "channel": "nightly",
                      "running_revision": running, "latest_revision": latest},
        settings={"update_channel": "nightly", "auto_update": True,
                  "auto_update_effective": False},
    ))["html"]
    assert "Nightly · aaaaaaaa" in html
    assert "Latest Nightly revision" in html
    assert "<strong>bbbbbbbb</strong>" in html
    assert "A newer official Nightly revision was verified" in html
    assert "<strong>1.8.1</strong>" not in html
    assert 'id="up-apply"' not in html


def test_nightly_missing_metadata_does_not_make_release_current():
    """A failed or untrusted Nightly check remains visibly inconclusive."""
    html = _update(_payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "unknown", "channel": "nightly",
                      "reason": "nightly_build_unverified"},
        settings={"update_channel": "nightly", "auto_update": False},
    ))["html"]
    assert "Could not verify Nightly availability" in html
    assert 'id="update-heading">Update status unverified</h2>' in html
    assert "<strong>1.8.1</strong>" not in html


def test_installed_channel_is_shown_and_other_releases_can_be_browsed():
    """Keep browsing available without making it a way to change the installed channel."""
    html = _update(_payload(
        running_version="1.20.0",
        settings={"update_channel": "stable", "update_channel_managed": True},
    ))["html"]
    assert "Update checks follow the installed build: <strong>Stable</strong>" in html
    assert 'id="up-channel-save" hidden disabled' in html
    assert 'id="up-releases"' in html


@pytest.mark.parametrize("build_type", ["release", "development"])
def test_update_page_matching_nightly_revision_keeps_installed_identity(build_type):
    """Equal verified revisions show current and retain release build identity."""
    revision = "a" * 40
    path = "refs/tags/v1.8.1" if build_type == "release" else "refs/heads/main"
    html = _update(_payload(
        build={"type": build_type, "source_ref": path, "source_revision": revision,
               "source_repository": "BlizzHacker/romarr"},
        check_status={"state": "current", "channel": "nightly",
                      "running_revision": revision, "latest_revision": revision},
        settings={"update_channel": "nightly"},
        install={"kind": "git", "can_apply": True},
    ))["html"]
    assert 'id="update-heading">Up to date</h2>' in html
    assert 'id="up-apply"' not in html
    assert "<span>Latest Nightly revision</span><strong>aaaaaaaa</strong>" in html
    installed = "1.8.1" if build_type == "release" else "Nightly · aaaaaaaa"
    assert f"<span>Installed version</span><strong>{installed}</strong>" in html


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
    source = setup + _helpers() + ui.JS[start:stop] + exercise
    before, after_failure, message, after_success = json.loads(_node(source, _payload(
        install={"kind": "git", "can_apply": True},
        check_status={"state": "available", "last_success_id": "checked"}, failure=failure,
    )))
    assert before and after_success
    assert not after_failure
    assert "Check request failed" in message


def _update_actions(setup: str, exercise: str, payload: dict, *, timer=None, expose_poll=False) -> dict:
    """Drive renderer event handlers with explicit API and timer fixtures."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    fixture = _BASE.replace("const j=async()=>data;", setup).replace(
        "confirm=()=>false", "confirm=(...args)=>globalThis.previewConfirm?.(...args)??true")
    if timer:
        fixture = fixture.replace("const setTimeout=()=>{};", timer)
    date_helpers = ui.JS[ui.JS.index("const _parseUtc="):ui.JS.index("let PLATFORMS=")]
    renderer = ui.JS[start:stop]
    if expose_poll:
        anchor = "  function bindCheck(){"
        assert renderer.count(anchor) == 1
        renderer = renderer.replace(anchor, "  globalThis.pollUpdateStatus=poll;\n" + anchor)
    script = fixture + date_helpers + _helpers() + renderer + """
(async()=>{
  const click=selector=>{
    const button=$(selector);
    return button.onclick({target:button,currentTarget:button});
  };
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
                      "afterFailure": False, "retry": True, "afterPoll": fresh}


@pytest.mark.parametrize("action", ["#up-status-retry", "#up-check"])
def test_update_actions_keep_keyboard_focus_when_polling_rerenders(action):
    result = _update_actions("""
const document={activeElement:null};
const j=async()=>data;
""", """
const retry=$(data.action);
let oldFocused=0,newFocused=0;
retry.focus=()=>{oldFocused++;};
document.activeElement=retry;
const actions=$('#up-update-actions');
let markup=actions.innerHTML;
Object.defineProperty(actions,'innerHTML',{
  get:()=>markup,
  set:value=>{
    markup=value;
    controls[data.action]={...retry,focus(){newFocused++;}};
  },
});
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
return {oldFocused,newFocused,replaced:$(data.action)!==retry};
""", _payload(action=action, plugin_update_pending=True, worker_reserved=False),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"oldFocused": 0, "newFocused": 1, "replaced": True}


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
$('#up-pr-number').value='22';
await click('#up-pr-inspect');
const enabled=!$('#up-pr-apply').disabled;
await click('#up-check');
const disabled=$('#up-pr-apply').disabled;
$('#up-pr-apply').disabled=false;
await click('#up-pr-apply');
return {enabled,disabled,submissions,visible:$('#up-pr-result').innerHTML.includes('#22 Test')};
""", _payload(install={"kind": "git", "can_apply": True}))
    assert result == {"enabled": True, "disabled": True, "submissions": 0, "visible": True}


@pytest.mark.parametrize("lost", [False, True])
def test_preview_launch_preserves_a_newer_inspection(lost):
    result = _update_actions("""
let finishLaunch,rejectLaunch,guardChanged=false;
const j=async(url,options)=>{
  if(url==='/api/v1/update/pr'){
    const {number}=JSON.parse(options.body);
    return {number,title:'Review '+number,checks_passed:true};
  }
  if(url==='/api/v1/update/pr/apply')return new Promise((resolve,reject)=>{
    finishLaunch=resolve;
    rejectLaunch=reject;
  });
  return {...data,preview_request_guard:guardChanged?'b'.repeat(32):data.preview_request_guard,
    preview_request_pending:false,worker_reserved:false};
};
""", """
$('#up-pr-number').value='22';
await click('#up-pr-inspect');
const launching=click('#up-pr-apply');
while(!finishLaunch)await Promise.resolve();
$('#up-pr-number').value='23';
await click('#up-pr-inspect');
if(data.lost){
  guardChanged=true;
  rejectLaunch(Error('Reply lost'));
}else{
  finishLaunch({ok:true,run_id:'older-preview'});
}
await launching;
return {details:$('#up-pr-result').innerHTML};
""", _payload(lost=lost, install={"kind": "git", "can_apply": True}))
    assert "#23 Review 23" in result["details"]


def test_plugin_command_displays_no_updates_found():
    """Display a verified no-change refresh as a successful result."""
    result = _update_actions("""
const document={activeElement:null};
const j=async url=>url==='/api/v1/command'
  ?{ok:true,updated:[],unchanged:['example'],message:'No plugin updates found.'}:data;
""", """
await click('#up-plugins');
return {message:$('#up-plugin-msg').innerHTML};
""", _payload(plugins={"example": {"source": "test"}}))
    assert "No plugin updates found." in result["message"]
    assert "update-action-error" not in result["message"]


def test_plugin_command_displays_explicit_failure_message():
    result = _update_actions("""
const document={activeElement:null};
const j=async url=>url==='/api/v1/command'?{ok:false,error:'Plugin service unavailable'}:data;
""", """
await click('#up-plugins');
return {message:$('#up-plugin-msg').innerHTML};
""", _payload(plugins={"Example": {"source": "test"}}))
    assert "Plugin service unavailable" in result["message"]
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
return {selected:$('#up-channel').value,message:$('#up-advanced-message').innerHTML};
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
    assert ">Beta</td>" in result["summary"]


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
return {aborted:signal.aborted,reads,checkDisabled:$('#up-update-actions').innerHTML.includes('id="up-check" disabled'),
  applyVisible:!!apply,applyDisabled:apply?.disabled,retry:!!$('#up-status-retry'),
  message:$('#up-msg').innerHTML};
""", _payload(action=action, install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    assert result["aborted"] and "The update request timed out." in result["message"]
    assert result["reads"] == 2 and result["checkDisabled"]
    assert not result["applyVisible"] and result["retry"]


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
return {blocked:$('#up-channel-save').disabled,message:$('#up-msg').innerHTML};
""", _payload(install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}, worker_reserved=False),
        expose_poll=True)
    assert result["blocked"]
    assert "Updater launched" in result["message"]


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
$('#up-pr-number').value='357';
const pending=click('#up-pr-inspect');
if(!deadline)return {enabled:false,message:''};
deadline();
await pending;
return {enabled:!$('#up-pr-inspect').disabled,message:$('#up-pr-inspection-message').innerHTML};
""", _payload())
    assert result["enabled"]
    assert "The update request timed out." in result["message"]


def test_plugin_completion_cannot_supersede_a_manual_check():
    """A plugin refresh waits for the manual check's authoritative status."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finishPlugin,finishCheck,reads=0;
const verified={...data,check_status:{state:'available',channel:'stable',last_success_channel:'stable',last_success_id:'new'}};
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='PluginUpdate')return new Promise(resolve=>{finishPlugin=resolve;});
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
              check_status={"state": "current", "channel": "stable"}))
    assert result["readsBeforeCheckCompletes"] == 2
    assert result["reads"] == 3 and result["applyVisible"]
    assert "Update check complete" in result["message"]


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
const actions=$('#up-update-actions').innerHTML;
return {checkDisabled:actions.includes('id="up-check" disabled'),
  retry:!!$('#up-status-retry'),apply:!!$('#up-apply'),pollQueued:timers.length>0};
""", _payload(check_status={"state": "current"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"checkDisabled": True, "retry": True, "apply": False, "pollQueued": True}


@pytest.mark.parametrize("receipt", [None, "", "   "])
def test_manual_update_requires_a_check_receipt(receipt):
    """An available release without a receipt cannot expose Update now."""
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
    assert result == {"reads": 2, "writes": 1, "retry": receipt != "this-check",
                      "apply": receipt == "this-check", "generated": True}


@pytest.mark.parametrize("busy", [False, True])
def test_manual_check_keyboard_focus_follows_the_enabled_action(busy):
    """Restore keyboard focus to Check now or the available Refresh status."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0;
const j=async url=>{
  if(url==='/api/v1/command')return data.busy?{ok:false,busy:true}:{ok:true,state:'current'};
  if(++reads===1)return data;
  return {...data,check_status:{...data.check_status,in_progress:data.busy}};
};
""", """
const actions=$('#up-update-actions');
let markup=actions.innerHTML,focused='';
Object.defineProperty(actions,'innerHTML',{get:()=>markup,set:value=>{
  markup=value;
  document.activeElement=document.body;
  for(const id of ['#up-check','#up-status-retry']){
    delete controls[id];
    const next=$(id);
    if(next){
      next.disabled=value.includes('id="'+id.slice(1)+'" disabled');
      next.focus=()=>{focused=id;document.activeElement=next;};
    }
  }
}});
document.activeElement=$('#up-check');
await click('#up-check');
return {focused};
""", _payload(busy=busy, check_status={"state": "current"}))
    assert result["focused"] == ("#up-status-retry" if busy else "#up-check")


def test_stale_manual_status_cannot_unlock_an_unverified_plugin_batch():
    """An idle snapshot taken before the batch outcome cannot enable a retry."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finishCheck,failPlugin,reads=0,writes=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='PluginUpdate'){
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
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {blocked,retry,unlocked:!$('#up-plugins').disabled,writes,reads};
""", _payload(plugin_update_pending=False, worker_reserved=False,
              plugins={"Example":{"source":"fixture"}}, check_status={"state":"current"}))
    assert result == {"blocked": True, "retry": True, "unlocked": True,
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
    assert "Update check complete" in result["message"]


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
  $('#up-pr-number').value='22';
  await click('#up-pr-inspect');
  $('#up-pr-ack').value='APPLY PR #22';
}
const previewAction=data.preview?'#up-pr-restore':'#up-pr-apply';
const blocked=[$('#up-channel-save').disabled,$(previewAction).disabled];
await click('#up-channel-save');
await click(previewAction);
checkActive=false;
await click('#up-status-retry');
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
$('#up-pr-number').value='22';
await click('#up-pr-inspect');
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
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
const blockedWithDifferentReceipt=$('#up-channel-save').disabled;
receipt=requestId;
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {blockedWithIdleWorker,blockedWithDifferentReceipt,
  unlocked:!$('#up-channel-save').disabled,hasId:/^[0-9a-f]{32}$/.test(requestId),
  accounted:$('#up-advanced-message').innerHTML.includes('received the previous preview request')};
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
  notice:$('#up-update-heading').innerHTML};
""", _payload(install={"kind": "git", "can_apply": True},
              worker_reserved=True,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}))
    assert result["writes"] == 0 and result["restoreDisabled"]
    assert "An updater is running or needs recovery." in result["notice"]


@pytest.mark.parametrize("saved,action", [("stable", "Save and check"), ("nightly", "Check now")])
def test_browse_nightly_guides_the_user_based_on_the_saved_channel(saved, action):
    result = _update_actions("const j=async()=>data;", """
$('#up-channel').value='nightly';
await click('#up-releases');
return {message:$('#up-release-message').innerHTML};
""", _payload(settings={"update_channel": saved}))
    assert action in result["message"]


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
    assert result["reads"] == 4 and result["retry"]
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
  message:$('#up-plugin-msg').innerHTML};
""", _payload(plugins={"Example": {"source": "test"}}))
    assert result["inventory"] == "" and result["persistentRegion"] and not result["hasButton"]
    assert "No ROM Hub plugins are installed." in result["settings"]
    assert "Failed: Example" in result["message"]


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
  message:$('#up-advanced-message').innerHTML};
""", _payload(put_ok=put_ok, settings={"update_channel": "stable"}))
    assert result["checks"] == int(put_ok)
    assert (">Beta</td>" if put_ok else ">Stable</td>") in result["summary"]
    assert ("Channel saved. Check offline" if put_ok else "Save rejected") in result["message"]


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
return {checks,message:$('#up-advanced-message').innerHTML};
""", _payload(busy_checks=busy_checks, settings={"update_channel": "stable"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result["checks"] == busy_checks + 1
    assert "Beta checked" in result["message"]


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
await click('#up-status-retry');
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
    assert "Last successful check" in html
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
    assert ("Refresh status" in result["afterLoss"]) == (worker_status != "idle")
    assert result["afterCheck"] == (worker_status == "idle")


def test_stale_nightly_comparison_cannot_override_installed_build_identity():
    html = _update(_payload(
        running_version="0.0.0+unknown", settings={"update_channel": "nightly"},
        build={"type": "development", "source_ref": "refs/heads/main",
               "source_revision": "b" * 40, "source_repository": "BlizzHacker/romarr"},
        check_status={"state": "unknown", "reason": "nightly_build_changed",
                      "running_revision": "a" * 40},
    ))["html"]
    assert "Installed version</span><strong>Nightly · bbbbbbbb" in html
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
    assert 'id="update-heading">Update status unverified</h2>' in html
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
  retry:!!$('#up-status-retry'),message:$('#up-advanced-message').innerHTML};
""", _payload(settings={"update_channel":"stable"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result["budget"] == 14000 and result["reads"] == 2
    assert result["saveEnabled"] and result["retry"]
    assert "Refresh status" in result["message"]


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
const message=$('#up-advanced-message').innerHTML;
if(retry)await click('#up-preview-retry');
return {retry,aborted:signal.aborted,attempts,message,unlocked:!$('#up-channel-save').disabled};
""", _payload(install={"kind": "git", "can_apply": True},
              same_guard=same_guard, preview_request_guard="a" * 32,
              worker_reserved=False, preview_request_pending=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}))
    assert result["aborted"] and result["retry"] is same_guard
    assert result["unlocked"] is (not same_guard)
    assert "could not be verified" in result["message"]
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
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {batchTimeout,blocked,message,writes,unlocked:!$('#up-plugins').disabled};
""", _payload(plugins={"Example":{"source":"fixture"}},plugin_update_pending=False))
    assert result["batchTimeout"] == 300000
    assert result["blocked"] and result["unlocked"] and result["writes"] == 1
    assert "outcome could not be verified" in result["message"]


def test_check_now_takes_focus_when_refresh_status_disappears():
    """Keep keyboard focus in the update actions after the worker becomes idle."""
    result = _update_actions("""
const document={activeElement:null};
let reads=0;
const j=async()=>({...data,plugin_update_pending:++reads===1});
""", """
document.activeElement=$('#up-status-retry');
const panel=$('#up-update-actions'), previous=$('#up-check');
let markup=panel.innerHTML, focused=0;
previous.focus=()=>{throw Error('Focus sent to detached Check now button');};
Object.defineProperty(panel,'innerHTML',{get:()=>markup,set:value=>{
  markup=value;
  document.activeElement=null;
  delete controls['#up-check'];
  delete controls['#up-status-retry'];
  const replacement=$('#up-check');
  replacement.focus=()=>{focused++;document.activeElement=replacement;};
}});
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
return {focused,retry:!!$('#up-status-retry'),
  replacementFocused:document.activeElement===$('#up-check')&&$('#up-check')!==previous};
""", _payload(worker_reserved=False),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert result == {"focused": 1, "retry": False, "replacementFocused": True}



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
  return {...data,plugins:{Example:{source:'fixture',commit:'b'.repeat(40)}}};
};
""", """
await click('#up-plugins');
const note=$('#up-plugin-inventory-note');
const warning=note.textContent;
const oldInventory=$('#up-plugin-panel').innerHTML??$('#page').innerHTML;
const retry=!!$('#up-status-retry');
const blocked=$('#up-plugins').disabled;
failInventory=false;
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {warning,oldInventory,retry,blocked,enabled:!$('#up-plugins').disabled,
  cleared:note.hidden,writes,message:$('#up-plugin-msg').innerHTML,inventory:$('#up-plugin-panel').innerHTML};
""", _payload(plugins={"Example":{"source":"fixture","commit":"a"*40}},
              plugin_update_pending=False, replyLost=reply_lost))
    assert result["warning"] == "Installed plugin revisions could not be refreshed. Use Refresh status."
    assert result["retry"] and result["cleared"] and result["writes"] == 1
    assert result["blocked"] and result["enabled"]
    assert "aaaaaaaa" in result["oldInventory"] and "bbbbbbbb" in result["inventory"]
    expected = "outcome could not be verified" if reply_lost else "Plugin updated"
    assert expected in result["message"]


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
    assert 'id="up-status-retry"' in html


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
    """A late catalogue response owns only the Browse releases status region."""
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
const message=data.action==='#up-check'?'#up-msg':'#up-advanced-message';
await click(data.action);
const during={heading:$('#up-update-heading').innerHTML,apply:!!$('#up-apply'),
  checkDisabled:$('#up-update-actions').innerHTML.includes('id="up-check" disabled'),
  scheduled:timers.length>0,message:$(message).innerHTML};
timers.shift()?.();
await new Promise(resolve=>setImmediate(resolve));
return {during,applyAfterPoll:!!$('#up-apply'),reads,message:$(message).innerHTML};
""", _payload(action=action, receiptMatches=receipt_matches,
              channel="stable" if action == "#up-check" else "beta",
              install={"kind": "git", "can_apply": True}, worker_reserved=False,
              check_status={"state": "available", "channel": "stable", "last_success_id": "old"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert "Checking for updates" in result["during"]["heading"]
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
    assert '<td>External</td>' in html and 'id="up-apply"' not in html
    assert ('Update method<span class="update-package-mobile">'
            'Install updates using your original setup. In-app updates require Git and systemd tools.'
            '</span></th><td>External</td>') in html
    compact_css = ui.CSS.split("@container (max-width:34rem){", 1)[1].split(
        ".update-settings thead th:first-child", 1)[0]
    assert ".update-package-mobile,.update-pause-mobile{display:block" in compact_css


def test_compact_git_update_method_keeps_the_service_prerequisite():
    """An eligible Git installation still explains the service prerequisite on mobile."""
    html = _update(_payload(install={"kind": "git", "can_apply": True}))["html"]
    assert ('Update method<span class="update-package-mobile">'
            'Select Update now when an update is available. The ROMarr systemd service must be active.'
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
$('#up-pr-number').value='22';
await click('#up-pr-inspect');
$('#up-pr-ack').value='APPLY PR #22';
await click('#up-pr-apply');
$('#up-pr-number').value='23';
await click('#up-pr-inspect');
await click('#up-preview-retry');
const declined=attempts.length;
acceptRetry=true;
await click('#up-preview-retry');
return {declined,prompts,attempts,visible:$('#up-pr-result').innerHTML.includes('#23 Review 23')};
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
    if(JSON.parse(options.body).name==='PluginUpdate')return new Promise(resolve=>{resolveBatch=resolve;});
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
  result:$('#up-plugin-msg').innerHTML,retry:!!$('#up-status-retry'),statusReads};
""", _payload(plugins={"Example":{"source":"fixture","commit":"a"*40}},plugin_update_pending=False))
    assert result["statusReads"] >= 3 and result["retry"]
    assert "could not be refreshed" in result["warning"]
    assert "Plugin updated" in result["result"]


def test_status_retry_coalesces_clicks_while_a_read_is_pending():
    """Repeated clicks share the one outstanding status read."""
    result = _update_actions("""
let reads=0, resolvePending;
const j=async()=>{
  if(++reads===1)return data;
  return new Promise(resolve=>{resolvePending=resolve;});
};
""", """
click('#up-status-retry');
click('#up-status-retry');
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
    if(command.name==='PluginUpdate'){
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
const before=$('#up-plugin-msg').innerHTML;
failInventory=false;
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {release:$('#up-msg').innerHTML,warning,before,after:$('#up-plugin-msg').innerHTML,hideWarning:note.hidden};
""", _payload(worker_reserved=False, plugin_update_pending=False,
              plugins={"Example": {"source":"fixture","commit":"a"*40}}),
        timer="let now=Date.now();Date.now=()=>now;const timers=[];const setTimeout=cb=>timers.push(cb);")
    assert "Update check complete" in result["release"]
    assert "Plugin status is still unverified" in result["warning"]
    assert "Failed: Example" in result["before"]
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
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {puts,commands,retry,channel:$('#up-channel').value,
    notice:$('#up-advanced-message').innerHTML};
""", _payload(persisted=persisted, worker_reserved=False,
              settings={"update_channel":"stable","update_check":False}))
    assert result["puts"] == 1 and result["retry"]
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
return {puts,commands,reads,notice:$('#up-advanced-message').innerHTML};
""", _payload(persisted=persisted, worker_reserved=False,
              settings={"update_channel": "stable", "update_check": False}))
    assert result["puts"] == 1
    assert result["commands"] == (1 if persisted == "beta" else 0)
    assert result["reads"] == (3 if persisted == "beta" else 2)
    assert ("Beta checked" if persisted == "beta" else "Save reply lost") in result["notice"]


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
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
const markup=$('#up-update-actions').innerHTML;
return {retry,commands,checkEnabled:markup.includes('id="up-check">'),
  applyEnabled:markup.includes('id="up-apply">'),saveDisabled:$('#up-channel-save').disabled};
""", _payload(install={"kind":"git","can_apply":True},
              check_status={"state":"available","last_success_id":"old"}))
    assert result == {"retry":True,"commands":1,"checkEnabled":True,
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
$('#up-pr-number').value='22';
await click('#up-pr-inspect');
const unavailable=$('#up-pr-result').innerHTML.includes('In-app application is unavailable');
await click('#up-pr-restore');
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
const notice=$('#up-pr-inspection-message').innerHTML;
await click('#up-pr-inspect');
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
$('#up-pr-number').value='22';
const pending=click('#up-pr-inspect');
await click('#up-pr-restore');
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
finishInspection();
await pending;
const result=$('#up-pr-result').innerHTML, notice=$('#up-pr-inspection-message').innerHTML;
await click('#up-pr-inspect');
return {result,notice,inspections,apply:!!$('#up-pr-apply')};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              preview={"number": 11, "head": "b"*40, "backup_id": "backup"}))
    assert result["result"] == "" and "Inspect the PR again" in result["notice"]
    assert result["inspections"] == 2 and result["apply"]


def test_changing_pr_number_allows_inspection_before_the_old_reply():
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
const number=$('#up-pr-number'), button=$('#up-pr-inspect');
number.value='22';
const old=click('#up-pr-inspect');
number.value='23';
number.oninput();
const enabled=!button.disabled;
const current=click('#up-pr-inspect');
finish[22]();
await old;
const held=button.disabled, stale=$('#up-pr-result').innerHTML;
finish[23]?.();
await current;
return {enabled,held,stale,current:$('#up-pr-result').innerHTML.includes('PR 23'),ready:!button.disabled};
""", _payload(worker_reserved=False))
    assert result == {"enabled": True, "held": True, "stale": "", "current": True, "ready": True}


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
$('#up-pr-number').value='22';
const inspecting=click('#up-pr-inspect');
$('#up-channel').value='beta';
await click('#up-channel-save');
rejectInspection(Error('Inspection failed'));
await inspecting;
return {channel:$('#up-advanced-message').innerHTML,
  inspection:$('#up-pr-inspection-message').innerHTML};
""", _payload(worker_reserved=False))
    assert "Beta check completed" in result["channel"]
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
    """A superseded Save and check must not replace the newer check receipt."""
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
    """Preserve Save and check when the automatic timer runs before status poll."""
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
    if(command==='PluginUpdate'){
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
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
const unlocked=!$('#up-plugins').disabled;
await click('#up-plugins');
return {blocked,beforeRecovery,unlocked,writes};
""", _payload(worker_reserved=False, plugin_update_pending=False,
              install={"kind":"git","can_apply":True}, latest_version="2.0.0",
              plugins={"Example":{"source":"fixture"}},
              check_status={"state":"available","channel":"stable",
                            "last_success_channel":"stable","last_success_id":"checked"}))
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
const actions=$('#up-update-actions').innerHTML;
return {heading:$('#up-update-heading').innerHTML,poll:timers.length>0,
  checkDisabled:actions.includes('id="up-check" disabled'),apply:!!$('#up-apply')};
""", _payload(action=action,worker_reserved=False,
              install={"kind":"git","can_apply":True},
              check_status={"state":"available","last_success_id":"old"}),
        timer="const timers=[];const setTimeout=callback=>timers.push(callback);")
    assert "Checking for updates" in result["heading"]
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
const message=data.action==='#up-check'?'#up-msg':'#up-advanced-message';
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
    """An idle read clears only the dedicated poll message."""
    result = _update_actions("""
let ready=false;
const j=async()=>({...data,worker_reserved:ready?false:null});
""", """
$('#up-msg').innerHTML='Previous command result';
now+=46000;
timers.shift()();
await new Promise(resolve=>setImmediate(resolve));
const warning=$('#up-poll-msg').innerHTML;
ready=true;
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {warning,after:$('#up-poll-msg').innerHTML,command:$('#up-msg').innerHTML,
  retry:!!$('#up-status-retry')};
""", _payload(worker_reserved=None),
        timer="let now=Date.now();Date.now=()=>now;const timers=[];const setTimeout=cb=>timers.push(cb);")
    assert "Status is still unverified" in result["warning"]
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
await click('#up-status-retry');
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
    """The pre-request idle snapshot cannot make Retry preview action available."""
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
$('#up-pr-number').value='22';
await click('#up-pr-inspect');
$('#up-pr-ack').value='APPLY PR #22';
await click('#up-pr-apply');
const before=!!$('#up-preview-retry'),refresh=!!$('#up-status-retry');
blocked=false;
checkActive=true;
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
const whileChecking=!!$('#up-preview-retry');
checkActive=false;
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {before,refresh,whileChecking,after:!!$('#up-preview-retry'),attempts};
""", _payload(install={"kind": "git", "can_apply": True}, worker_reserved=False,
              preview_request_pending=False),
        timer="const timers=[];const setTimeout=cb=>timers.push(cb);")
    assert result == {"before": False, "refresh": True, "whileChecking": False,
                      "after": True, "attempts": 1}


@pytest.mark.parametrize("moved_focus", [False, True])
@pytest.mark.parametrize("launched", [False, True])
def test_update_launch_preserves_keyboard_focus_on_an_available_control(moved_focus, launched):
    """Restore displaced focus after Update now without stealing focus the user moved."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let finish;
const j=async url=>url==='/api/v1/command'?new Promise(resolve=>{finish=resolve;}):data;
""", """
const panel=$('#up-update-actions'), apply=$('#up-apply'), other=$('#up-channel');
let markup=panel.innerHTML;
Object.defineProperty(panel,'innerHTML',{get:()=>markup,set:value=>{
  markup=value;
  if(document.activeElement===apply)document.activeElement=document.body;
  delete controls['#up-apply'];
  delete controls['#up-status-retry'];
  const retry=$('#up-status-retry');
  if(retry)retry.focus=()=>{document.activeElement=retry;};
  const replacement=$('#up-apply');
  if(replacement)replacement.focus=()=>{document.activeElement=replacement;};
}});
let applyDisabled=apply.disabled;
Object.defineProperty(apply,'disabled',{get:()=>applyDisabled,set:value=>{
  applyDisabled=value;
  if(value&&document.activeElement===apply)document.activeElement=document.body;
}});
apply.focus=()=>{throw Error('Focus sent to the removed Update now button');};
document.activeElement=apply;
const pending=click('#up-apply');
if(data.movedFocus)document.activeElement=other;
finish(data.launched?{ok:true,state:'launched',run_id:'run'}:{ok:false,error:'Update was declined'});
await pending;
return {retryFocused:document.activeElement===$('#up-status-retry'),
  applyFocused:document.activeElement===$('#up-apply'),
  otherFocused:document.activeElement===other,applyVisible:!!$('#up-apply')};
""", _payload(movedFocus=moved_focus, launched=launched, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
    assert result == {"retryFocused": launched and not moved_focus, "otherFocused": moved_focus,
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
    assert 'id="up-check">Check now' in html
    assert 'id="up-apply"' not in html


def test_preview_ack_field_exists_only_while_an_eligible_result_is_rendered():
    """An absent acknowledgment field must never be synthesized by the fixture."""
    result = _update_actions("""
const j=async url=>url==='/api/v1/update/pr'
  ?{number:22,title:'Preview',head:'a'.repeat(40),base:'b'.repeat(40),checks_passed:true}:data;
""", """
const before=!!$('#up-pr-ack');
$('#up-pr-number').value='22';
await click('#up-pr-inspect');
const inspected=!!$('#up-pr-ack');
$('#up-pr-number').oninput();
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
return {attempts,refresh:document.activeElement===$('#up-status-retry'),
  other:document.activeElement===other};
""", _payload(install={"kind": "git", "can_apply": True},
              movedFocus=moved_focus, worker_reserved=False, preview_request_pending=False,
              preview={"number": 11, "head": "a" * 40, "backup_id": "backup-a"}))
    assert result == {"attempts": 2, "refresh": not moved_focus, "other": moved_focus}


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
  $('#up-pr-number').value='22';
  await click('#up-pr-inspect');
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
              if restore else None))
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
return {target:document.activeElement===button?'plugin':
  document.activeElement===$('#up-check')?'check':document.activeElement===other?'moved':'missing'};
""", _payload(replacement=replacement, plugins={"Example": {"source": "test"}},
              worker_reserved=False, check_status={"state": "current"}))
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
const region=data.action==='#up-check'?'#up-msg':'#up-advanced-message';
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
    assert result == {"offered": True, "startApply": False, "unrelatedApply": False,
                      "checks": 1, "endApply": True, "recovered": True}


def test_unverified_plugin_reply_keeps_worker_actions_blocked_until_explicit_idle():
    """Keep Apply gated across a status without plugin activity information."""
    result = _update_actions("""
const document={activeElement:null,body:{}};
let reads=0, applies=0;
const j=async(url,options)=>{
  if(url==='/api/v1/command'){
    if(JSON.parse(options.body).name==='PluginUpdate')throw Error('Reply lost');
    applies++;
    return {ok:false};
  }
  return {...data,plugin_update_pending:++reads===2?undefined:false};
};
""", """
await click('#up-plugins');
const disabled=$('#up-apply').disabled, checkEnabled=!$('#up-check').disabled;
await click('#up-apply');
await click('#up-status-retry');
await new Promise(resolve=>setImmediate(resolve));
return {disabled,checkEnabled,applies,enabled:!$('#up-apply').disabled};
""", _payload(plugins={"Example": {"source": "test"}}, worker_reserved=False,
              install={"kind": "git", "can_apply": True},
              check_status={"state": "available", "last_success_id": "checked"}))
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
await click('#up-status-retry');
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
const offered=$('#up-lxc-apply').hidden===false;
await click('#up-lxc-apply');
const cancelled=calls.length===1;
allowLxcInstall=true;
await click('#up-lxc-apply');
return {offered,cancelled,calls,running:$('#up-version-comparison').innerHTML};
""", _payload(
        lxc_channel_switch=True, worker_reserved=False,
        install={"kind": "none", "method": "lxc", "can_apply": False},
        settings={"update_channel": "stable", "update_channel_managed": True},
    ))
    assert result["offered"] and result["cancelled"]
    assert result["calls"] == [{"channel": "beta"}, {
        "receipt": "b" * 32, "channel": "beta", "tag": "v1.9.0-beta.1",
        "revision": "a" * 40, "confirm": True,
    }]
    assert "1.8.1" in result["running"]


def test_lxc_apply_with_unverified_status_renders_refresh_control():
    """A lost apply response leaves a way to recover current worker status."""
    result = _update_actions("""
const revision='a'.repeat(40);
globalThis.confirm=()=>Boolean(revision);
let lost=false,lxcChecks=0;
const j=async(url,options)=>{
  if(url.endsWith('/lxc/check')){
    lxcChecks++;
    return {ok:true,receipt:'b'.repeat(32),channel:'beta',tag:'v1.9.0-beta.1',
      label:'v1.9.0-beta.1',revision};
  }
  if(url.endsWith('/lxc/apply'))lost=true;
  if(lost)throw Error('Could not reach ROMarr.');
  return data;
};
""", """
$('#up-lxc-channel').value='beta';
await click('#up-lxc-check');
await click('#up-lxc-apply');
await click('#up-lxc-check');
return {summary:$('#up-update-actions').innerHTML,lxcChecks};
""", _payload(
        lxc_channel_switch=True, worker_reserved=False,
        install={"kind": "none", "method": "lxc", "can_apply": False},
        settings={"update_channel": "stable", "update_channel_managed": True},
    ))
    assert "Refresh status" in result["summary"]
    assert result["lxcChecks"] == 1
