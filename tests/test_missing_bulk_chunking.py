"""Regression tests for Issue #900: chunking >5000 Missing items on bulk remove/search."""
from __future__ import annotations

import shutil
import subprocess
import pytest

from romarr import ui


def test_missing_bulk_delete_chunks_5001_items_into_two_requests():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to execute the Missing bulk-delete handler")
    js = ui.JS
    handler = js[js.index("if(bulkDrop) bulkDrop.onclick"):js.index("const b=$('#w-all');")]
    script = r"""
      const assert=require('node:assert/strict');
      const selBoxes=Array.from({length:5001},(_,i)=>({checked:true,dataset:{game:'G'+i,platform:'snes'}}));
      const bulkDrop={disabled:false,textContent:''};
      const MISSING_VIEW='all', version=1, pageVersion=1, activePage='missing';
      const confirm=()=>true, syncSel=()=>{}, toasts=[], went=[], refreshed=[];
      const toast=m=>toasts.push(m), go=p=>went.push(p), refreshCounts=()=>refreshed.push(1);
      const batches=[];
      const j=async(url,opts)=>{
        assert.equal(url,'/api/v1/wanted/missing/bulk-delete');
        const body=JSON.parse(opts.body);
        batches.push(body.items.length);
        return {ok:true,deleted:body.items.length};
      };
    """ + handler + r"""
      (async()=>{
        await bulkDrop.onclick();
        assert.deepEqual(batches,[5000,1]);
        assert.equal(toasts[0],'Removed 5001 game(s)');
        assert.deepEqual(went,['missing']);
        assert.equal(refreshed.length,1);
      })().catch(e=>{console.error(e);process.exit(1);});
    """
    result = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            encoding="utf-8", timeout=20, check=False)
    assert result.returncode == 0, result.stderr


def test_missing_bulk_search_slices_5001_items_and_leaves_overflow_ticked():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to execute the Missing bulk-search handler")
    js = ui.JS
    start = js[js.index("async function startBulkSearch("):js.index("async function showBulkSearch(")]
    handler = js[js.index("if(searchPicked) searchPicked.onclick"):js.index(
        "if(typeof showBulkSearch==='function') showBulkSearch('missing');")]
    script = r"""
      const assert=require('node:assert/strict');
      const selBoxes=Array.from({length:5001},(_,i)=>({checked:true,dataset:{game:'G'+i,platform:'snes'}}));
      const searchPicked={}; let lastSelIdx=0;
      const syncSel=()=>{}, samePage=()=>()=>true, showBulkSearch=()=>{}, go=()=>{};
      const toasts=[], payloads=[];
      const toast=m=>toasts.push(m);
      const j=async(_u,opts)=>{payloads.push(JSON.parse(opts.body).items.length); return {ok:true,searching:5000};};
      const outcome=async p=>{const r=await p; return r&&r.ok?r:null;};
    """ + start + handler + r"""
      (async()=>{
        await searchPicked.onclick();
        assert.deepEqual(payloads,[5000]);
        assert.equal(selBoxes.filter(b=>b.checked).length,1);
        assert.equal(selBoxes[5000].checked,true);
        assert.ok(toasts.some(m=>m.includes('1 remain ticked')));
      })().catch(e=>{console.error(e);process.exit(1);});
    """
    result = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            encoding="utf-8", timeout=20, check=False)
    assert result.returncode == 0, result.stderr
