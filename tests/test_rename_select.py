"""The safe-rename list can select all, none, or a shift-clicked range (#314)."""
import shutil
import subprocess

import pytest

from romarr.ui import JS


def _run(checks):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the checkbox-list harness")
    start = JS.index("  function wireCheckList(")
    end = JS.index("  // end wireCheckList", start)
    harness = """
const assert=require('node:assert/strict');
function makeList(n){
  const boxes=Array.from({length:n},(_,i)=>({i,checked:false,matches:s=>s==='.rn-file'}));
  let handler=null;
  const box={querySelectorAll:()=>boxes,addEventListener:(name,fn)=>{handler=fn;}};
  const click=(i,shiftKey=false)=>{boxes[i].checked=!boxes[i].checked;handler({target:boxes[i],shiftKey});};
  return {box,boxes,click};
}
"""
    result = subprocess.run([node, "-"], input=harness + JS[start:end] + checks, encoding="utf-8",
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_select_all_and_none_cover_every_row():
    _run("""
const {box,boxes}=makeList(1200); let changes=0;
const picker=wireCheckList(box,'.rn-file',()=>changes++);
picker.set(true); assert.equal(picker.count(),1200);
picker.set(false); assert.equal(picker.count(),0); assert.equal(changes,2);
""")


def test_shift_click_ticks_every_row_between():
    _run("""
const {box,boxes,click}=makeList(10);
const picker=wireCheckList(box,'.rn-file');
click(2); click(7,true);
assert.deepEqual(boxes.map(b=>b.checked),[false,false,true,true,true,true,true,true,false,false]);
click(5); click(7,true);
assert.deepEqual(boxes.map(b=>b.checked),[false,false,true,true,true,false,false,false,false,false],
                 'shift-clicking a ticked row unticks the range');
assert.equal(picker.count(),3);
""")


def test_a_plain_click_ticks_only_that_row():
    _run("""
const {box,boxes,click}=makeList(5);
const picker=wireCheckList(box,'.rn-file');
click(0); click(3);
assert.equal(picker.count(),2); assert.ok(boxes[0].checked&&boxes[3].checked&&!boxes[1].checked);
""")


def test_the_rename_list_has_the_controls():
    """Keep the bulk selection controls on the Safe Renames panel."""
    assert 'id="rn-all">Select All' in JS and 'id="rn-none">Select None' in JS
    assert "wireCheckList(rnList,'.rn-file'" in JS
