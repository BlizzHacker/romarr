"""Exercise the Health presentation and unchanged API contract under Node."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from romarr import ui

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
START = "RENDER.health=async()=>{"
END = "RENDER.tasks=async()=>{"


def run_health(report: dict, action: str = "", *, doctor=None, revisions=None, repair=None, confirm=True) -> dict:
    """Execute the real renderer and record its DOM updates and API calls."""
    source = ui.JS[ui.JS.index(START):ui.JS.index(END)]
    harness = r"""
const REPORT = %s, ACTION = %s, DOCTOR = %s, REVISIONS = %s, REPAIR = %s, CONFIRM = %s;
let pageVersion=1, activePage='health';
const RENDER={}, I18N={language:'en'}, t=s=>s, fmt=n=>Number(n||0).toLocaleString(), fmtBytes=n=>String(n)+' B';
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const nodes=new Map();
const $=selector=>{
  if(!nodes.has(selector))nodes.set(selector,{innerHTML:'',textContent:'',hidden:false,disabled:false});
  return nodes.get(selector);
};
const backup={dataset:{fix:'create-backup',feedbackTarget:'health-backup-result'}};
const repair={dataset:{fix:'release-update-lock',destructive:'1',confirm:'Sure?'},closest:()=>$('footer')};
$('footer').querySelector=()=>$('repair-result');
$('#page').querySelectorAll=()=>[backup,repair];
const document={body:{},activeElement:null};
const window={confirm:()=>CONFIRM};
const advancedToggleMarkup=prefix=>'<button id="'+prefix+'-advanced-toggle">Show Advanced</button>';
const bindAdvancedToggle=()=>{};
const calls=[];
let finishRepair,finishReport;
const j=async(url,options)=>{
  calls.push({url,method:options?.method||'GET',body:options?.body?JSON.parse(options.body):null});
  if(url.endsWith('/report')){
    if(ACTION==='repair-during-report'&&calls.length===3)return new Promise(resolve=>{finishReport=resolve;});
    return REPORT;
  }
  if(url.endsWith('/doctor/scan'))return DOCTOR;
  if(url.split('?')[0].endsWith('/upgrades/revisions'))return REVISIONS;
  if(url.endsWith('/health/fix')){
    if(['return-during-repair','repair-during-report','detached-repair-result'].includes(ACTION))return new Promise(resolve=>{finishRepair=resolve;});
    return REPAIR;
  }
  throw new Error('Unexpected API: '+url);
};
%s
(async()=>{
  await RENDER.health();
  if(ACTION==='backup')await backup.onclick();
  if(ACTION==='return-during-repair'){
    const repairTask=backup.onclick();
    pageVersion++;
    await RENDER.health();
    if(backup.disabled!==true)throw new Error('Duplicate repair was enabled');
    if($('#health-recheck').disabled)throw new Error('Report refresh was disabled');
    if(!$('#health-findings').innerHTML)throw new Error('Findings are unavailable during repair');
    finishRepair(REPAIR);
    await repairTask;
    await new Promise(resolve=>setImmediate(resolve));
  }
  if(ACTION==='repair')await repair.onclick();
  if(ACTION==='repair-during-report'){
    const repairTask=backup.onclick();
    const reportTask=$('#health-recheck').onclick();
    finishRepair(REPAIR);
    await repairTask;
    finishReport(REPORT);
    await reportTask;
  }
  if(ACTION==='detached-repair-result'){
    $('repair-result').isConnected=false;
    const repairTask=repair.onclick();
    await $('#health-recheck').onclick();
    finishRepair(REPAIR);
    await repairTask;
  }
  if(ACTION==='doctor')await $('#run-library-doctor').onclick();
  if(ACTION==='revisions')await $('#run-rev-upgrades').onclick();
  console.log(JSON.stringify({html:[...nodes.values()].map(n=>n.innerHTML).join('\n'),calls,
    actionFeedback:$('#health-action-result').innerHTML,backupFeedback:$('#health-backup-result').innerHTML,disabled:backup.disabled,
    findings:$('#health-findings').innerHTML,summary:$('#health-summary').innerHTML,
    doctor:$('#doctor-out').innerHTML,revisions:$('#upgrades-out').innerHTML}));
})().catch(e=>{console.error(e);process.exit(1);});
""" % (json.dumps(report), json.dumps(action), json.dumps(doctor), json.dumps(revisions),
       json.dumps(repair if repair is not None else {"ok": True, "message": "Settings backup created."}),
       json.dumps(confirm), source)
    done = subprocess.run(["node", "-"], input=harness, encoding="utf-8", capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def finding(**over):
    """Build a baseline server finding."""
    return {"id": "x", "category": "services", "severity": "error", "title": "T",
            "explanation": "E", "fix": "F", "fixes": [], "detail": "", **over}


REPORT = {"status": "ok", "summary": "Everything ROMarr can check looks healthy.", "checks_run": 12,
          "took_seconds": 0.4, "findings": [], "backup": {"exists": False}}


def test_a_report_renders_every_finding_with_its_fix_buttons():
    result = run_health({**REPORT, "status": "error", "findings": [
        finding(id="unreachable:client:c1", title="qBittorrent is not answering", fixes=[
            {"id": "retest-client:c1", "label": "Test the connection again", "safe": True, "destructive": False}]),
        finding(id="b", title="A failed update needs a look", fixes=[
            {"id": "release-update-lock", "label": "Release the lock", "safe": False,
             "destructive": True, "confirm": "Sure?"}])]})
    assert "qBittorrent" in result["findings"] and "Connection Failed" in result["findings"]
    assert 'data-fix="retest-client:c1"' in result["findings"]
    assert 'data-destructive="1"' in result["findings"] and "(asks first)" in result["findings"]
    assert "/api/v1/health/support-bundle" in result["html"]
    assert "2 Problems" in result["summary"]


def test_a_healthy_report_says_nothing_needs_attention():
    result = run_health(REPORT)
    assert REPORT["summary"] in result["summary"]
    assert "All Checks Passed" not in result["summary"]
    assert result["findings"] == ""


def test_report_text_is_escaped_not_injected():
    html = run_health({**REPORT, "findings": [finding(
        title="<img src=x onerror=alert(1)>", detail="<script>bad()</script>")]})["findings"]
    assert "<img src=x" not in html and "<script>bad" not in html
    assert "&lt;img src=x" in html


def test_an_unreadable_report_shows_a_warning_instead_of_a_blank_page():
    result = run_health({"error": "boom"})
    assert "Health Check Failed" in result["summary"]
    assert "Could not read the health report" in result["html"]
    assert result["disabled"]


def test_health_header_backup_sends_request_and_displays_result():
    result = run_health(REPORT, "backup")
    assert result["calls"] == [
        {"url": "/api/v1/health/report", "method": "GET", "body": None},
        {"url": "/api/v1/health/fix", "method": "POST", "body": {"id": "create-backup", "confirm": False}},
        {"url": "/api/v1/health/report", "method": "GET", "body": None},
    ]
    assert "Settings backup created." in result["backupFeedback"]
    assert not result["disabled"]


def test_destructive_repair_respects_confirmation():
    assert all(c["method"] != "POST" for c in run_health(REPORT, "repair", confirm=False)["calls"])
    result = run_health(REPORT, "repair")
    assert result["calls"][1]["body"] == {"id": "release-update-lock", "confirm": True}


def test_compression_and_revision_use_existing_server_fields():
    result = run_health(REPORT, "doctor", doctor={
        "ok": True, "root": "/library", "total_files": 3, "health_score": 100, "truncated": False,
        "summary": {"compressible_disc_count": 1, "estimated_compression_savings_bytes": 20},
        "broken_cues": [], "empty_files": [], "duplicate_groups": [],
        "compressible_discs": [{"path": "psx/Game.iso", "estimated_savings_bytes": 20}],
    })
    assert "Review Compression" in result["doctor"] and "Game.iso" in result["doctor"]
    assert "/library" in result["doctor"] and "100/100" in result["doctor"]
    assert result["calls"][-1]["url"] == "/api/v1/doctor/scan"
    result = run_health(REPORT, "revisions", revisions={
        "scanned": 1, "upgradeable_count": 1,
        "opportunities": [{"title": "Copper Canyon Prototype", "platform": "psx", "current_tier": "beta"}]})
    assert "Potential Upgrades" in result["revisions"] and "<b>Copper Canyon Prototype</b>" in result["revisions"]
    assert result["calls"][-1]["url"] == "/api/v1/upgrades/revisions?retroachievements=1"
    result = run_health(REPORT, "revisions", revisions={
        "scanned": 2, "upgradeable_count": 1, "retroachievements": {"status": "available", "deferred": 0},
        "retroachievements_checked": 2, "retroachievements_supported": 1,
        "opportunities": [{"title": "Alien 3", "platform": "snes", "current_tier": "retail",
                           "current_revision": "Rev 1", "target_release": "Alien 3 (USA)"}]})
    assert "Rev 1</span> → <span" in result["revisions"] and "Alien 3 (USA)" in result["revisions"]
    assert "2 files checked, 1 supported" in result["revisions"]


def test_invalid_scan_does_not_claim_a_healthy_library():
    result = run_health(REPORT, "doctor", doctor={"ok": False, "error": "No access"})
    assert "Library Scan Failed" in result["doctor"] and "100/100" not in result["doctor"]
    result = run_health(REPORT, "revisions", revisions={"error": "No connection"})
    assert "Revision Scan Failed" in result["revisions"]


def test_returning_to_health_reads_report_while_repair_is_pending():
    """Show findings during an in-flight repair and refresh once it settles."""
    result = run_health({**REPORT, "status": "error", "findings": [finding()]}, "return-during-repair")
    assert [call["url"] for call in result["calls"]] == [
        "/api/v1/health/report", "/api/v1/health/fix",
        "/api/v1/health/report", "/api/v1/health/report",
    ]
    assert not result["disabled"]

def test_repair_success_refreshes_again_after_an_active_report_read():
    """A report started before a successful repair cannot be the last read."""
    result = run_health(REPORT, "repair-during-report")
    assert [call["url"] for call in result["calls"]] == [
        "/api/v1/health/report", "/api/v1/health/fix",
        "/api/v1/health/report", "/api/v1/health/report",
    ]


def test_repair_failure_survives_replaced_findings():
    """Show failures in the summary when their finding row was replaced."""
    result = run_health(REPORT, "detached-repair-result",
                        repair={"ok": False, "error": "The repair could not complete."})
    assert "Action Failed" in result["actionFeedback"]


def test_partial_health_report_shows_completed_and_total_checks():
    """A bounded partial report does not present all checks as complete."""
    result = run_health({**REPORT, "status": "warning", "checks_run": 10,
                         "checks_total": 12, "backup": {"exists": None},
                         "findings": [finding(title="Check timed out", severity="warning")]})
    assert "10/12" in result["summary"]
    assert "Unknown" in result["summary"]


def test_doctor_displays_partial_and_unavailable_root_coverage():
    """Available results remain visible without claiming missing coverage is healthy."""
    roots = [
        {"path": "/first", "ok": True, "coverage_complete": True, "files_checked": 2},
        {"path": "/second", "ok": False, "coverage_complete": False, "files_checked": None,
         "error": "Access denied"},
    ]
    result = run_health(REPORT, "doctor", doctor={
        "ok": True, "roots": roots, "total_files": 2, "health_score": 100,
        "coverage_complete": False, "truncated": False,
        "summary": {"broken_cues": 0, "empty_files": 0, "duplicate_groups": 0},
        "broken_cues": [], "empty_files": [], "duplicate_groups": [], "compressible_discs": [],
    })["doctor"]
    assert "Partial Health Score" in result and "/first" in result and "/second" in result
    assert "Access denied" in result and "Unavailable" in result
    for label in ("Broken Cue Sheets", "Empty Files", "Duplicate Groups"):
        assert f"<b>0</b><span>{label}</span>" in result
    failed = run_health(REPORT, "doctor", doctor={
        "ok": False, "error": "No available libraries", "roots": roots[1:],
        "coverage_complete": False,
    })["doctor"]
    assert "Library Scan Failed" in failed and "/second" in failed
    assert "100/100" not in failed


def test_doctor_preserves_valid_root_details_with_malformed_entries():
    """An invalid coverage entry must not obscure the available server error."""
    result = run_health(REPORT, "doctor", doctor={
        "ok": False, "error": "No available libraries", "coverage_complete": False,
        "roots": [{"path": "/denied", "ok": False, "coverage_complete": False,
                   "files_checked": None, "error": "Access denied"}, None, {}],
    })["doctor"]
    assert "No available libraries" in result and "/denied" in result
    assert "Access denied" in result and "Library Scan Failed" in result


def test_doctor_malformed_folder_error_preserves_server_message():
    """An object that cannot be converted to text must not hide server errors."""
    payload = {"ok": False, "error": "No available libraries", "coverage_complete": False,
               "roots": [{"path": "/denied", "ok": False, "error": {"toString": None}}]}
    result = run_health(REPORT, "doctor", doctor=payload)["doctor"]
    assert "No available libraries" in result and "/denied" in result and "Unavailable" in result


def test_doctor_unknown_ownership_does_not_display_zero_savings(tmp_path):
    """Display the actual truncated scan response as unavailable, not healthy zero."""
    from romarr.library_doctor import scan_library_health

    for name in ("first.iso", "second.iso"):
        (tmp_path / name).write_bytes(b"example")
    doctor = scan_library_health(tmp_path, max_files=1)
    assert doctor["truncated"] and not doctor["coverage_complete"]
    html = run_health(REPORT, "doctor", doctor=doctor)["doctor"]
    assert "Estimated compression savings: Unavailable" in html
    assert "<b>Unavailable</b><span>Duplicate Groups</span>" in html
    assert "Review Compression" not in html


def test_doctor_displays_gdi_and_playlist_issues_with_cue_findings():
    """New scan responses use a shared disc-set count without dropping legacy CUE data."""
    html = run_health(REPORT, "doctor", doctor={
        "ok": True, "root": "/library", "total_files": 3, "health_score": 70,
        "coverage_complete": False, "truncated": False,
        "summary": {"broken_cues": 1, "broken_descriptors": 2,
                    "empty_files": 0, "duplicate_groups": None},
        "broken_cues": [{"cue": "broken.cue", "missing_tracks": ["missing.bin"]}],
        "broken_descriptors": [{"descriptor": "broken.gdi", "missing_tracks": ["track.raw"]},
                               {"descriptor": "broken.m3u", "missing_tracks": ["Disc 2.chd"]}],
        "empty_files": [], "duplicate_groups": [], "compressible_discs": [],
    })["doctor"]
    assert ">3</b><span>Disc Set Issues</span>" in html
    assert all(name in html for name in ("broken.cue", "broken.gdi", "broken.m3u", "track.raw", "Disc 2.chd"))



def test_doctor_keeps_broken_descriptors_visible_with_full_cue_list(tmp_path):
    """Each server-capped category remains accessible in the shared disclosure."""
    from romarr.library_doctor import scan_library_health

    for index in range(200):
        (tmp_path / f"broken-{index:03}.cue").write_text('FILE "missing.bin" BINARY\n')
    (tmp_path / "broken-game.gdi").write_text("1\n1 0 4 2352 missing-track.bin 0\n")
    (tmp_path / "broken-game.m3u8").write_text("missing-disc.chd\n")
    report = scan_library_health(tmp_path)
    assert report["summary"]["broken_cues"] == 200
    assert report["summary"]["broken_descriptors"] == 2
    html = run_health(REPORT, "doctor", doctor=report)["doctor"]
    assert ">202</b><span>Disc Set Issues</span>" in html
    assert "Disc Set Issues (202)" in html
    assert all(name in html for name in ("broken-000.cue", "broken-199.cue",
                                        "broken-game.gdi", "broken-game.m3u8"))


def test_doctor_keeps_unverified_disc_formats_separate_from_savings(tmp_path):
    """The actual scan renders uncertain image formats without a false savings claim."""
    from romarr.library_doctor import scan_library_health

    for suffix in ("bin", "img", "mdf", "nrg"):
        with (tmp_path / f"Game.{suffix}").open("wb") as stream:
            stream.truncate(20 * 1024 * 1024)
    result = scan_library_health(tmp_path)
    html = run_health(REPORT, "doctor", doctor=result)["doctor"]
    assert "Files Requiring Format Review" in html
    assert "Savings are not estimated." in html
    assert "Discs That Can Be Compressed" not in html
    assert all(f"Game.{suffix}" in html for suffix in ("bin", "img", "mdf", "nrg"))
    with (tmp_path / "Game.iso").open("wb") as stream:
        stream.truncate(20 * 1024 * 1024)
    result = scan_library_health(tmp_path)
    html = run_health(REPORT, "doctor", doctor=result)["doctor"]
    assert "Discs That Can Be Compressed" in html and "Files Requiring Format Review" in html
    assert "Game.iso" in html
