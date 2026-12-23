"""Leaving a game opened from Find games puts the same search back."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from romarr.ui import JS

HARNESS = r"""
const assert=require('node:assert/strict');
let nodes={}, urls=[], pageVersion=1, activePage='add', ROUTE_SPEC='add', scrolled=null, state='';
const RENDER={}, PLATFORMS=[{slug:'snes',name:'SNES'}], document={querySelectorAll:()=>[]};
const window={scrollY:420,scrollTo:(x,y)=>{scrolled=y;}};
class Event{}
const esc=String, toast=()=>{}, refreshCounts=()=>{}, enhancePlatformSelect=()=>{};
const gameHref=(platform,id,title)=>'#game/'+platform+'/~'+title;
const node=()=>({value:'',innerHTML:'',style:{},dataset:{catalog:'0',platform:'snes'},
  addEventListener(){},dispatchEvent(){},querySelectorAll(){return [this.pick??={dataset:this.dataset}];}});
const $=id=>nodes[id]??=node();
const j=async url=>{urls.push(url);
  return {items:[{title:'Chrono Trigger',options:[{slug:'snes',name:'SNES',state}]}]};};
const go=spec=>{ROUTE_SPEC=spec;activePage=spec.split('/')[0];pageVersion++;nodes={};
  return activePage==='add'?RENDER.add():openGame();};
const settle=()=>new Promise(setImmediate);
const search=async()=>{await RENDER.add();$('#g-name').value='chrono';$('#g-plat').value='snes';
  await $('#g-catalog').onclick();};
"""


def run(checks: str) -> None:
    """Run async `checks` in Node against the shipped Add New page."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to drive the Add New page")
    start = JS.index("let ADD_SEARCH=null;")
    add = JS[start:JS.index("// The offline classifier's read", start)]
    start = JS.index("  const searched=ADD_SEARCH")
    game = JS[start:JS.index("  // Opening another version", start)]
    script = (HARNESS + add + "const openGame=()=>{const version=pageVersion;" + game
              + "return back;};(async()=>{" + checks
              + ";console.log('checks finished');})().catch(error=>{console.error(error);process.exitCode=1;});")
    result = subprocess.run([node, "-e", script], check=False, capture_output=True,
                            text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stderr
    # Node exits 0 when an awaited promise never settles.
    assert "checks finished" in result.stdout, "the checks stopped part way"


def test_going_back_restores_the_search_and_refreshes_it():
    run(r"""
      await search();
      $('#g-out').pick.onclick();
      assert.equal(ROUTE_SPEC,'game/snes/~Chrono Trigger');
      assert.equal(scrolled,0,'the game opens at its top, where the button is');
      assert.match(go(ROUTE_SPEC),/href="#add">Back to search</,'kept when the page reloads itself');
      state='monitored';
      const returned=go('add');
      assert.equal($('#g-name').value,'chrono'); assert.equal($('#g-plat').value,'snes');
      assert.match($('#g-out').innerHTML,/Chrono Trigger/);
      assert.doesNotMatch($('#g-out').innerHTML,/monitored/);
      assert.equal(scrolled,420);
      await returned;
      assert.match($('#g-out').innerHTML,/monitored/,'a game just added says so');
      assert.equal(urls.length,2); assert.equal(urls[0],urls[1]);
    """)


def test_other_games_and_later_visits_start_clean():
    run(r"""
      await search(); $('#g-out').pick.onclick();
      assert.equal(go('game/snes/~Another Game'),'');
      await go('add');
      assert.equal($('#g-name').value,''); assert.equal(scrolled,0);
      assert.equal(urls.length,1);
    """)


def test_going_elsewhere_forgets_the_search():
    run(r"""
      await search(); $('#g-out').pick.onclick(); const game=ROUTE_SPEC;
      await go('add'); assert.equal($('#g-name').value,'chrono');
      assert.match(go(game),/Back to search/,'the browser Forward button keeps it');
      go('library');
      assert.equal(go(game),'','the same game reached another way');
      await go('add'); assert.equal($('#g-name').value,'');
    """)


def test_every_form_of_the_game_page_offers_the_way_back():
    game = JS[JS.index("RENDER.game=async"):JS.index("// The same game on other platforms")]
    assert game.count("$('#page').innerHTML=") == game.count("$('#page').innerHTML=back+") == 3
