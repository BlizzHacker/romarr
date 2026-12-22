"""Tests for the standalone + remote ROMarr Companion Chrome extension."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

EXT_DIR = Path(__file__).resolve().parents[1] / "desktop" / "chrome-companion"

_NODE_TEST_SETUP_A2E5F6B4FC89 = r"""    const fs = require('node:fs');
    const vm = require('node:vm');
    const path = require('node:path');
    const nodes = new Map();
    const node = () => ({"""

def test_companion_manifest_is_valid_mv3_with_least_privilege():
    manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["name"] == "ROMarr"
    assert len(manifest["description"]) <= 132
    assert "host_permissions" not in manifest
    assert set(manifest["optional_host_permissions"]) == {"http://*/*", "https://*/*"}
    assert "storage" in manifest["permissions"]
    assert "downloads" in manifest["permissions"]
    assert (EXT_DIR / manifest["background"]["service_worker"]).is_file()
    assert (EXT_DIR / manifest["action"]["default_popup"]).is_file()


def test_companion_packages_reproducibly(tmp_path: Path):
    pkg = EXT_DIR / "package.py"
    z1 = tmp_path / "a.zip"
    z2 = tmp_path / "b.zip"
    subprocess.check_call([sys.executable, str(pkg), str(z1)])
    subprocess.check_call([sys.executable, str(pkg), str(z2)])
    assert z1.read_bytes() == z2.read_bytes()
    with zipfile.ZipFile(z1) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "scanner.js" in names
        assert "background.js" in names
        assert "app.html" in names
        assert "app.js" in names
        assert "popup.html" in names
        assert "package.py" not in names


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_scanner_js_extracts_archives_signed_s3_magnets_forms_and_crawl_links():
    script = f"""
    const s = require({json.dumps(str(EXT_DIR / "scanner.js"))});
    const html = `
      <html><head><title>GBA Vault</title></head><body>
        <a href="/files/Metroid%20Fusion%20(USA).gba">Metroid Fusion</a>
        <a href="https://bucket.s3.example.org/obj123?response-content-disposition=attachment%3B%20filename%3D%22Onimusha%20PPSA27836.pkg%22&amp;X-Amz-Signature=abc">Download</a>
        <a href="magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=Chrono%20Trigger%20(USA)">Magnet</a>
        <a href="/vault/page2">Next Page</a>
        <a href="javascript:alert(1)">Bad</a>
        <a href="data:text/html,bad">BadData</a>
        <a href="vbscript:msgbox(1)">BadVB</a>
        <form action="https://dl3.example.org/download"><input type="hidden" name="mediaId" value="4242"></form>
        <video src="https://cdn.example.org/trailer.mp4"></video>
      </body></html>
    `;
    const res = s.extractFromHtml(html, "https://archive.example.org/vault/gba", "GBA Vault");
    console.log(JSON.stringify(res));
    """
    out = subprocess.check_output(["node", "-e", script], text=True)
    res = json.loads(out)
    urls = {x["url"]: x for x in res["links"]}
    assert "https://archive.example.org/files/Metroid%20Fusion%20(USA).gba" in urls
    assert urls["https://archive.example.org/files/Metroid%20Fusion%20(USA).gba"]["platform"] == "gba"
    s3_url = "https://bucket.s3.example.org/obj123?response-content-disposition=attachment%3B%20filename%3D%22Onimusha%20PPSA27836.pkg%22&X-Amz-Signature=abc"
    assert s3_url in urls
    assert urls[s3_url]["title"] == "Onimusha PPSA27836.pkg"
    assert urls[s3_url]["protocol"] == "direct"
    assert urls[s3_url]["platform"] == "ps5"
    assert any(x["protocol"] == "torrent" and x["title"] == "Chrono Trigger (USA)" for x in res["links"])
    assert any("mediaId=4242" in x["url"] for x in res["links"])
    assert any(x["category"] == "media" and x["url"].endswith("trailer.mp4") for x in res["links"])
    assert not any(x["url"].startswith(("javascript:", "data:", "vbscript:")) for x in res["links"])
    assert "https://archive.example.org/vault/page2" in res["crawlCandidates"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_navigation_reports_failed_companion_requests():
    script = (
        r"""
    const assert = require('node:assert/strict');
""" + _NODE_TEST_SETUP_A2E5F6B4FC89 + r"""
      _text: '', classList: {toggle() {}}, children: [], dataset: {}, disabled: false,
      set textContent(value) { this._text = value; this.children = []; },
      get textContent() { return this._text; },
      appendChild(child) { this.children.push(child); }
    });
    const document = {
      querySelector(key) {
        if (!nodes.has(key)) nodes.set(key, node());
        return nodes.get(key);
      },
      querySelectorAll() { return []; },
      createElement: node,
      addEventListener() {}
    };
    async function check(file, call, selector, message, list = false) {
      nodes.clear();
      const context = vm.createContext({
        document,
        chrome: {runtime: {sendMessage(_payload, reply) { reply({ok: false}); }}}
      });
      vm.runInContext(fs.readFileSync(path.join(process.argv[1], file), 'utf8'), context);
      vm.runInContext(call, context);
      await new Promise(resolve => setImmediate(resolve));
      const result = nodes.get(selector);
      assert.equal(list ? result.children[0].textContent : result.textContent, message);
    }
    (async () => {
      await check('app.js', 'switchView("crawler")', '#side-operation-status', 'Could not load browser tabs.');
      await check('app.js', 'switchView("downloads")', '#side-operation-status', 'Could not load downloads.');
      await check('app.js', 'switchView("history")', '#side-operation-status', 'Could not load history.');
      await check('popup.js', 'switchTab("history")', '#hist-list', 'Could not load history.', true);
    })().catch(error => { console.error(error); process.exitCode = 1; });
    """
    )
    subprocess.run(["node", "--unhandled-rejections=strict", "-e", script, str(EXT_DIR)], check=True)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_companion_refresh_recovery_invalidates_old_tab_and_preserves_connection_status():
    script = (
        r"""
    const assert = require('node:assert/strict');
""" + _NODE_TEST_SETUP_A2E5F6B4FC89 + r"""
      _text: '', children: [], dataset: {}, disabled: false,
      set textContent(value) { this._text = value; this.children = []; },
      get textContent() { return this._text; },
      appendChild(child) { this.children.push(child); }
    });
    function get(key) {
      if (!nodes.has(key)) nodes.set(key, node());
      return nodes.get(key);
    }
    let responses = {};
    const document = {
      querySelector: get, querySelectorAll() { return []; },
      createElement: node, addEventListener() {}
    };
    const context = vm.createContext({document, chrome: {runtime: {sendMessage(payload, reply) {
      const value = responses[payload.type];
      if (typeof value === 'function') value(reply);
      else reply(value);
    }}}});
    vm.runInContext(fs.readFileSync(path.join(process.argv[1], 'app.js'), 'utf8'), context);
    const run = code => vm.runInContext(code, context);
    const status = () => get('#side-operation-status').textContent;
    (async () => {
      get('#side-status').textContent = 'Connected';
      responses.listTabs = {ok: true, tabs: [{id: 7, url: 'https://example.com/a'}]};
      await run('refreshTabs()');
      assert.equal(get('#tab-select').children.length, 1);
      assert.equal(get('#btn-scan-tab').disabled, false);
      run("selectedTabUrl = 'https://example.com/a'; crawlCandidates = ['https://example.com/b']");
      responses.listTabs = {ok: false};
      await run('refreshTabs()');
      assert.equal(get('#tab-select').children.length, 0);
      assert.equal(get('#btn-scan-tab').disabled, true);
      assert.equal(run('selectedTabUrl'), '');
      assert.equal(run('crawlCandidates.length'), 0);
      assert.match(status(), /Could not load browser tabs/);
      responses.listDownloads = {ok: true, items: []};
      run("reportRefreshError('downloads', 'Could not load downloads.')");
      await run('refreshDownloads()');
      assert.match(status(), /Could not load browser tabs/);
      assert.doesNotMatch(status(), /downloads/);
      responses.getHistory = {ok: true, items: []};
      run("reportRefreshError('history', 'Could not load history.')");
      await run('refreshHistory()');
      assert.doesNotMatch(status(), /history/);
      let lateCallback;
      responses.listTabs = reply => { lateCallback = reply; };
      const earlier = run('refreshTabs()');
      responses.listTabs = {ok: true, tabs: [{id: 8, url: 'https://example.com/new'}]};
      await run('refreshTabs()');
      lateCallback({ok: false});
      await earlier;
      assert.equal(status(), '');
      assert.equal(get('#tab-select').children[0].value, '8');
      assert.equal(get('#btn-scan-tab').disabled, false);
      assert.equal(get('#side-status').textContent, 'Connected');
      console.log("TEST_PASS_1");
    })().catch(error => {console.error(error); process.exitCode = 1;});
    """
    )
    result = subprocess.run(["node", "--unhandled-rejections=strict", "-e", script, str(EXT_DIR)], check=True, capture_output=True, text=True, timeout=50)
    assert "TEST_PASS_1" in result.stdout.splitlines()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_companion_scan_matches_selected_page_before_reading_or_parsing():
    script = r"""
    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const vm = require('node:vm');
    const path = require('node:path');
    let handler, currentUrl, scriptUrl, executions = 0, parses = 0;
    const selected = 'https://example.com/selected';
    const moved = 'https://example.com/moved';
    const context = vm.createContext({
      importScripts() {},
      chrome: {
        runtime: {onInstalled: {addListener() {}}, onMessage: {addListener(fn) {handler = fn;}}},
        contextMenus: {onClicked: {addListener() {}}},
        tabs: {async get() {return {url: currentUrl};}},
        scripting: {async executeScript(options) {
          executions++;
          assert.equal(options.args[0], selected);
          context.window = {location: {href: scriptUrl}};
          context.document = {documentElement: {outerHTML: '<html></html>'}, title: 'Selected'};
          return [{result: options.func(...options.args)}];
        }}
      },
      ROMarrScanner: {extractFromHtml() {parses++; return {links: []};}}
    });
    vm.runInContext(fs.readFileSync(path.join(process.argv[1], 'background.js'), 'utf8'), context);
    const request = expectedUrl => new Promise(resolve => handler({type: 'scanTab', tabId: 1, expectedUrl}, {}, resolve));
    (async () => {
      currentUrl = moved; scriptUrl = moved;
      assert.equal((await request(selected)).ok, false);
      assert.equal(executions, 0);
      assert.equal((await request(undefined)).ok, false);
      assert.equal(executions, 0);
      currentUrl = selected; scriptUrl = moved;
      assert.equal((await request(selected)).ok, false);
      assert.equal(parses, 0);
      scriptUrl = selected;
      assert.equal((await request(selected)).ok, true);
      assert.equal(parses, 1);
      console.log("TEST_PASS_2");
    })().catch(error => {console.error(error); process.exitCode = 1;});
    """
    result = subprocess.run(["node", "--unhandled-rejections=strict", "-e", script, str(EXT_DIR)], check=True, capture_output=True, text=True, timeout=50)
    assert "TEST_PASS_2" in result.stdout.splitlines()
