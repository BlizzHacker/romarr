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
from datetime import date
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
    assert ids[:4] == ["sauron", "dark", "light", "sepia"]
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
globalThis.__ROMARR_NOW__='2026-12-25';
globalThis.__ROMARR_TZ__='America/New_York';
boot();
assert.equal(ROMTHEME.isSeasonal(),true);
assert.equal(attrs['data-theme-pack'],'seasonal-christmas');
const initial=ROMTHEME.pack();
assert.equal(ROMTHEME.preview(PACK),true);
assert.equal(props['--bg'],'#000000');
assert.equal(store['romarr.themePack'],undefined);
ROMTHEME.endPreview();
assert.equal(attrs['data-theme-pack'],initial.id);
assert.equal(props['--bg'],initial.colors.bg);
const round=JSON.parse(JSON.stringify(PACK)); round.radius='round';
ROMTHEME.setPack(round);
assert.equal(ROMTHEME.isSeasonal(),false);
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


# ---- fonts, looks and textures (1.30) ----

def test_font_look_and_texture_are_words_from_a_list_and_defaults_are_left_out():
    theme = th.normalize(good(font="mono", style="bevel", texture="grid"))
    assert (theme["font"], theme["style"], theme["texture"]) == ("mono", "bevel", "grid")
    assert list(theme) == ["romarr_theme", "id", "name", "author", "description",
                           "base", "radius", "font", "style", "texture", "colors"]
    plain = th.normalize(good(font="system", style="flat", texture="none"))
    assert not {"font", "style", "texture"} & set(plain), "defaults stay out of the file"
    with pytest.raises(th.ThemeError) as exc:
        th.normalize(good(font="Comic Sans", style="url(x)", texture=1))
    joined = " ".join(exc.value.problems)
    assert "font must be one of" in joined and "style must be one of" in joined
    assert "texture must be one of" in joined


def test_every_word_has_a_rule_in_the_stylesheet():
    for field, words in th.CHOICES.items():
        for word in words[1:]:
            assert f'[data-theme-{field}="{word}"]' in ui.CSS, (field, word)


def test_the_stylesheet_steps_aside_for_system_settings():
    for query in ("prefers-reduced-transparency:reduce", "prefers-contrast:more",
                  "pointer:coarse"):
        assert query in ui.CSS
    # Safari before 18 only knows the prefixed blur.
    assert "-webkit-backdrop-filter:blur(16px)" in ui.CSS
    # System fonts only: a theme never makes the page download anything.
    theme_css = ui.CSS[ui.CSS.index('[data-theme-font="rounded"]'):]
    assert "@font-face" not in theme_css and "url(" not in theme_css


def test_a_readability_problem_names_a_colour_that_passes():
    bad = good()
    bad["colors"]["dim"] = "#202226"
    with pytest.raises(th.ThemeError) as exc:
        th.normalize(bad)
    (problem,) = exc.value.problems
    hint = re.search(r"try (#[0-9a-f]{6}) for dim", problem).group(1)
    assert th.contrast(hint, bad["colors"]["surface"]) >= 3.0
    fixed, changed = th.autofix(bad)
    assert changed == ["dim"] and fixed["colors"]["dim"] == hint
    # Same hue: only the lightness moved.
    import colorsys
    h1 = colorsys.rgb_to_hls(*(c / 255 for c in th._rgb(bad["colors"]["dim"])))[0]
    h2 = colorsys.rgb_to_hls(*(c / 255 for c in th._rgb(hint)))[0]
    assert abs(h1 - h2) < 0.02


def test_autofix_walks_darker_on_light_themes_and_leaves_good_themes_alone():
    light = json.loads((th.THEME_DIR / "light.json").read_text(encoding="utf-8"))
    light["colors"]["fg-2"] = "#c8ccd4"
    fixed, changed = th.autofix(light)
    assert changed == ["fg-2"]
    assert th.luminance(fixed["colors"]["fg-2"]) < th.luminance("#c8ccd4")
    assert th.autofix(good()) == (th.normalize(good()), [])
    # Anything but contrast is still the author's to fix.
    with pytest.raises(th.ThemeError):
        th.autofix(good(base="neon"))


def test_api_fix_returns_the_readable_theme_without_saving(server):
    base, _ = server
    bad = good()
    bad["colors"]["fg-2"] = "#303030"
    code, out = call(base, "/api/v1/themes", {"theme": bad, "fix": True})
    assert code == 200 and out["changed"] == ["fg-2"]
    assert th.normalize(out["theme"]) == out["theme"]
    assert call(base, "/api/v1/themes")[1]["custom"] == []
    assert call(base, "/api/v1/themes", {"theme": good(base="x"), "fix": True})[0] == 400


def test_listing_names_the_choices():
    out = th.listing({})
    assert [c["id"] for c in out["choices"]["style"]] == list(th.STYLES)
    assert out["choices"]["font"][0] == {"id": "system", "label": "System"}


@pytest.mark.parametrize("path", THEME_FILES, ids=lambda p: p.name)
def test_every_theme_draws_a_well_formed_preview(path):
    import xml.etree.ElementTree as ET
    svg = th.preview_svg(th.parse(path.read_bytes()))
    ET.fromstring(svg)
    assert "<script" not in svg and "href" not in svg


def test_the_preview_escapes_the_name():
    svg = th.preview_svg(th.normalize(good(name="Tom & Jerry")))
    assert "Tom &amp; Jerry" in svg and "Tom & Jerry" not in svg


def test_ink_and_accent_text_match_the_head_script():
    assert th.ink("#f2a33c") == "#141414" and th.ink("#000080") == "#ffffff"
    walked = th.accent_text("#000080", "#12141a")
    assert th.contrast(walked, "#12141a") >= 4.5


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_boot_paints_the_words_and_refuses_an_unknown_one():
    run_node(r"""
const p=JSON.parse(JSON.stringify(PACK));
p.font='mono'; p.style='glass'; p.texture='glow';
store['romarr.themePack']=JSON.stringify(p);
boot();
assert.equal(attrs['data-theme-font'],'mono');
assert.equal(attrs['data-theme-style'],'glass');
assert.equal(attrs['data-theme-texture'],'glow');
// Leaving the theme puts every word back to its default.
ROMTHEME.set('light',null);
assert.equal(attrs['data-theme-font'],'system');
assert.equal(attrs['data-theme-style'],'flat');
assert.equal(attrs['data-theme-texture'],'none');
// A pack without the words gets the defaults; a word off the list is refused.
assert.equal(ROMTHEME.setPack(PACK),true);
assert.equal(attrs['data-theme-style'],'flat');
const bad=JSON.parse(JSON.stringify(PACK)); bad.style='url(x)';
assert.equal(ROMTHEME.setPack(bad),false);
const proto=JSON.parse(JSON.stringify(PACK)); proto.font='constructor';
assert.equal(ROMTHEME.setPack(proto),false);
""")


# ---- the submission check that replies on an issue ----

def _issue_check():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import check_theme_issue
    finally:
        sys.path.pop(0)
    return check_theme_issue


def _issue(theme) -> str:
    text = theme if isinstance(theme, str) else json.dumps(theme, indent=2)
    return ("### Theme file\n\n```json\n" + text + "\n```\n\n### Screenshot\n\n"
            "_No response_\n\n### Before submitting\n\n- [X] I made this theme\n")


def test_issue_check_passes_a_good_theme_with_the_file_to_add():
    check = _issue_check()
    out = check.comment(_issue(good(id="sunrise", style="neon")))
    assert out.startswith(check.MARKER)
    assert "passes every check" in out and "romarr/themes/sunrise.json" in out
    assert th.dumps(th.normalize(good(id="sunrise", style="neon"))).rstrip() in out
    assert "`#000000`" in out  # the colour table GitHub draws swatches for


def test_issue_check_offers_the_readable_version_when_only_contrast_is_off():
    check = _issue_check()
    bad = good(id="sunrise")
    bad["colors"]["dim"] = "#202226"
    out = check.comment(_issue(bad))
    assert "needs a change" in out and "try #" in out
    fixed, _ = th.autofix(bad)
    assert th.dumps(fixed).rstrip() in out


def test_issue_check_refuses_a_builtin_id_and_never_echoes_backticks():
    check = _issue_check()
    assert "already a built-in theme" in check.comment(_issue(good(id="midnight")))
    hostile = '{"romarr_theme": 1, "`@everyone` [x](https://evil.example)": 1}'
    out = check.comment(_issue(hostile))
    body = out.split("```text", 1)[1].split("```", 1)[0]
    assert "`" not in body and "unknown field" in body
    fenced = check.comment(_issue('{"a```": 1}'))
    assert fenced.count("```") % 2 == 0
    assert "not valid JSON" in check.comment("### Theme file\n\nnothing here")


def test_issue_check_reads_the_event_file(tmp_path, capsys):
    check = _issue_check()
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"issue": {"body": _issue(good(id="sunrise"))}}),
                     encoding="utf-8")
    assert check.main([str(event)]) == 0
    assert "passes every check" in capsys.readouterr().out


def test_issue_workflow_keeps_issue_text_out_of_the_shell():
    flow = (ROOT / ".github" / "workflows" / "theme-submission.yml").read_text(encoding="utf-8")
    assert "permissions: {}" in flow and "issues: write" in flow
    assert "persist-credentials: false" in flow
    run_blocks = re.findall(r"run: \|?\n?(.*?)(?=\n      - |\Z)", flow, re.S)
    for block in run_blocks:
        assert "github.event.issue" not in block, block
    form = (ROOT / ".github" / "ISSUE_TEMPLATE" / "theme_submission.yml").read_text(encoding="utf-8")
    assert "id: theme" in form and "Theme file" in form
    assert 'title: "Theme: "' in form


def test_validator_fixes_and_draws_previews(tmp_path):
    bad = good(id="faint")
    bad["colors"]["dim"] = "#202226"
    path = tmp_path / "faint.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    script = str(ROOT / "scripts" / "validate_theme.py")
    out = subprocess.run([sys.executable, script, str(path)], capture_output=True,
                         text=True, cwd=ROOT, timeout=60)
    assert out.returncode == 1 and "try #" in out.stdout and "THEMES.md" in out.stdout
    out = subprocess.run([sys.executable, script, "--fix", "--preview", str(tmp_path / "pv"),
                          str(path)], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert out.returncode == 0, out.stdout
    assert th.parse(path.read_bytes())["id"] == "faint"
    assert (tmp_path / "pv" / "faint.svg").read_text().startswith("<svg")


def test_the_template_is_a_complete_valid_theme():
    raw = json.loads((ROOT / "docs" / "theme-template.json").read_text(encoding="utf-8"))
    assert set(raw) == set(th.FIELDS)
    assert set(raw["colors"]) == set(th.TOKENS)
    th.normalize(raw)


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_share_offers_copy_and_a_prefilled_submission():
    run_page(r"""
(async()=>{
  await RENDER.themes();
  const html=$('#page').innerHTML;
  assert.ok(html.includes('data-tshare='));
  assert.ok(!html.includes('data-tdown='));
  const t=LISTING.builtin.find(x=>x.id==='midnight');
  themeShare(t);
  const share=$('#t-share').innerHTML;
  assert.equal($('#t-share').hidden,false);
  const url=themeSubmitUrl(t);
  assert.ok(url.startsWith(THEMES_SUBMIT+'&title=Theme%3A%20Midnight&theme='));
  const filled=decodeURIComponent(url.split('&theme=')[1]);
  assert.deepEqual(JSON.parse(filled),themeFile(t));
  assert.ok(share.includes(esc(url)));
  assert.ok(share.includes('t-share-copy')&&share.includes('readonly'));
  // Words at their default stay out of the file; others go in, in order.
  const words=themeFile(Object.assign({},t,{font:'mono',style:'flat',texture:'grid'}));
  assert.deepEqual(Object.keys(words),['romarr_theme','id','name','author','description','base','radius','font','texture','colors']);
  // A huge theme falls back to the empty form rather than a broken link.
  assert.equal(themeSubmitUrl(Object.assign({},t,{name:'x'.repeat(9000)})),THEMES_SUBMIT);
})().catch(e=>{console.error(e);process.exit(1);});
""")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_copy_falls_back_when_the_clipboard_is_not_there():
    run_page(r"""
(async()=>{
  globalThis.window={isSecureContext:false};
  globalThis.navigator={};
  let selected=false, copied=false;
  globalThis.document={execCommand:c=>{copied=c==='copy';return true;}};
  const box={focus(){},select(){selected=true;}};
  assert.equal(await themeCopy('{}',box),true);
  assert.ok(selected&&copied);
  globalThis.document={execCommand:()=>false};
  assert.equal(await themeCopy('{}',box),false);
  assert.equal(toasts.at(-1),'Select the text and copy it');
})().catch(e=>{console.error(e);process.exit(1);});
""")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_gallery_filters_and_tags():
    run_page(r"""
(async()=>{
  await RENDER.themes();
  let html=$('#page').innerHTML;
  assert.ok(html.includes('data-tfilter="yours"'));
  assert.ok(html.includes('<span>Frosted glass</span>'));
  THEME_ED.filter='light';
  await RENDER.themes();
  html=$('#page').innerHTML;
  assert.ok(html.includes('<h4>Paperback'));
  assert.ok(!html.includes('<h4>Midnight'));
  THEME_ED.filter='yours';
  await RENDER.themes();
  html=$('#page').innerHTML;
  assert.equal((html.match(/class="pcard theme-card/g)||[]).length,1);
})().catch(e=>{console.error(e);process.exit(1);});
""")


def test_issue_check_reads_a_fenced_theme_with_backticks_inside():
    check = _issue_check()
    body = ("### Theme name\n\nX\n\n### Theme file\n\n```json\n"
            '{"romarr_theme": 1, "a```b": 1}\n```\n\n### Notes\n\n_No response_\n')
    assert check.theme_text(body) == '{"romarr_theme": 1, "a```b": 1}'


# ---- global location-aware seasonal themes ----

def test_seasonal_themes_are_all_shipped_and_marked_in_listing():
    packs = th.seasonal_packs()
    assert set(packs) == set(th.SEASONAL_IDS)
    out = th.listing({})
    seasonal_in_listing = [t["id"] for t in out["builtin"] if t["seasonal"]]
    assert set(seasonal_in_listing) == set(th.SEASONAL_IDS)
    assert not any(t["seasonal"] for t in out["builtin"] if t["id"] in ("sauron", "dark", "light", "sepia"))
    assert out["seasonal"]["ids"] == list(th.SEASONAL_IDS)
    assert out["seasonal"]["regions"] == list(th.SEASON_REGIONS)
    assert out["seasonal"]["current"]["id"] in th.SEASONAL_IDS
    bundle = th.seasonal_bundle()
    assert set(bundle["packs"]) == set(th.SEASONAL_IDS)


def test_seasonal_calendar_global_holidays_and_hemisphere_inversion():
    # Christmas applies globally across both hemispheres on Dec 25.
    for tz in ("America/New_York", "Australia/Sydney", "Asia/Tokyo",
               "Asia/Kolkata", "Africa/Johannesburg", "UTC"):
        info = th.seasonal_info(date(2026, 12, 25), tz_name=tz)
        assert info["id"] == "seasonal-christmas", tz
        assert info["occasion"] == "Christmas"
        assert info["scope"] == "global"

    # New Year wraps across year boundary globally.
    assert th.seasonal_info(date(2026, 12, 31), tz_name="America/Chicago")["id"] == "seasonal-new-year"
    assert th.seasonal_info(date(2027, 1, 1), tz_name="Australia/Sydney")["id"] == "seasonal-new-year"

    # Halloween applies globally Oct 24 - Nov 1 (outside South Asian Diwali overlap).
    assert th.seasonal_info(date(2026, 10, 31), tz_name="America/New_York")["id"] == "seasonal-halloween"
    assert th.seasonal_info(date(2026, 10, 31), tz_name="Australia/Sydney")["id"] == "seasonal-halloween"

    # Meteorological seasons invert between Northern and Southern Hemispheres.
    assert th.seasonal_info(date(2026, 1, 15), tz_name="America/New_York")["id"] == "seasonal-winter"
    assert th.seasonal_info(date(2026, 1, 15), tz_name="Australia/Sydney")["id"] == "seasonal-summer"
    assert th.seasonal_info(date(2026, 1, 15), tz_name="America/Sao_Paulo")["id"] == "seasonal-summer"
    assert th.seasonal_info(date(2026, 1, 15), tz_name="Africa/Johannesburg")["id"] == "seasonal-summer"
    for south_tz in ("America/Coyhaique", "America/Eirunepe", "Asia/Pontianak", "Pacific/Enderbury"):
        assert th.seasonal_info(date(2026, 1, 15), tz_name=south_tz)["id"] == "seasonal-summer", south_tz
    assert th.seasonal_info(date(2026, 1, 15), tz_name="UTC", locale="en-AU")["id"] == "seasonal-summer"
    assert th.seasonal_info(date(2026, 7, 15), tz_name="Europe/London")["id"] == "seasonal-summer"
    assert th.seasonal_info(date(2026, 7, 15), tz_name="Pacific/Auckland")["id"] == "seasonal-winter"
    assert th.seasonal_info(date(2026, 7, 15), tz_name="UTC", dst_south=True)["id"] == "seasonal-winter"
    assert th.seasonal_info(date(2026, 4, 20), tz_name="America/Chicago")["id"] == "seasonal-spring"
    assert th.seasonal_info(date(2026, 4, 20), tz_name="Australia/Melbourne")["id"] == "seasonal-autumn"
    assert th.seasonal_info(date(2026, 10, 10), tz_name="Europe/Berlin")["id"] == "seasonal-autumn"
    assert th.seasonal_info(date(2026, 10, 10), tz_name="America/Argentina/Buenos_Aires")["id"] == "seasonal-spring"

    # Explicit hemisphere override wins over auto-detection.
    over = th.seasonal_info(date(2026, 7, 15), tz_name="America/New_York", region="southern")
    assert over["id"] == "seasonal-winter" and over["hemisphere"] == "southern"
    assert over["detected_hemisphere"] == "northern"


def test_seasonal_calendar_regional_festivals():
    # Lunar New Year 2026-02-17 in East & SE Asia, regular season elsewhere.
    for tz in ("Asia/Tokyo", "Asia/Shanghai", "Asia/Seoul", "Asia/Hovd",
               "Asia/Singapore", "Asia/Ho_Chi_Minh", "Asia/Pontianak"):
        assert th.seasonal_info(date(2026, 2, 17), tz_name=tz)["id"] == "seasonal-lunar-new-year", tz
    assert th.seasonal_info(date(2026, 2, 16), tz_name="Asia/Taipei")["id"] == "seasonal-lunar-new-year"
    assert th.seasonal_info(date(2026, 2, 22), tz_name="UTC", locale="zh-TW")["id"] == "seasonal-lunar-new-year"
    assert th.seasonal_info(date(2026, 2, 17), tz_name="America/New_York")["id"] == "seasonal-winter"
    assert th.seasonal_info(date(2026, 2, 17), tz_name="Australia/Sydney")["id"] == "seasonal-summer"

    # Sakura bloom Mar 20 - Apr 15 in East Asia (including BCP-47 extension tags).
    assert th.seasonal_info(date(2026, 4, 2), tz_name="Asia/Tokyo")["id"] == "seasonal-sakura"
    assert th.seasonal_info(date(2026, 4, 2), tz_name="Asia/Seoul")["id"] == "seasonal-sakura"
    assert th.seasonal_info(date(2026, 4, 2), tz_name="UTC", locale="ja-JP")["id"] == "seasonal-sakura"
    assert th.seasonal_info(date(2026, 4, 2), tz_name="UTC", locale="ja-u-ca-japanese")["id"] == "seasonal-sakura"
    assert th.seasonal_info(date(2026, 4, 2), tz_name="America/New_York")["id"] == "seasonal-spring"

    # Diwali in South Asia (2026-11-08, 2027-10-29 overriding Halloween, 2039-11-15 Adhika Masa year).
    assert th.seasonal_info(date(2026, 11, 8), tz_name="Asia/Kolkata")["id"] == "seasonal-diwali"
    assert th.seasonal_info(date(2026, 11, 8), tz_name="Asia/Singapore")["id"] == "seasonal-diwali"
    assert th.seasonal_info(date(2026, 11, 8), tz_name="UTC", locale="hi-IN")["id"] == "seasonal-diwali"
    assert th.seasonal_info(date(2027, 10, 29), tz_name="Asia/Kolkata")["id"] == "seasonal-diwali"
    assert th.seasonal_info(date(2027, 10, 29), tz_name="America/New_York")["id"] == "seasonal-halloween"
    assert th.seasonal_info(date(2039, 11, 15), tz_name="Asia/Kolkata")["id"] == "seasonal-diwali"
    assert th.seasonal_info(date(2039, 10, 17), tz_name="Asia/Kolkata")["id"] == "seasonal-autumn"


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_boot_applies_christmas_on_dec_25_and_rotates_by_location():
    run_node(r"""
// Verify offline privacy: seasonal resolution must never call network or geolocation APIs.
let netCalls=0, geoCalls=0;
globalThis.fetch=()=>{ netCalls++; throw new Error('unexpected fetch'); };
globalThis.XMLHttpRequest=function(){ netCalls++; throw new Error('unexpected xhr'); };
Object.defineProperty(globalThis,'navigator',{configurable:true,value:{
  language:'en-US',
  geolocation:{
    getCurrentPosition(){ geoCalls++; throw new Error('unexpected geolocation'); },
    watchPosition(){ geoCalls++; throw new Error('unexpected geolocation'); }
  }
}});
const docListeners={};
globalThis.document.hidden=false;
globalThis.document.addEventListener=(ev,fn)=>{ (docListeners[ev]||(docListeners[ev]=[])).push(fn); };

// 1. Dec 25 defaults to Christmas Hearth everywhere without writing storage.
globalThis.__ROMARR_NOW__='2026-12-25';
globalThis.__ROMARR_TZ__='America/New_York';
boot();
assert.equal(ROMTHEME.isSeasonal(),true);
assert.equal(attrs['data-theme-pack'],'seasonal-christmas');
assert.equal(ROMTHEME.pack().name,'Christmas Hearth');
assert.equal(ROMTHEME.seasonal().occasion,'Christmas');
assert.equal(store['romarr.theme'],undefined);
assert.equal(store['romarr.accent'],undefined);
assert.equal(store['romarr.themePack'],undefined);

// 1b. Calendar rollover on an open implicit-default tab refreshes the active pack,
//     while keeping an active editor preview intact until endPreview().
globalThis.__ROMARR_NOW__='2026-12-27';
assert.equal(ROMTHEME.seasonal().id,'seasonal-winter');
assert.equal(attrs['data-theme-pack'],'seasonal-winter');
assert.equal(ROMTHEME.preview(PACK),true);
assert.equal(attrs['data-theme-pack'],'night');
globalThis.__ROMARR_NOW__='2026-12-31';
(docListeners.visibilitychange||[]).forEach(fn=>fn());
assert.equal(attrs['data-theme-pack'],'night');
ROMTHEME.endPreview();
assert.equal(attrs['data-theme-pack'],'seasonal-new-year');
// Cross-tab storage write disables implicit seasonal repaints immediately.
store['romarr.theme']='light';
globalThis.__ROMARR_NOW__='2026-07-15';
(docListeners.visibilitychange||[]).forEach(fn=>fn());
assert.equal(ROMTHEME.isSeasonal(),false);
assert.equal(attrs['data-theme-pack'],'seasonal-new-year');
ROMTHEME.setSeasonRegion('southern');
assert.equal(attrs['data-theme-pack'],'seasonal-new-year');
ROMTHEME.setSeasonRegion('auto');
delete store['romarr.theme'];
globalThis.__ROMARR_NOW__='2026-12-25';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-christmas');

// 2. Southern Hemisphere gets Christmas on Dec 25, Winter on Jul 15.
globalThis.__ROMARR_TZ__='Australia/Sydney';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-christmas');
assert.equal(ROMTHEME.seasonal().hemisphere,'southern');

globalThis.__ROMARR_NOW__='2026-07-15';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-winter');
assert.equal(ROMTHEME.seasonal().occasion,'Winter');

// 3. Northern Hemisphere gets Summer on Jul 15, and hemisphere override flips live.
globalThis.__ROMARR_TZ__='America/New_York';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-summer');
assert.equal(ROMTHEME.setSeasonRegion('southern'),'southern');
assert.equal(store['romarr.seasonRegion'],'southern');
assert.equal(attrs['data-theme-pack'],'seasonal-winter');
assert.equal(ROMTHEME.isSeasonal(),true);
assert.equal(store['romarr.themePack'],undefined);
// Unknown region values reset cleanly to auto.
assert.equal(ROMTHEME.setSeasonRegion('mars'),'auto');
assert.equal(store['romarr.seasonRegion'],undefined);
assert.equal(attrs['data-theme-pack'],'seasonal-summer');

// 4. Regional festivals in East & South Asia.
globalThis.__ROMARR_NOW__='2026-02-17';
globalThis.__ROMARR_TZ__='Asia/Tokyo';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-lunar-new-year');

globalThis.__ROMARR_NOW__='2026-04-02';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-sakura');

globalThis.__ROMARR_NOW__='2026-11-08';
globalThis.__ROMARR_TZ__='Asia/Kolkata';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-diwali');

// 5. Locale fallback when timezone is UTC (including BCP-47 extension tags).
globalThis.__ROMARR_NOW__='2026-01-15';
globalThis.__ROMARR_TZ__='UTC';
globalThis.__ROMARR_LOCALE__='en-NZ';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-summer');

globalThis.__ROMARR_NOW__='2026-04-02';
globalThis.__ROMARR_LOCALE__='ja-u-ca-japanese';
boot();
assert.equal(attrs['data-theme-pack'],'seasonal-sakura');

// 6. Explicit user theme stays untouched on Christmas, and useSeasonal() restores it.
globalThis.__ROMARR_NOW__='2026-12-25';
globalThis.__ROMARR_TZ__='America/New_York';
store['romarr.theme']='light';
store['romarr.accent']='#5aa2f0';
boot();
assert.equal(ROMTHEME.isSeasonal(),false);
assert.equal(attrs['data-theme'],'light');
assert.equal(attrs['data-theme-pack'],undefined);
assert.equal(ROMTHEME.useSeasonal(),true);
assert.equal(ROMTHEME.isSeasonal(),true);
assert.equal(attrs['data-theme-pack'],'seasonal-christmas');
assert.equal(store['romarr.theme'],undefined);
assert.equal(store['romarr.themePack'],undefined);
assert.equal(netCalls,0);
assert.equal(geoCalls,0);
""")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_themes_page_shows_seasonal_controls_and_seasonal_filter():
    run_page(r"""
(async()=>{
  let region='auto', seasonalOn=true;
  ROMTHEME.isSeasonal=()=>seasonalOn;
  ROMTHEME.seasonRegion=()=>region;
  ROMTHEME.seasonal=()=>({id:'seasonal-christmas',name:'Christmas Hearth',
    occasion:'Christmas',scope:'global',hemisphere:region==='southern'?'southern':'northern',
    detectedHemisphere:'northern',region,active:seasonalOn});
  ROMTHEME.setSeasonRegion=r=>{region=r;calls.push(['region',r]);return r;};
  ROMTHEME.useSeasonal=()=>{seasonalOn=true;calls.push(['useSeasonal']);return true;};
  PACK=LISTING.builtin.find(t=>t.id==='seasonal-christmas');

  await RENDER.themes();
  let html=$('#page').innerHTML;
  assert.ok(html.includes('id="t-seasonal"'));
  assert.ok(html.includes('Christmas Hearth'));
  assert.ok(html.includes('data-tfilter="seasonal"'));
  assert.ok(html.includes('Pin theme'));
  assert.equal((html.match(/>Active</g)||[]).length,1);

  // Filter to seasonal themes only.
  THEME_ED.filter='seasonal';
  await RENDER.themes();
  html=$('#page').innerHTML;
  assert.equal((html.match(/class="pcard theme-card/g)||[]).length,10);
  assert.ok(html.includes('<h4>Christmas Hearth'));
  assert.ok(!html.includes('<h4>Midnight'));

  // When a manual theme is active, the Use seasonal default button appears.
  seasonalOn=false;
  PACK=LISTING.builtin.find(t=>t.id==='midnight');
  THEME_ED.filter='all';
  await RENDER.themes();
  html=$('#page').innerHTML;
  assert.ok(html.includes('id="t-season-use"'));
  $('#t-season-use').onclick();
  assert.ok(calls.some(c=>Array.isArray(c)&&c[0]==='useSeasonal'));
  $('#t-season-region').value='southern';
  $('#t-season-region').onchange();
  assert.ok(calls.some(c=>Array.isArray(c)&&c[0]==='region'&&c[1]==='southern'));
})().catch(e=>{console.error(e);process.exit(1);});
""")
