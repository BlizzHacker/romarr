"""Game-manual attachments are game-scoped, durable, and safe to display."""
from __future__ import annotations

from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
import requests

from romarr import game_manuals, hub
from romarr.app import ROMarr, make_handler
from romarr.libraries import Game
from romarr.store import Store

PDF = b"%PDF-1.4\n% fixture only\n%%EOF\n"
MANUAL = "/api/v1/game/manual"
A = {"platform": "snes", "id": "same-id", "library_id": "a"}
B = {**A, "library_id": "b"}


@pytest.fixture
def example(tmp_path):
    root_a, root_b = (tmp_path / letter for letter in "ab")
    rom_a = root_a / "snes" / "Game & One.sfc"
    rom_b = root_b / "snes" / rom_a.name
    for path in (rom_a, rom_b):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"fixture ROM")
    pdf_a = rom_a.with_suffix(".pdf")
    pdf_a.write_bytes(PDF)
    rom_b.with_suffix(".pdf").write_bytes(PDF + b"other library")
    state = tmp_path / "state.json"
    svc = ROMarr({"ROMARR_DATA": str(state), "ROMARR_API_KEY": "manual-test",
                  "LIBRARY_PATH": str(root_a)})
    svc.game_libraries = [({"id": k, "name": "Local", "path": str(r)}, SimpleNamespace(name="Folder"))
                          for k, r in (("a", root_a), ("b", root_b))]
    svc._library_cache = ([Game("same-id", "Fixture", platform="snes", source="Local",
                                library_id=k, file_name=rom_a.name, local_path=str(path))
                           for k, path in (("a", rom_a), ("b", rom_b))], 0, "")
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with requests.Session() as session:
                session.headers["X-Api-Key"] = "manual-test"
                yield session, f"http://127.0.0.1:{server.server_port}", svc, pdf_a, state
        finally:
            server.shutdown()
            thread.join()


def test_manual_candidates_deduplicate_aliases_but_keep_distinct_files(tmp_path):
    rom = tmp_path / "fixture.sfc"
    rom.write_bytes(b"fixture ROM")
    pdf = rom.with_suffix(".pdf")
    upper = rom.with_suffix(".PDF")
    pdf.write_bytes(PDF)
    location = game_manuals.rom_location(tmp_path, rom)

    if upper.exists():
        # The filesystem itself provides a case-insensitive alias.
        assert upper.samefile(pdf)
        assert game_manuals.sibling_candidates(location) == [pdf.name]
        return

    try:
        upper.hardlink_to(pdf)
    except OSError:
        pytest.skip("filesystem does not provide hardlinks")
    assert game_manuals.sibling_candidates(location) == [pdf.name]
    upper.unlink()
    upper.write_bytes(PDF + b"separate manual")
    assert game_manuals.sibling_candidates(location) == [pdf.name, upper.name]
    assert game_manuals.sibling_pdf(location, upper.name, read=True) == PDF + b"separate manual"


def test_local_pdf_attachment_is_scoped_and_has_portable_download_names(example):
    session, base, service, pdf, state = example
    url = base + MANUAL
    assert session.get(url, params={"platform": "snes", "id": "same-id"}).status_code == 404
    first = session.get(url, params=A).json()
    assert first == {"manual": None, "local_candidates": [pdf.name]}
    assert session.get(url + "/pdf", params=A).status_code == 404
    assert session.post(url, json=[1]).status_code == 400
    saved = session.post(url, json={**A, "kind": "local", "name": pdf.name}).json()
    assert saved["manual"] == {"kind": "local", "name": pdf.name, "available": True}
    assert session.get(url, params=B).json()["manual"] is None
    assert Store(state).game_manual(service._manual_key(service._manual_game(A)))["name"] == pdf.name
    assert requests.get(url + "/pdf", params=A, timeout=5).status_code == 401

    res = session.get(url + "/pdf", params=A)
    assert res.content == PDF and res.headers["Content-Type"] == "application/pdf"
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    assert res.headers["Content-Disposition"].startswith("inline;")
    for frontend, expected in (("esde", pdf.name), ("retrobat", pdf.stem + "-manual.pdf")):
        export = session.get(url + "/pdf", params={**A, "export": frontend})
        assert export.content == PDF
        assert export.headers["Content-Disposition"].startswith("attachment;")
        assert unquote(export.headers["Content-Disposition"].split("UTF-8''", 1)[1]) == expected

    session.post(url, json={**A, "kind": "clear"}).raise_for_status()
    assert session.get(url + "/pdf", params=A).status_code == 404
    assert pdf.read_bytes() == PDF


def test_only_valid_sibling_files_can_be_served(example, tmp_path):
    session, base, _, pdf, _ = example
    url = base + MANUAL
    for name in ("../private.pdf", str(pdf), "other.pdf"):
        assert session.post(url, json={**A, "kind": "local", "name": name}).status_code == 400
    attached = session.post(url, json={**A, "kind": "local", "name": pdf.name})
    attached.raise_for_status()
    pdf.unlink()
    outside = tmp_path / "private.pdf"
    outside.write_bytes(PDF + b"do not serve")
    try:
        pdf.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not available")
    assert session.get(url + "/pdf", params=A).status_code == 404
    pdf.unlink()
    pdf.write_bytes(b"<script>not a PDF</script>")
    assert session.get(url + "/pdf", params=A).status_code == 404


def test_plugin_result_opens_and_no_external_attachment_is_proxied(example, monkeypatch):
    session, base, _, _, _ = example
    url = base + MANUAL
    calls = []
    monkeypatch.setattr(hub, "searchable_plugins", lambda: ["game-manuals"])
    monkeypatch.setattr(hub, "manual_pdf_link", lambda identifier, platform:
                        f"https://archive.org/download/{identifier}/Fixture.pdf")

    def search(query, platform, **options):
        calls.append((query, platform, options["only"]))
        return [
            {"plugin": "game-manuals", "source_id": "fixture-manual", "title": "<Fixture>",
             "url": "javascript:ignored"},
            {"plugin": "game-manuals", "source_id": "../private", "title": "Invalid"},
            {"plugin": "another", "source_id": "another", "title": "Wrong plugin"},
        ], ""

    monkeypatch.setattr(hub, "search", search)
    found = session.get(url + "/search", params=A).json()["items"]
    assert calls == [("Fixture", "snes", "game-manuals")]
    assert found == [{"identifier": "fixture-manual", "title": "<Fixture>",
                      "url": "https://archive.org/details/fixture-manual"}]
    attached = session.post(url, json={**A, "kind": "archive", "identifier": found[0]["identifier"]})
    assert attached.json()["manual"] == {
        "kind": "archive", "url": found[0]["url"],
        "pdf": "https://archive.org/download/fixture-manual/Fixture.pdf",
    }
    assert session.get(url + "/pdf", params=A).status_code == 404
    direct = "https://manuals.example.org/a%20b.pdf?lang=en"
    assert session.post(url, json={**A, "kind": "link", "url": direct}).json()["manual"]["url"] == direct
    assert session.get(url + "/pdf", params=A).status_code == 404
    assert len(calls) == 1


@pytest.mark.parametrize("url", [
    "javascript:alert(0)", "https://u:p@example.com/a.pdf", "https://127.0.0.1/a.pdf",
    "https://dashboard.local/a.pdf", "//manual.example.org/a.pdf", "https://manual.example.org/a.html",
])
def test_untrusted_external_url_rejected(url):
    with pytest.raises(ValueError):
        game_manuals.pdf_url(url)


def test_sibling_pdf_limits_size_before_reading(tmp_path, monkeypatch):
    rom = tmp_path / "test.sfc"
    rom.touch()
    rom.with_suffix(".pdf").write_bytes(PDF)
    monkeypatch.setattr(game_manuals, "MAX_PDF_BYTES", 10)
    assert game_manuals.sibling_pdf(game_manuals.rom_location(tmp_path, rom), "test.pdf", read=True) is None



@pytest.mark.parametrize("invalid", [
    "https://other.example.com/download/fixture-manual/a.pdf",
    "https://archive.org/download/a-different-item/a.pdf",
    "https://archive.org/download/fixture-manual/%2e%2e/a.pdf",
    "https://archive.org/details/fixture-manual",
])
def test_plugin_plan_cannot_attach_another_items_file(invalid):
    with pytest.raises(ValueError):
        game_manuals.archive_pdf_url("fixture-manual", invalid)


def test_manual_panel_waits_for_open_and_attaches_safe_plugin_link():
    """Drive the game-page controller from discovery to the attached action."""
    import shutil
    import subprocess

    from romarr.ui import JS

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to drive the Manual panel")
    harness = r"""
const assert=require('node:assert/strict');
const buttons={}, requests=[];
const item=(k)=>buttons[k]??=(k==='[data-manual-results]' ?
  {innerHTML:'', querySelectorAll:()=>[attach]} :
  {dataset:{},textContent:'',addEventListener:(type,fn)=>{buttons[k][type]=fn;}});
const attach={dataset:{manualSave:'0'}};
const content={innerHTML:'',querySelector:item,contains:()=>true};
const panel={open:false, addEventListener:(type,fn)=>{panel[type]=fn;}};
const $=sel=>sel==='#game-manual-panel'?panel:content;
const esc=s=>String(s).replaceAll('<','&lt;').replaceAll('"','&quot;');
let current=true;
const fetch=async(url,opts)=>{
 requests.push([url,opts]);
 const data=opts ? {manual:{kind:'archive',url:'https://archive.org/details/book',
                            pdf:'https://archive.org/download/book/book.pdf'}} :
   url.includes('/search?') ? {items:[{identifier:'book',title:'<Manual>',
                                       url:'https://archive.org/details/book'}]} :
   {manual:null,local_candidates:[]};
 return {ok:true,json:async()=>data};
};
"""
    checks = r"""
(async()=>{
 wireGameManual({platform:'snes',rom_id:'42',source:'My library',library_id:'abc'},()=>current);
 assert.equal(requests.length,0);
 await panel.toggle();assert.equal(requests.length,0);
 panel.open=true;await panel.toggle();
 assert.match(requests[0][0],/platform=snes&id=42.*library_id=abc/);
 assert.match(content.innerHTML,/No manual attached/);
 await item('[data-manual-find]').onclick();
 assert.match(item('[data-manual-results]').innerHTML,/&lt;Manual>/);
 attach.onclick();await new Promise(setImmediate);
 assert.deepEqual(JSON.parse(requests[2][1].body),{
   platform:'snes',id:'42',source:'My library',library_id:'abc',kind:'archive',identifier:'book'});
 assert.match(content.innerHTML,/Open Archive.org PDF/);
 assert.match(content.innerHTML,/noopener noreferrer/);
 assert.doesNotMatch(content.innerHTML,/<iframe/);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    start = JS.index("function wireGameManual(")
    end = JS.index("RENDER.game=async", start)
    result = subprocess.run([node, "-e", harness + JS[start:end] + checks],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
