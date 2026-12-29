"""Regression tests for Issue #900: chunking >5000 Missing items on bulk remove/search."""
from __future__ import annotations

from romarr.ui import JS


def test_missing_bulk_delete_chunks_at_5000_items():
    assert "const BULK_LIMIT=5000;" in JS
    assert "for(let off=0; off<items.length; off+=BULK_LIMIT)" in JS
    assert "const batchBoxes=picked.slice(0,BULK_LIMIT);" in JS
