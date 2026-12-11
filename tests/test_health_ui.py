"""The Health page renders a report faithfully and escapes what it was given.

The renderer is cut out of the single-file UI and run under Node against a
stubbed DOM, so a syntax slip or an unescaped field fails here rather than as
a blank page on a live install.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from romarr import ui

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

START = "RENDER.health=async()=>{"
END = "RENDER.tasks=async()=>{"


def _slice() -> str:
    source = ui.JS
    return source[source.index(START):source.index(END)]


def render(report: dict, *, click_backup: bool = False) -> str:
    """Run the real Health renderer and optionally click its backup control."""
    harness = """
const REPORT = %s;
const CLICK_BACKUP = %s;
let pageVersion = 1, activePage = 'health';
const RENDER = {};
const page = {innerHTML: ''};
const recheck = {};
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const $ = sel => sel === '#page' ? page : (sel === '#health-recheck' ? recheck : null);
const progress = {textContent: ''};
const backup = {dataset: {fix: 'create-backup'}, disabled: false,
  parentElement: {querySelector: sel => {
    const button = page.innerHTML.indexOf('data-fix="create-backup"');
    const end = page.innerHTML.indexOf('</div>', button);
    return sel === '.fix-result' && page.innerHTML.slice(button, end).includes('fix-result')
      ? progress : null;
  }}};
const calls = [];
const j = async (url, options) => {
  if (!options) return REPORT;
  calls.push({url, method: options.method, body: JSON.parse(options.body)});
  return {ok: true, message: 'Settings backup created.'};
};
const document = {querySelectorAll: () => CLICK_BACKUP ? [backup] : []};
const window = {confirm: () => true};
%s
RENDER.health().then(async () => {
  if (!CLICK_BACKUP) {
    console.log(page.innerHTML);
    return;
  }
  await backup.onclick();
  console.log(JSON.stringify({calls, message: progress.textContent, disabled: backup.disabled}));
});
""" % (json.dumps(report), json.dumps(click_backup), _slice())
    done = subprocess.run(["node", "-"], input=harness, encoding="utf-8", capture_output=True, text=True,
                          timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout


def finding(**over):
    base = {"id": "x", "category": "services", "severity": "error", "title": "T",
            "explanation": "E", "fix": "F", "fixes": [], "detail": ""}
    return {**base, **over}


REPORT = {"status": "error", "summary": "1 problem to fix.", "checks_run": 12,
          "took_seconds": 0.4, "findings": [], "backup": {"exists": False}}


def test_a_report_renders_every_finding_with_its_fix_buttons():
    html = render({**REPORT, "findings": [
        finding(id="a", title="qBittorrent is not answering", fixes=[
            {"id": "retest-client:c1", "label": "Test the connection again",
             "safe": True, "destructive": False}]),
        finding(id="b", severity="error", title="A failed update needs a look", fixes=[
            {"id": "release-update-lock", "label": "Release the lock",
             "safe": False, "destructive": True, "confirm": "Sure?"}])]})
    assert "qBittorrent is not answering" in html
    assert 'data-fix="retest-client:c1"' in html
    assert 'data-destructive="1"' in html and "(asks first)" in html
    assert "/api/v1/health/support-bundle" in html
    assert "1 problem to fix." in html


def test_a_healthy_report_says_nothing_needs_attention():
    html = render({**REPORT, "status": "ok", "summary": "Everything ROMarr can check looks healthy."})
    assert "Nothing needs attention" in html


def test_report_text_is_escaped_not_injected():
    html = render({**REPORT, "findings": [finding(
        title="<img src=x onerror=alert(1)>", detail="<script>bad()</script>")]})
    assert "<img src=x" not in html and "<script>bad" not in html
    assert "&lt;img src=x" in html


def test_an_unreadable_report_shows_a_warning_instead_of_a_blank_page():
    html = render({"error": "boom"})
    assert "Could not read the health report" in html



def test_health_header_backup_sends_request_and_displays_result():
    result = json.loads(render(REPORT, click_backup=True))
    assert result == {
        "calls": [{
            "url": "/api/v1/health/fix",
            "method": "POST",
            "body": {"id": "create-backup", "confirm": False},
        }],
        "message": "Settings backup created.",
        "disabled": False,
    }
