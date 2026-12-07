"""Health check: library folders that nothing in ROMarr owns.

Competitor gap map N4 (Questarr's orphan scan). The check is read-only and
bounded; these tests plant each kind of orphan in a real library folder.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from romarr import health
from romarr.app import ROMarr


@pytest.fixture
def service(tmp_path):
    lib = tmp_path / "roms"
    lib.mkdir()
    return ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                   "LIBRARY_KIND": "folder"})


def _lib(service) -> Path:
    cfg, _backend = service.game_libraries[0]
    return Path(service.library_root(cfg))


def test_platform_folders_and_system_dirs_are_not_orphans(service):
    root = _lib(service)
    for name in ("snes", "genesis", "PlayStation 2", "@eaDir", ".stfolder",
                 "lost+found", "#recycle", "bios"):
        (root / name).mkdir()
    (root / "readme.txt").write_text("x")
    found = health.orphan_folders(service)
    assert found == {"unmapped": [], "staging": []}
    assert health._check_orphans(service, {}) == []


def test_an_unmapped_top_level_folder_is_reported(service):
    root = _lib(service)
    (root / "snes").mkdir()
    (root / "My Old Stuff").mkdir()
    found = health.orphan_folders(service)
    assert [r["name"] for r in found["unmapped"]] == ["My Old Stuff"]
    report = health._check_orphans(service, {})
    assert [f["id"] for f in report] == ["orphans:unmapped"]
    assert report[0]["severity"] == "warning"
    assert "My Old Stuff" in report[0]["detail"]
    assert "1 library folder match" in report[0]["title"]


def test_a_platform_folder_override_is_not_an_orphan(service):
    root = _lib(service)
    (root / "Super Nintendo").mkdir()
    (root / "custom-sfc").mkdir()
    service.store.settings["platform_folders"] = {"snes": "custom-sfc"}
    names = [r["name"] for r in health.orphan_folders(service)["unmapped"]]
    assert "custom-sfc" not in names


def test_only_stale_import_staging_is_reported(service):
    root = _lib(service)
    old = root / "snes" / ".romarr-import-abc"
    fresh = root / "snes" / ".romarr-import-new"
    nested = root / "psx" / "roms" / ".romarr-import-deep"
    for path in (old, fresh, nested):
        path.mkdir(parents=True)
    past = time.time() - health.STALE_STAGING_SECONDS - 60
    os.utime(old, (past, past))
    os.utime(nested, (past, past))
    found = health.orphan_folders(service)
    paths = [Path(r["path"]).name for r in found["staging"]]
    assert sorted(paths) == [".romarr-import-abc", ".romarr-import-deep"]
    ids = {f["id"] for f in health._check_orphans(service, {})}
    assert ids == {"orphans:staging"}


def test_long_lists_are_capped_in_the_finding(service):
    root = _lib(service)
    for n in range(health.ORPHAN_LIST_LIMIT + 3):
        (root / f"junk-{n:02d}").mkdir()
    (finding,) = health._check_orphans(service, {})
    assert "... and 3 more" in finding["detail"]
    assert finding["detail"].count("junk-") == health.ORPHAN_LIST_LIMIT


def test_a_missing_library_root_is_not_an_error(service, tmp_path):
    root = _lib(service)
    root.rmdir()
    assert health.orphan_folders(service) == {"unmapped": [], "staging": []}


def test_the_orphan_check_runs_in_the_full_report():
    assert ("orphans", health._check_orphans) in health.CHECKS
