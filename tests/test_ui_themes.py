"""Web UI themes: the format, the shipped gallery, the API and the head script.

This file is also the check every submitted theme goes through: a pull request
that adds ``romarr/themes/<id>.json`` is accepted by CI only when every file
there validates, is named after its id, and is written in canonical form.
"""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from romarr import ui, ui_themes as th
from romarr.app import ROMarr, make_handler

ROOT = Path(__file__).resolve().parent.parent


def good(**over):
    """A valid theme to mutate: the shipped Midnight under a fresh id."""
    theme = json.loads((th.THEME_DIR / "midnight.json").read_text(encoding="utf-8"))
    theme["id"] = "test-theme"
    theme.update(over)
    return theme


# ---- the shipped gallery: every file is a submission CI has to accept ----

THEME_FILES = sorted(th.THEME_DIR.glob("*.json"))


def test_the_gallery_ships_the_three_modes_and_more():
    ids = [t["id"] for t in th.builtin()]
    assert ids[:3] == ["dark", "light", "sepia"]
    assert len(ids) >= 8
    assert len(ids) == len(THEME_FILES)


@pytest.mark.parametrize("path", THEME_FILES, ids=lambda p: p.name)
def test_every_shipped_theme_validates_and_is_canonical(path):
    raw = path.read_bytes()
    theme = th.parse(raw)
    assert theme["id"] == path.stem, "name the file after the theme's id"
    assert raw.decode("utf-8").replace("\r\n", "\n") == th.dumps(theme), (
        f"{path.name} is not in canonical form; run "
        f"python scripts/validate_theme.py --write {path.as_posix()}")


def _css_block(selector_start: str) -> dict[str, str]:
    """The colour tokens a mode block in the stylesheet sets."""
    start = ui.CSS.index(selector_start)
    block = ui.CSS[start:ui.CSS.index("}", start)]
    out = {}
    for m in re.finditer(r"--([a-z0-9-]+):#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", block):
        h = m.group(2).lower()
        out[m.group(1)] = "#" + (h if len(h) == 6 else "".join(c * 2 for c in h))
    return out


@pytest.mark.parametrize("mode,selector", [
    ("dark", ":is(:root,\nhtml:not(.sidebar-ready):has(#fallback-mode-dark"),
    ("light", ':is(:root[data-theme="light"]'),
    ("sepia", ':is(:root[data-theme="sepia"]'),
])
def test_the_mode_themes_match_the_stylesheet(mode, selector):
    # The gallery's Dark/Light/Warm are the stylesheet's own modes written as
    # data. If a mode is retuned in CSS, its file has to follow or the editor
    # starts a copy from colours that are no longer the mode's.
    css = _css_block(selector)
    theme = th.parse((th.THEME_DIR / f"{mode}.json").read_bytes())
    for token in th.TOKENS:
        if token == "accent":
            assert theme["colors"][token] == ui.ACCENTS[0][0]
        else:
            assert theme["colors"][token] == css[token], token


def test_every_token_is_one_the_stylesheet_reads():
    for token in th.TOKENS:
        assert f"var(--{token})" in ui.CSS, token


# ---- the format ----

def test_normalize_lowercases_expands_and_orders():
    theme = good(colors=dict(good()["colors"], accent="#ABC"), name="  Night  ")
    out = th.normalize(theme)
    assert out["colors"]["accent"] == "#aabbcc"
    assert out["name"] == "Night"
    assert list(out) == ["romarr_theme", "id", "name", "author", "description",
                         "base", "radius", "colors"]
    assert list(out["colors"]) == list(th.TOKENS)


def test_optional_fields_default_and_drop_when_blank():
    theme = good(author="", description="")
    del theme["radius"]
    out = th.normalize(theme)
    assert "author" not in out and "description" not in out
    assert out["radius"] == "default"


@pytest.mark.parametrize("change,message", [
    (lambda t: t.update(css="body{display:none}"), "unknown field 'css'"),
    (lambda t: t.update(romarr_theme=2), "romarr_theme must be 1"),
    (lambda t: t.update(id="Has Spaces"), "id must be"),
    (lambda t: t.update(id="../etc"), "id must be"),
    (lambda t: t.pop("name"), "name is required"),
    (lambda t: t.update(name="x" * 41), "longer than 40"),
    (lambda t: t.update(name="<script>"), "may not contain"),
    (lambda t: t.update(description="a{b}"), "may not contain"),
    (lambda t: t.update(base="neon"), "base must be"),
    (lambda t: t.update(radius="12px"), "radius must be"),
    (lambda t: t.update(colors="red"), "colors must be"),
    (lambda t: t["colors"].update(bg="red"), "colors.bg must be a hex"),
    (lambda t: t["colors"].update(bg="url(x)"), "colors.bg must be a hex"),
    (lambda t: t["colors"].update(bg="#000000;color:red"), "colors.bg must be a hex"),
    (lambda t: t["colors"].update(bg="var(--fg)"), "colors.bg must be a hex"),
    (lambda t: t["colors"].pop("dim"), "colors.dim is missing"),
    (lambda t: t["colors"].update(glow="#ffffff"), "unknown colour 'glow'"),
    (lambda t: t["colors"].update(fg="#111111"), "fg on bg is"),
    (lambda t: t["colors"].update(dim="#1a1a1a"), "dim on surface"),
    (lambda t: t.update(base="light"), "background is darker"),
])
def test_bad_themes_are_refused_with_a_reason(change, message):
    theme = copy.deepcopy(good())
    change(theme)
    with pytest.raises(th.ThemeError) as err:
        th.normalize(theme)
    assert any(message in p for p in err.value.problems), err.value.problems


def test_every_problem_is_reported_at_once():
    theme = good(id="BAD", base="neon", radius="huge")
    with pytest.raises(th.ThemeError) as err:
        th.normalize(theme)
    assert len(err.value.problems) == 3


def test_parse_refuses_oversized_and_broken_files():
    with pytest.raises(th.ThemeError, match="at most 8 KB"):
        th.parse(b" " * (th.MAX_BYTES + 1))
    with pytest.raises(th.ThemeError, match="not valid JSON"):
        th.parse(b"{nope")
    with pytest.raises(th.ThemeError, match="JSON object"):
        th.parse(b"[]")


def test_contrast_matches_wcag():
    assert th.contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert th.contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


# ---- the user's own themes ----

def test_save_replaces_by_id_and_keeps_builtin_ids_reserved():
    settings: dict = {}
    first = th.save(settings, good(name="One"))
    settings[th.SETTING_KEY] = first
    second = th.save(settings, good(name="Two"))
    assert [t["name"] for t in second] == ["Two"]
    with pytest.raises(th.ThemeError, match="built-in"):
        th.save(settings, good(id="midnight"))


def test_custom_drops_stored_entries_that_no_longer_validate():
    settings = {th.SETTING_KEY: [good(), good(id="broken", colors={"bg": "red"}), "junk"]}
    assert [t["id"] for t in th.custom(settings)] == ["test-theme"]


def test_the_cap_holds_but_replacing_at_the_cap_does_not_count():
    settings = {th.SETTING_KEY: [good(id=f"t{i:02d}") for i in range(th.MAX_CUSTOM)]}
    with pytest.raises(th.ThemeError, match="at most"):
        th.save(settings, good(id="one-more"))
    assert len(th.save(settings, good(id="t00", name="Again"))) == th.MAX_CUSTOM


def test_delete_needs_an_existing_theme():
    settings = {th.SETTING_KEY: [good()]}
    assert th.delete(settings, "test-theme") == []
    with pytest.raises(KeyError):
        th.delete(settings, "nope")


def test_listing_marks_the_plain_modes():
    out = th.listing({th.SETTING_KEY: [good()]})
    plain = [t["id"] for t in out["builtin"] if t["plain"]]
    assert plain == ["dark", "light", "sepia"]
    assert out["custom"][0]["source"] == "custom"
    assert [t["id"] for t in out["tokens"]] == list(th.TOKENS)


# ---- the API ----

@pytest.fixture
def server(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path / "s.json"
    httpd.shutdown()
    httpd.server_close()


def call(base, path, body=None, key="k"):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST" if data else "GET")
    if key:
        req.add_header("X-Api-Key", key)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_route_lists_checks_saves_persists_and_deletes(server):
    base, data_file = server
    code, out = call(base, "/api/v1/themes")
    assert code == 200 and out["custom"] == []
    assert {t["id"] for t in out["builtin"]} >= {"dark", "light", "sepia", "midnight"}

    code, out = call(base, "/api/v1/themes", {"theme": good(), "check": True})
    assert code == 200 and out["ok"] is True
    assert call(base, "/api/v1/themes")[1]["custom"] == []  # a check saves nothing

    code, out = call(base, "/api/v1/themes", {"theme": good(name="Mine")})
    assert code == 200 and out["saved"]["name"] == "Mine"
    assert out["saved"]["source"] == "custom"
    stored = json.loads(data_file.read_text())["settings"][th.SETTING_KEY]
    assert [t["id"] for t in stored] == ["test-theme"]

    code, out = call(base, "/api/v1/themes", {"id": "test-theme", "delete": True})
    assert code == 200 and out["custom"] == []
    assert call(base, "/api/v1/themes", {"id": "test-theme", "delete": True})[0] == 404


def test_route_refuses_bad_themes_with_every_problem(server):
    base, _ = server
    bad = good(css="x", base="neon")
    code, out = call(base, "/api/v1/themes", {"theme": bad})
    assert code == 400 and len(out["problems"]) == 2
    assert out["error"] == out["problems"][0]
    code, out = call(base, "/api/v1/themes", {"theme": bad, "check": True})
    assert code == 400
    assert call(base, "/api/v1/themes", ["x"])[0] == 400
    assert call(base, "/api/v1/themes", {"theme": "x"})[0] == 400


def test_route_needs_authentication(server):
    base, _ = server
    assert call(base, "/api/v1/themes", key=None)[0] == 401
    assert call(base, "/api/v1/themes", {"theme": good()}, key=None)[0] == 401


# ---- the head script that paints a theme before first paint ----

NODE = shutil.which("node")

HARNESS = r"""
const assert=require('node:assert/strict');
const store={};
globalThis.localStorage={getItem:k=>k in store?store[k]:null,
  setItem:(k,v)=>{store[k]=String(v);},removeItem:k=>{delete store[k];}};
const props={}, attrs={};
globalThis.document={documentElement:{
  style:{setProperty:(k,v)=>{props[k]=v;},removeProperty:k=>{delete props[k];},
         getPropertyValue:k=>props[k]||''},
  setAttribute:(k,v)=>{attrs[k]=String(v);},getAttribute:k=>attrs[k]??null,
  removeAttribute:k=>{delete attrs[k];},dispatchEvent:()=>true}};
globalThis.getComputedStyle=()=>({getPropertyValue:k=>props[k]||'#12141a'});
globalThis.CustomEvent=function(){};
globalThis.matchMedia=()=>({matches:false});
globalThis.window=globalThis;
const PACK=__PACK__;
const boot=()=>{ eval(__BOOT__); };
"""


def run_node(body: str):
    pack = good(id="night", name="Night")
    script = (HARNESS.replace("__PACK__", json.dumps(pack))
              .replace("__BOOT__", json.dumps(ui.THEME_BOOT)) + body)
    out = subprocess.run([NODE, "-"], input=script, encoding="utf-8", capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_boot_applies_a_stored_pack_before_paint_and_mode_buttons_leave_it():
    run_node(r"""
store['romarr.themePack']=JSON.stringify(PACK);
store['romarr.accent']='#5aa2f0';
boot();
assert.equal(attrs['data-theme'],'dark');
assert.equal(attrs['data-theme-pack'],'night');
assert.equal(props['--bg'],'#000000');
assert.equal(props['--accent'],'#5aa2f0');
assert.equal(ROMTHEME.pack().id,'night');
// An accent swatch keeps the theme; a mode button leaves it.
ROMTHEME.set(null,'#f2635f');
assert.equal(attrs['data-theme-pack'],'night');
ROMTHEME.set('light',null);
assert.equal(attrs['data-theme-pack'],undefined);
assert.equal(props['--bg'],undefined);
assert.equal(store['romarr.themePack'],undefined);
assert.equal(attrs['data-theme'],'light');
""")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_boot_refuses_a_tampered_pack_whole():
    run_node(r"""
const bad=JSON.parse(JSON.stringify(PACK));
bad.colors.bg='red;background:url(https://evil.example/x)';
store['romarr.themePack']=JSON.stringify(bad);
boot();
assert.equal(attrs['data-theme-pack'],undefined);
assert.equal(props['--bg'],undefined);
assert.equal(ROMTHEME.setPack(bad),false);
const radius=JSON.parse(JSON.stringify(PACK)); radius.radius='constructor';
assert.equal(ROMTHEME.setPack(radius),true);
assert.equal(props['--r-md'],undefined);
""")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_preview_paints_without_storing_and_end_preview_restores():
    run_node(r"""
boot();
assert.equal(ROMTHEME.preview(PACK),true);
assert.equal(props['--bg'],'#000000');
assert.equal(store['romarr.themePack'],undefined);
ROMTHEME.endPreview();
assert.equal(props['--bg'],undefined);
const round=JSON.parse(JSON.stringify(PACK)); round.radius='round';
ROMTHEME.setPack(round);
assert.equal(props['--r-md'],'16px');
assert.equal(JSON.parse(store['romarr.themePack']).id,'night');
ROMTHEME.setPack(null);
assert.equal(props['--r-md'],undefined);
""")


# ---- the submission path in the repository ----

def test_contributors_have_a_guide_a_form_and_a_validator():
    guide = (ROOT / "docs" / "THEMES.md").read_text(encoding="utf-8")
    for token in th.TOKENS:
        assert f"`{token}`" in guide, token
    form = (ROOT / ".github" / "ISSUE_TEMPLATE" / "theme_submission.yml").read_text(encoding="utf-8")
    assert "romarr_theme" in form
    workflow = (ROOT / ".github" / "workflows" / "themes.yml").read_text(encoding="utf-8")
    assert "romarr/themes/**" in workflow and "validate_theme.py" in workflow
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "validate_theme.py"),
                          *map(str, THEME_FILES)], capture_output=True, text=True,
                         cwd=ROOT, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr


def test_the_validator_reports_a_bad_file(tmp_path):
    bad = tmp_path / "oops.json"
    bad.write_text(json.dumps(good(id="other")), encoding="utf-8")
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "validate_theme.py"), str(bad)],
                         capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert out.returncode == 1
    assert "oops.json" in out.stdout and "file name" in out.stdout


# ---- the Themes page, run in Node against a stub page ----

def _themes_slice() -> str:
    start = ui.JS.index("// --- Themes ---")
    return ui.JS[start:ui.JS.index("/* ---------------- theme control", start)]


PAGE_HARNESS = r"""
const assert=require('node:assert/strict');
const els={};
const el=sel=>els[sel]||(els[sel]={sel,innerHTML:'',hidden:true,value:'',
  querySelectorAll:()=>[],scrollIntoView(){},addEventListener(){}});
const $=sel=>el(sel);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let activePage='themes', pageVersion=1;
const toasts=[]; const toast=m=>toasts.push(m);
const RENDER={};
const calls=[];
let PACK=null;
const ROMTHEME={pack:()=>PACK,mode:()=>'dark',accent:()=>'#f2a33c',
  endPreview(){calls.push('end');},preview(p){calls.push(['preview',p.id]);return true;},
  setPack(p){calls.push(['pack',p&&p.id]);PACK=p;return true;},
  set(m,a){calls.push(['set',m,a]);}};
const LISTING=__LISTING__;
const j=async()=>LISTING;
globalThis.fetch=async(u,o)=>({ok:true,json:async()=>({ok:true})});
__SLICE__
"""


def run_page(body: str):
    listing = th.listing({th.SETTING_KEY: [good(name='Mine & "x"')]})
    script = (PAGE_HARNESS.replace("__LISTING__", json.dumps(listing))
              .replace("__SLICE__", _themes_slice()) + body)
    out = subprocess.run([NODE, "-"], input=script, encoding="utf-8", capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_themes_page_lists_every_theme_and_marks_the_active_mode():
    run_page(r"""
(async()=>{
  await RENDER.themes();
  const html=$('#page').innerHTML;
  for(const t of [...LISTING.builtin,...LISTING.custom]) assert.ok(html.includes(esc(t.name)),t.name);
  // Dark is the plain mode in use, so its card is the active one.
  assert.equal((html.match(/>Active</g)||[]).length,1);
  assert.ok(html.indexOf('>Active<')<html.indexOf('<h4>Light'));
  assert.ok(html.includes('Mine &amp; &quot;x&quot;')&&!html.includes('Mine & "x"'));
  // Only the user's own theme can be deleted.
  assert.equal((html.match(/data-tdel=/g)||[]).length,1);
  assert.ok(html.includes('theme_submission.yml'));
  // Each preview paints only validated hex colours into its own style.
  for(const m of html.matchAll(/style="([^"]*)"/g))
    if(m[1].includes('--tp-')) assert.match(m[1],/^(--tp-[a-z0-9-]+:#[0-9a-f]{6};?)+$/);
  assert.deepEqual(calls[0],'end');
})().catch(e=>{console.error(e);process.exit(1);});
""")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_late_listing_does_not_paint_over_another_page():
    run_page(r"""
(async()=>{
  const p=RENDER.themes();
  activePage='queue';
  await p;
  assert.equal($('#page').innerHTML,'');
})().catch(e=>{console.error(e);process.exit(1);});
""")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_applying_a_plain_mode_uses_the_mode_and_a_pack_uses_the_pack():
    run_page(r"""
(async()=>{
  await RENDER.themes();
  const light=LISTING.builtin.find(t=>t.id==='light');
  const night=LISTING.builtin.find(t=>t.id==='midnight');
  themeApply(light);
  assert.deepEqual(calls.find(c=>c[0]==='set'),['set','light','#f2a33c']);
  themeApply(night);
  assert.deepEqual(calls.find(c=>c[0]==='pack'),['pack','midnight']);
  assert.equal(themeSlug('My Cool Theme!'),'my-cool-theme');
  assert.equal(themeSlug('!'),'my-theme');
  const file=themeFile(Object.assign({},night,{source:'builtin',plain:false}));
  assert.deepEqual(Object.keys(file),['romarr_theme','id','name','author','description','base','radius','colors']);
})().catch(e=>{console.error(e);process.exit(1);});
""")
