"""Every click gets an answer: progress, the real result, or why it failed."""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from romarr.ui import APP_BOOT, CSS, JS

HARNESS = r"""
const assert=require('node:assert/strict');
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let toasts=[], sends=[], listeners={};
let activePage='blocklist', pageVersion=1;
const toast=message=>toasts.push(message);
const makeButton=(textContent='Search')=>({textContent,disabled:false,children:[],flags:new Set(),
  setAttribute(name){this.flags.add(name);},removeAttribute(name){this.flags.delete(name);},
  get pending(){return this.flags.has('data-pending');},closest(){return this;}});
const win={fetch:url=>new Promise((resolve,reject)=>sends.push({url,resolve,reject})),
  addEventListener:(type,fn)=>{listeners[type]=fn;},
  MutationObserver:class{constructor(tell){this.tell=tell;}observe(){observers.add(this);}
    disconnect(){observers.delete(this);}}};
const observers=new Set();
const pageShows=textContent=>[...observers].forEach(o=>o.tell([{addedNodes:[{textContent}],target:{nodeType:1}}]));
const doc={body:{},addEventListener:(type,fn)=>{listeners[type]=fn;}};
const click=(button,handler)=>{listeners.click({target:button});return handler?.();};
const reply=(body,ok=true)=>({ok,json:async()=>JSON.parse(body)});
// Node reports what the browser would send to `unhandledrejection`.
process.on('unhandledRejection',reason=>listeners.unhandledrejection({reason}));
"""


def run(checks: str) -> None:
    """Run async `checks` in Node against the shipped feedback helpers."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to drive the click feedback")
    start = JS.index("async function outcome(")
    end = JS.index("/* ---------------- sidebar", start)
    script = (HARNESS + JS[start:end] + "answerClicks(win,doc);(async()=>{" + checks
              + ";console.log('checks finished');})().catch(error=>{console.error(error);process.exit(1);});")
    result = subprocess.run([node, "-e", script], check=False, capture_output=True,
                            text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stderr
    # Node exits 0 when an awaited promise never settles.
    assert "checks finished" in result.stdout, "the checks stopped part way"


def test_a_slow_click_marks_its_button_until_every_answer_is_in():
    run(r"""
      const button=makeButton();
      click(button,()=>{win.fetch('/a');win.fetch('/b');});
      assert.equal(button.pending,false,'a quick answer must not flicker');
      await wait(350); assert.equal(button.pending,true);
      sends[0].resolve(reply('{}')); await wait(5); assert.equal(button.pending,true);
      sends[1].resolve(reply('{}')); await wait(5); assert.equal(button.pending,false);
      click(button,()=>win.fetch('/c')); sends[2].resolve(reply('{}'));
      await wait(350); assert.equal(button.pending,false);
      assert.deepEqual(toasts,[]);
    """)


def test_a_page_that_shows_its_own_progress_gets_no_second_sign():
    run(r"""
      const button=makeButton();
      click(button,()=>{pageShows('Searching indexers…');win.fetch('/a');});
      await wait(350); assert.equal(button.pending,false);
      sends[0].resolve(reply('{}')); await wait(5); assert.equal(observers.size,0);
      // Progress text that arrives late takes over from the ring.
      click(button,()=>{pageShows('3 games');win.fetch('/b');});
      await wait(350); assert.equal(button.pending,true);
      pageShows('Installing...'); assert.equal(button.pending,false);
      sends[1].resolve(reply('{}')); await wait(5);
      // The next click starts afresh, and one that sends nothing stops watching.
      click(button,()=>{win.fetch('/c');}); await wait(350); assert.equal(button.pending,true);
      sends[2].resolve(reply('{}')); await wait(5);
      click(button); await wait(5); assert.equal(observers.size,0);
    """)


def test_the_ring_stays_until_the_body_is_read():
    run(r"""
      const button=makeButton(); let finish;
      const slow={ok:true,json:()=>new Promise(resolve=>{finish=resolve;})};
      click(button,()=>win.fetch('/a').then(r=>r.json())); sends[0].resolve(slow);
      await wait(350); assert.equal(button.pending,true,'headers are not the answer yet');
      finish({}); await wait(5); assert.equal(button.pending,false);
      // A body nobody reads must not leave the ring spinning.
      click(button,()=>{win.fetch('/b');}); await wait(350); assert.equal(button.pending,true);
      sends[1].resolve(slow); await wait(20); assert.equal(button.pending,false);
    """)


def test_requests_no_click_started_are_left_alone():
    run(r"""
      const button=makeButton();
      click(button); await wait(5);
      win.fetch('/poll').catch(()=>{}); await wait(350);
      assert.equal(button.pending,false);
      sends[0].reject(new TypeError('offline')); await wait(5);
      win.fetch('/poll'); sends[1].reject(new TypeError('offline')); await wait(5);
      assert.deepEqual(toasts,[]);
    """)


def test_a_lost_request_is_reported_and_gives_the_button_back():
    run(r"""
      const handler=async()=>{button.disabled=true;button.textContent='Searching…';
        const r=await win.fetch('/a').then(x=>x.json());button.textContent=r.never;};
      const button=makeButton();
      const lose=[send=>send.reject(new TypeError('offline')),
        send=>send.resolve(reply('<html>502 Bad Gateway</html>',false))];
      for(const [index,fail] of lose.entries()){
        toasts=[]; click(button,handler); fail(sends[index]); await wait(20);
        assert.deepEqual(toasts,['ROMarr did not answer. Try again in a moment.']);
        assert.equal(button.disabled,false); assert.equal(button.textContent,'Search');
      }
    """)


def test_handled_and_cancelled_requests_are_not_reported_twice():
    run(r"""
      const button=makeButton();
      click(button,()=>win.fetch('/a').catch(()=>toast('own message')));
      sends[0].reject(new TypeError('offline')); await wait(20);
      const aborted=new Error('stop'); aborted.name='AbortError';
      click(button,()=>{win.fetch('/b');}); sends[1].reject(aborted); await wait(20);
      assert.deepEqual(toasts,['own message']);
    """)


def test_outcome_only_reports_success_when_romarr_did_it():
    run(r"""
      const says=async(answer,...text)=>{toasts=[];return [await outcome(answer,...text),toasts];};
      const yes=body=>Promise.resolve(body);
      assert.deepEqual(await says(yes({ok:true}),'Removed'),[{ok:true},['Removed']]);
      assert.deepEqual(await says(yes({items:[]})),[{items:[]},[]]);
      assert.deepEqual(await says(yes({error:'no such list'}),'Removed'),[null,['no such list']]);
      assert.deepEqual(await says(yes({ok:false}),'Removed','Could not remove it'),[null,['Could not remove it']]);
      assert.deepEqual(await says(yes({deleted:false}),'Removed'),[null,['ROMarr could not do that.']]);
      assert.deepEqual(await says(yes({revoked:false}),'Removed'),[null,['ROMarr could not do that.']]);
      const count=r=>r.cancelled?'Cancelling':'Nothing to cancel';
      assert.deepEqual((await says(yes({ok:true,cancelled:1}),count))[1],['Cancelling']);
      assert.deepEqual((await says(yes({ok:true,cancelled:0}),count))[1],['Nothing to cancel']);
      assert.deepEqual(await says(Promise.reject(new Error('offline')),'Removed'),
        [null,['ROMarr did not answer. Try again in a moment.']]);
    """)


def test_the_page_turns_click_feedback_on():
    assert "answerClicks(window,document);" in APP_BOOT
    assert "[data-pending]::after" in CSS and "@keyframes update-check-spin" in CSS


#: `await j(…)` or `await sndPost(…)` as a bare statement hides a refusal.
#: sndPost always sends a POST, so its calls never name the method.
DISCARDED = re.compile(
    r"(?:^|[;{}])\s*await (?:sndPost\([^;]*;|(?:j|fetch)\([^;]*?method:'(?:POST|PUT|DELETE)'[^;]*;)",
    re.MULTILINE)


def test_no_handler_discards_the_answer_to_a_change():
    assert DISCARDED.search("x.onclick=async()=>{ await sndPost('/a',{id:1}).catch(()=>DOWN); load(); };")
    assert DISCARDED.search("x.onclick=async()=>{ await j('/a',{method:'POST',body:'{}'}); };")
    assert not DISCARDED.search("x.onclick=async()=>{ const r=await sndPost('/a',{id:1}); };")
    assert DISCARDED.findall(JS) == []


def slice_js(start: str, end: str) -> str:
    """Return the shipped JavaScript from `start` up to `end`."""
    at = JS.index(start)
    return JS[at:JS.index(end, at)]


#: A stand-in settings API that applies a change before it answers.
PROFILE_SERVER = slice_js("let PROFILE_SAVES=", "RENDER.profiles=").replace(
    "PROFILE_WAIT=15000", "PROFILE_WAIT=200") + r"""
  let SETTINGS={platform_profiles:{a:{x:1}}}, puts=[], down=false, server=SETTINGS;
  const addB=()=>({platform_profiles:{...SETTINGS.platform_profiles,b:{y:2}}});
  const j=(url,options)=>options.method?new Promise((resolve,reject)=>{
    options.signal.addEventListener('abort',()=>reject(options.signal.reason));
    const body=JSON.parse(options.body), apply=()=>{server={...server,...body};};
    puts.push({body,answer:()=>{apply();resolve(server);},refuse:()=>resolve({error:'no'}),
      lose:()=>{apply();reject(new TypeError('offline'));}});
  }):down?Promise.reject(new TypeError('offline')):Promise.resolve(server);
"""


def test_overlapping_profile_changes_build_on_each_other():
    """The API replaces the whole platform map, so a stale one undoes a revert."""
    run(PROFILE_SERVER + r"""
      const revert=saveProfiles(()=>({platform_profiles:{}}),'Reverted');
      const save=saveProfiles(addB,'Saved');
      await wait(5); assert.equal(puts.length,1,'the second waits for the first');
      puts[0].answer(); await revert; await wait(5);
      assert.deepEqual(puts[1].body.platform_profiles,{b:{y:2}});
      puts[1].answer(); await save;
      assert.deepEqual(SETTINGS,{platform_profiles:{b:{y:2}}}); assert.deepEqual(toasts,['Reverted','Saved']);
    """)


def test_a_profile_change_whose_answer_was_lost_is_not_undone():
    run(PROFILE_SERVER + r"""
      const revert=saveProfiles(()=>({platform_profiles:{}}),'Reverted');
      const save=saveProfiles(addB,'Saved');
      await wait(5); puts[0].lose(); assert.equal(await revert,null); await wait(5);
      assert.deepEqual(puts[1].body.platform_profiles,{b:{y:2}},'the revert was made, only its answer was lost');
      // A refusal never becomes the settings, and does not block the next change.
      puts[1].refuse(); assert.equal(await save,null); assert.deepEqual(SETTINGS,{platform_profiles:{}});
      down=true; assert.equal(await saveProfiles(addB,'Saved'),null);
      assert.equal(puts.length,2,'nothing is sent without the current settings');
      down=false; const last=saveProfiles(addB,'Saved'); await wait(5); puts[2].answer(); await last;
      assert.deepEqual(SETTINGS,{platform_profiles:{b:{y:2}}});
    """)


def test_a_profile_change_that_never_gets_an_answer_does_not_block_the_next():
    run(PROFILE_SERVER + r"""
      const first=saveProfiles(()=>({platform_profiles:{}}),'Reverted');
      const next=saveProfiles(addB,'Saved');
      const keep=setTimeout(()=>{},2000);  // a timeout signal alone does not keep Node running
      assert.equal(await first,null); assert.deepEqual(toasts,['ROMarr did not answer. Try again in a moment.']);
      await wait(5); assert.equal(puts.length,2); puts[1].answer(); assert.ok(await next); clearTimeout(keep);
      down=true; const all=saveProfiles(()=>({min_size_mb:1}),'Saved',false);
      await wait(5); assert.equal(puts.length,3,'global defaults do not need the settings first');
      puts[2].answer(); assert.equal((await all).min_size_mb,1);
    """)


def test_a_waiting_profile_change_locks_its_own_form_until_it_is_done():
    run(r"""
      let currentPlat='a', drawn=0, save, field, finish={}; const saving=new Set();
      const alive=()=>true, $=()=>save, document={querySelectorAll:()=>[save,field]};
      const saveProfiles=()=>{const slug=currentPlat;return new Promise(resolve=>{finish[slug]=resolve;});};
    """ + slice_js("const showSaving=", "const renderProfileForm=") + r"""
      const renderProfileForm=()=>{drawn++;save=makeButton('Save Profile');field=makeButton();showSaving();};
      const open=slug=>{currentPlat=slug;renderProfileForm();};
      const locked=()=>{assert.equal(save.disabled,field.disabled);
        assert.equal(save.textContent,save.disabled?'Saving…':'Save Profile');return save.disabled;};
      open('a'); assert.equal(locked(),false);
      const a=changeProfile(); assert.equal(locked(),true);
      open('b'); assert.equal(locked(),false,'another platform can be edited meanwhile');
      const b=changeProfile(); assert.equal(locked(),true);
      open('a'); assert.equal(locked(),true,'still saving after switching away and back');
      open('b'); drawn=0; finish.a({}); await a;
      assert.equal(drawn,0,'the platform showing now is left alone'); assert.equal(locked(),true);
      finish.b(null); await b;
      assert.equal(drawn,0,'a refusal keeps what was typed'); assert.equal(locked(),false);
      const again=changeProfile(); finish.b({}); await again; assert.equal(drawn,1); assert.equal(locked(),false);
    """)


def test_unblocking_passes_on_what_happened_and_never_redraws_a_page_left():
    run(r"""
      let answer;
      const RENDER={}, page={writes:0,row:{dataset:{un:'1'}},set innerHTML(html){this.writes++;},
        querySelectorAll(){return [this.row];}};
      const $=()=>page, esc=String, refreshCounts=()=>{};
      const j=(url,options)=>options?new Promise((resolve,reject)=>{answer={resolve,reject};}):Promise.resolve({items:[]});
    """ + slice_js("RENDER.blocklist=", "// --- Connections") + r"""
      await RENDER.blocklist(); assert.equal(page.writes,1);
      let done=page.row.onclick(); answer.resolve({deleted:true,message:'Unblocked and returned to Wanted.'});
      await done; await wait(5);
      assert.deepEqual(toasts,['Unblocked and returned to Wanted.']); assert.equal(page.writes,2);
      done=page.row.onclick(); activePage='general'; pageVersion++; answer.reject(new Error('offline'));
      await done; await wait(5); assert.equal(page.writes,2);
    """)


def test_changes_that_reload_their_page_check_it_is_still_open():
    for start, end in (("[data-pconfirm]').forEach", "[data-pedit]"),
                       ("const cf=$('#q-clearfail')", "const act=async")):
        handlers = slice_js(start, end)
        assert handlers.count("const here=samePage();") == 2
        assert len(re.findall(r"if\(here\(\)\)go\(", handlers)) == handlers.count("go('") == 2


def test_a_refused_profile_save_never_replaces_the_page_settings():
    assert "SETTINGS=await j(" not in JS
