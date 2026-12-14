"""Regression tests for issue #428: Hub starter bar must only offer catalogue-backed plugins."""

from __future__ import annotations

import re

from romarr import ui


def _extract_starter_slugs() -> list[str]:
    m = re.search(r"const starters=\[(.*?)\];", ui.JS, re.DOTALL)
    assert m is not None, "const starters=[...] block missing from ui.JS"
    return re.findall(r"\['([a-z0-9-]+)'\s*,", m.group(1))


def test_starter_bar_excludes_removed_or_unofficial_slugs():
    slugs = _extract_starter_slugs()
    assert slugs, "starter bar should list official zero-key starter plugins"
    for removed in ("repacks", "nointro-archive", "vimm-net"):
        assert removed not in slugs, f"{removed!r} is not in the default official catalogue"


def test_starter_bar_filters_against_loaded_catalogue():
    assert "visibleStarters=starters.filter(" in ui.JS
    assert "items.some(x=>x.slug===slug)" in ui.JS
    assert "const starterBar=(dlOn&&visibleStarters.length)?" in ui.JS


def test_starter_bar_slugs_are_valid_official_starters():
    slugs = _extract_starter_slugs()
    expected_official = {
        "archive-org",
        "homebrew",
        "libretro-thumbnails",
        "modrinth",
        "strategywiki",
        "demozoo",
    }
    assert set(slugs) == expected_official
