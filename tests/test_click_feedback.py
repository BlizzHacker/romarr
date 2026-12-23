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
              + "})().catch(error=>{console.error(error);process.exit(1);});")
    result = subprocess.run([node, "-e", script], check=False, capture_output=True,
                            text=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, result.stderr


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
      assert.deepEqual(await says(Promise.reject(new Error('offline')),'Removed'),
        [null,['ROMarr did not answer. Try again in a moment.']]);
    """)


def test_the_page_turns_click_feedback_on():
    assert "answerClicks(window,document);" in APP_BOOT
    assert "[data-pending]::after" in CSS and "@keyframes update-check-spin" in CSS


def test_no_handler_discards_the_answer_to_a_change():
    """`await j(…)` as a bare statement hides a refusal, so none may return."""
    bare = re.findall(r"(?:^|[;{}])\s*await (?:j|fetch|sndPost)\([^;]*?method:'(?:POST|PUT|DELETE)'[^;]*;",
                      JS, flags=re.MULTILINE)
    assert bare == []


def test_a_refused_profile_save_never_replaces_the_page_settings():
    assert "SETTINGS=await j(" not in JS
