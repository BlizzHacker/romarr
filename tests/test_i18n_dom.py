"""The page translator swaps whole UI strings and leaves data alone (#467)."""
import json
import shutil
import subprocess

import pytest

from romarr import i18n, ui

# A tiny DOM: enough for the translator's matches/closest/querySelectorAll.
FIXTURE = r'''
const assert=require('assert');
class Text{constructor(v){this.nodeType=3;this.nodeValue=v;this.parentElement=null;}}
class El{
  constructor(tag,attrs={},kids=[]){
    this.nodeType=1;this.tagName=tag.toUpperCase();this.attrs={};this.childNodes=[];
    this.parentElement=null;this.dataset={};
    for(const [k,v] of Object.entries(attrs)) this.setAttribute(k,v);
    for(const k of kids) this.append(typeof k==='string'?new Text(k):k);
  }
  append(n){n.parentElement=this;this.childNodes.push(n);return n;}
  setAttribute(k,v){this.attrs[k]=String(v);
    if(k.startsWith('data-')) this.dataset[k.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]=String(v);}
  getAttribute(k){return k in this.attrs?this.attrs[k]:null;}
  hasAttribute(k){return k in this.attrs;}
  get classList(){return (this.attrs.class||'').split(/\s+/).filter(Boolean);}
  one(sel){
    if(sel==='*') return true;
    const m=sel.match(/^([a-z0-9]*)((?:\.[\w-]+)*)(\[([\w-]+)\])?$/i);
    if(!m) throw new Error('selector '+sel);
    if(m[1]&&m[1].toUpperCase()!==this.tagName) return false;
    for(const c of (m[2]||'').split('.').filter(Boolean)) if(!this.classList.includes(c)) return false;
    if(m[4]&&!this.hasAttribute(m[4])) return false;
    return true;
  }
  matches(list){
    return list.split(',').some(sel=>{
      const parts=sel.trim().split(/\s+/);
      if(!this.one(parts.pop())) return false;
      let el=this.parentElement;
      while(parts.length){
        while(el&&!el.one(parts[parts.length-1])) el=el.parentElement;
        if(!el) return false;
        parts.pop(); el=el.parentElement;
      }
      return true;
    });
  }
  closest(sel){let el=this;while(el){if(el.matches(sel)) return el;el=el.parentElement;}return null;}
  querySelectorAll(sel){const out=[];const walk=e=>{for(const c of e.childNodes) if(c.nodeType===1){if(c.matches(sel)) out.push(c);walk(c);}};walk(this);return out;}
  get textContent(){return this.childNodes.map(c=>c.nodeType===3?c.nodeValue:c.textContent).join('');}
}
const body=new El('body');
const document={body,documentElement:{lang:''}};
'''


def run(checks):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    start = ui.JS.index("let I18N=")
    end = ui.JS.index("let I18N_OBSERVER;")
    strings = i18n.strings("de")
    script = (FIXTURE + ui.JS[start:end]
              + "\nI18N={language:'de',languages:{},strings:" + json.dumps(strings) + "};\n"
              + checks)
    result = subprocess.run([node, "-"], input=script, encoding="utf-8", capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_ui_text_is_translated_and_data_is_not():
    run(r'''
const save=body.append(new El('button',{class:'btn'},['  Save  ']));
const help=body.append(new El('div',{class:'help'},['Loading settings…']));
const th=body.append(new El('th',{},['Platform']));
const cell=body.append(new El('td',{},['Settings']));
const tile=body.append(new El('div',{class:'tile'},['Games']));
const kept=body.append(new El('div',{'data-no-i18n':''},[new El('button',{},['Save'])]));
const search=body.append(new El('input',{placeholder:'Search',title:'Refresh','aria-label':'Close'}));
const label=body.append(new El('label',{},[new El('input',{type:'checkbox'}),' Enabled']));
applyI18n();
assert.equal(save.childNodes[0].nodeValue,'  Speichern  ');
assert.equal(help.textContent,'Einstellungen werden geladen…');
assert.equal(th.textContent,'Plattform');
assert.equal(cell.textContent,'Settings','table cells are data');
assert.equal(tile.textContent,'Games','tiles are data');
assert.equal(kept.textContent,'Save','data-no-i18n is left alone');
assert.equal(search.getAttribute('placeholder'),'Suchen');
assert.equal(search.getAttribute('title'),'Aktualisieren');
assert.equal(search.getAttribute('aria-label'),'Schließen');
assert.equal(label.textContent,' Aktiviert');
assert.equal(document.documentElement.lang,'de');
''')


def test_switching_back_to_english_restores_the_original_text():
    run(r'''
const b=body.append(new El('button',{},['Cancel']));
const i=body.append(new El('input',{placeholder:'Search'}));
applyI18n();
assert.equal(b.textContent,'Abbrechen');
I18N={language:'en',languages:{},strings:{}};
applyI18n();
assert.equal(b.textContent,'Cancel');
assert.equal(i.getAttribute('placeholder'),'Search');
''')


def test_text_a_page_rewrites_is_translated_afresh():
    run(r'''
const b=body.append(new El('button',{},['Save']));
applyI18n();
assert.equal(b.textContent,'Speichern');
b.childNodes[0].nodeValue='Saved';
applyI18n(b);
assert.equal(b.textContent,'Gespeichert');
b.childNodes[0].nodeValue='Something with no translation';
applyI18n(b);
assert.equal(b.textContent,'Something with no translation');
''')


def test_english_does_no_work_until_a_language_is_chosen():
    run(r'''
I18N={language:'en',languages:{},strings:{}};
I18N_SEEN=false;
const b=body.append(new El('button',{},['Save']));
applyI18n();
assert.equal(b.childNodes[0].__i18nEn,undefined);
''')


def test_every_language_covers_the_common_controls():
    common = ["Save", "Cancel", "Delete", "Search", "Settings", "Refresh",
              "Loading…", "Close", "Platform", "Status", "Add", "Edit"]
    for code in ("de", "es", "fr", "pt", "ja", "zh"):
        catalog = i18n.strings(code)
        assert len(catalog) >= 450, code
        for key in common:
            assert key in catalog, (code, key)


def test_german_general_settings_labels_translate_at_their_dom_entry_points():
    run(r'''
const settings=body.append(new El('h3',{},['Sign in with an identity provider (OIDC)']));
const field=body.append(new El('label',{},['Client secret (confidential clients only)']));
const input=body.append(new El('input',{placeholder:'No enabled qBittorrent client'}));
applyI18n();
assert.equal(settings.textContent,'Über einen Identitätsanbieter anmelden (OIDC)');
assert.equal(field.textContent,'Client-Geheimnis (nur für vertrauliche Clients)');
assert.equal(input.getAttribute('placeholder'),'Kein qBittorrent-Client aktiviert');
''')
