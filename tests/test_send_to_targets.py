"""Every shipped send-to target, held to the same contract.

Each target's own test file checks what is particular to its device. This
file checks what every target owes the engine and the operator: it loads, it
is a built-in plugin, it has a guide and a test file, every platform it
claims places a game at a safe path, a send writes nothing twice, and its
settings files merge into themselves without change.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from romarr import builtin_plugins
from romarr.targets import LOAD_PROBLEMS, registry
from romarr.targets import engine
from romarr.targets.base import Context, check_rel
from romarr.targets.plugins import MODULES

ROOT = Path(__file__).resolve().parents[1]
TARGETS = sorted(registry())


def test_every_listed_module_loads_cleanly():
    registry()
    assert LOAD_PROBLEMS == []
    assert len(registry()) == len(MODULES)


def test_every_module_in_the_folder_is_listed():
    folder = ROOT / "romarr" / "targets" / "plugins"
    on_disk = {p.stem for p in folder.glob("*.py")} - {"__init__", "common"}
    assert on_disk == set(MODULES)


@pytest.mark.parametrize("slug", TARGETS)
def test_target_is_a_builtin_plugin_that_starts_off(slug):
    plugin = builtin_plugins.PLUGINS[slug]
    assert plugin.page == "targets"
    assert builtin_plugins.enabled({}, slug) is False


@pytest.mark.parametrize("slug", TARGETS)
def test_target_has_a_guide_and_its_own_tests(slug):
    guide = ROOT / "docs" / "targets" / f"{slug.upper()}.md"
    assert guide.is_file(), f"{slug} has no guide at {guide}"
    text = guide.read_text(encoding="utf-8")
    for heading in ("## What it sends", "## Set it up", "## What was checked"):
        assert heading in text, f"{guide.name} lacks {heading!r}"
    tests = ROOT / "tests" / "targets" / f"test_{slug.replace('-', '_')}.py"
    assert tests.is_file(), f"{slug} has no tests at {tests}"
    index = (ROOT / "docs" / "targets" / "README.md").read_text(encoding="utf-8")
    assert f"({slug.upper()}.md)" in index, f"{slug} is not in docs/targets/README.md"


@pytest.mark.parametrize("slug", TARGETS)
def test_describe_is_json(slug):
    json.dumps(registry()[slug].describe())


def _rows(target, tmp_path):
    rows = []
    for platform in sorted(target.platforms()):
        folder = tmp_path / "lib" / platform.replace("/", "_")
        folder.mkdir(parents=True, exist_ok=True)
        name = f"Test Game: {platform} (USA) (Rev 1).bin"
        path = folder / name.replace(":", "_")
        path.write_bytes(platform.encode())
        rows.append({"id": platform, "title": f"Test Game {platform}", "platform": platform,
                     "filename": path.name, "path": str(path), "region": "USA",
                     "desc": "A game; with ; semicolons & <xml> \"quotes\"",
                     "releasedate": "19950101T000000", "developer": "Dev", "genre": "Action"})
    return rows


@pytest.mark.parametrize("slug", TARGETS)
def test_every_claimed_platform_places_a_game_and_a_send_is_idempotent(slug, tmp_path):
    target = registry()[slug]
    rows = _rows(target, tmp_path)
    ctx = Context(target.clean_options({}), target.default_root or "/device",
                  path_style=target.path_style)
    plan = engine.plan(target, rows, ctx, include=target.sends)
    assert plan.warnings == []
    placed = {p.row["platform"] for p in plan.placed}
    assert placed == set(target.platforms()), "some claimed platforms place nothing"
    for op in plan.ops:
        check_rel(op.rel)
    dest = tmp_path / "card"
    dest.mkdir()
    first = engine.apply(plan, dest)
    assert first.errors == []
    second = engine.apply(plan, dest)
    assert second.errors == [] and second.written == 0 and second.merged == 0


@pytest.mark.parametrize("slug", TARGETS)
def test_settings_files_merge_into_themselves_unchanged(slug, tmp_path):
    target = registry()[slug]
    ctx = Context(target.clean_options({}), target.default_root or "/device",
                  path_style=target.path_style)
    plan = engine.plan(target, _rows(target, tmp_path), ctx, include=("settings",))
    for op in plan.ops:
        if op.merge is None:
            continue
        text = op.content.decode("utf-8")
        once = op.merge(text)
        assert op.merge(once) == once, f"{op.rel} changes every time it is merged"
        assert op.merge("") == op.merge(op.merge("")), op.rel
