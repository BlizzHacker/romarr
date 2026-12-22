"""Monitor and search shows that it is working, and says when it failed."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from romarr.ui import JS

HARNESS = r"""
const assert=require('node:assert/strict');
let answer, posts=[], toasts=[], visits=[], counts=0, here=true;
const ROUTE_SPEC='game/snes/~Chrono';
const j=(url,options)=>{posts.push([url,JSON.parse(options.body)]);
  return new Promise((resolve,reject)=>{answer={resolve,reject};});};
const toast=message=>toasts.push(message), go=spec=>visits.push(spec), refreshCounts=()=>counts++;
const element=()=>({disabled:false,innerHTML:'',set textContent(v){this.innerHTML=v;}});
const settle=()=>new Promise(setImmediate);
const start=(body={})=>{
  posts=[];toasts=[];visits=[];counts=0;here=true;
  const add=element(), wish=element(), status=element();
  addWanted({game:'Chrono',platform:'snes',monitored:true,search:true,...body},
    [add,wish],status,()=>here);
  return {add,wish,status};
};
"""


def run(checks: str) -> None:
    """Run async `checks` in Node against the shipped `addWanted`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to drive the game page buttons")
    start = JS.index("async function addWanted(")
    end = JS.index("RENDER.game=async", start)
    script = (HARNESS + JS[start:end] + "(async()=>{" + checks
              + "})().catch(error=>{console.error(error);process.exitCode=1;});")
    result = subprocess.run([node, "-e", script], check=False,
                            capture_output=True, text=True,
                            encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stderr


def test_search_shows_progress_until_the_answer_arrives():
    run(r"""
      const {add,wish,status}=start();
      assert.equal(add.disabled,true); assert.equal(wish.disabled,true);
      assert.match(status.innerHTML,/Searching indexers…/);
      assert.match(status.innerHTML,/data-state="checking"/);
      assert.deepEqual(posts,[['/api/v1/wanted/add',
        {game:'Chrono',platform:'snes',monitored:true,search:true}]]);
      assert.deepEqual(toasts,[]);
      answer.resolve({ok:true,search:{ok:true}}); await settle();
      assert.deepEqual(toasts,['Download started']);
      assert.deepEqual(visits,[ROUTE_SPEC]); assert.equal(counts,1);
    """)


def test_no_release_and_wishlist_results_stay_distinct():
    run(r"""
      start(); answer.resolve({ok:true,search:{ok:false}}); await settle();
      assert.deepEqual(toasts,['No release yet; monitoring is on']);
      const {add,status}=start({monitored:false,search:false});
      assert.equal(add.disabled,true);
      assert.doesNotMatch(status.innerHTML,/Searching/);
      answer.resolve({ok:true}); await settle();
      assert.deepEqual(toasts,['Saved to wishlist']);
    """)


@pytest.mark.parametrize("finish, message", [
    ("answer.resolve({ok:false,error:'already in the library'})", "already in the library"),
    ("answer.reject(new Error('offline'))",
     "ROMarr did not answer. The search may still be running."),
])
def test_a_failure_says_why_and_allows_another_try(finish, message):
    run(finish.join(["const {add,wish,status}=start();", ";await settle();"]) + f"""
      assert.equal(status.innerHTML,{message!r}); assert.deepEqual(toasts,[{message!r}]);
      assert.equal(add.disabled,false); assert.equal(wish.disabled,false);
      assert.deepEqual(visits,[]);
    """)


def test_a_late_answer_does_not_touch_another_page():
    run(r"""
      start(); here=false; answer.resolve({ok:true,search:{ok:true}}); await settle();
      assert.deepEqual(toasts,[]); assert.deepEqual(visits,[]); assert.equal(counts,1);
    """)


def test_each_button_sends_its_own_request_and_locks_its_own_controls():
    start = JS.index("  const save=(monitored,search)=>addWanted(")
    game = JS[start:JS.index("$('#game-monitor')?.addEventListener", start)]
    start = JS.index("function wireOtherPlatforms(")
    other = JS[start:JS.index("// IGDB's time to beat", start)]
    run(r"""
      const nodes={}, d={title:'Chrono',platform:'snes'}, current=()=>true;
      const $=id=>nodes[id]??=Object.assign(element(),
        {addEventListener:(_,click)=>{nodes[id].click=click;}});
      $('#game-other-plat').value='gba';
    """ + game + other + r"""
      wireOtherPlatforms(d,current);
      const main=['#game-add','#game-wish'];
      const others=['#game-other-plat','#game-other-add','#game-other-wish'];
      for(const [button,platform,search,group,status] of [
        ['#game-add','snes',true,main,'#game-add-status'],
        ['#game-wish','snes',false,main,'#game-add-status'],
        ['#game-other-add','gba',true,others,'#game-other-status'],
        ['#game-other-wish','gba',false,others,'#game-other-status'],
      ]){
        posts=[]; $(button).click();
        assert.deepEqual(posts,[['/api/v1/wanted/add',{game:'Chrono',platform,monitored:search,search}]]);
        assert.deepEqual([...main,...others].filter(id=>$(id).disabled),group);
        answer.resolve({ok:false,error:'refused by '+button}); await settle();
        assert.equal($(status).innerHTML,'refused by '+button);
        assert.deepEqual([...main,...others].filter(id=>$(id).disabled),[]);
      }
    """)


def test_both_status_lines_are_announced():
    for status in ("game-add-status", "game-other-status"):
        assert f'role="status" id="{status}"' in JS
