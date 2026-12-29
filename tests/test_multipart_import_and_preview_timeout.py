"""Regression tests for Issue #877: multi-side/disk imports and preview timeout."""
from __future__ import annotations

import hashlib
import zipfile
from types import SimpleNamespace

from romarr.app import ROMarr
from romarr.dat import DatIndex, parse_dat
from romarr.import_intent import preview_import
from romarr.library import import_rom, is_multipart_game_names
from romarr.platforms import resolve
from romarr.store import QueueItem


def _zip(path, files: dict[str, bytes]):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def _dat_for(entries: dict[str, bytes]) -> DatIndex:
    idx = DatIndex()
    blocks = []
    for name, data in entries.items():
        sha1 = hashlib.sha1(data).hexdigest()
        title = name.rsplit(".", 1)[0]
        blocks.append(f'<game name="{title}"><rom name="{name}" size="{len(data)}" sha1="{sha1}"/></game>')
    xml = f'<datafile><header><name>Test DAT</name></header>{"".join(blocks)}</datafile>'
    idx.add(parse_dat(xml))
    return idx


def test_is_multipart_game_names_matches_sides_and_disks():
    assert is_multipart_game_names([
        "Turrican (Europe) (Side 1).tap",
        "Turrican (Europe) (Side 2).tap",
    ])
    assert is_multipart_game_names([
        "Shadow of the Beast (Europe) (Disk 1).adf",
        "Shadow of the Beast (Europe) (Disk 2).adf",
        "Shadow of the Beast (Europe) (Disk 3).adf",
    ])
    assert not is_multipart_game_names([
        "Game A (Europe) (Disk 1).adf",
        "Game B (Europe) (Disk 2).adf",
    ])
    assert not is_multipart_game_names([
        "Game (USA).nes",
        "Game (Europe).nes",
    ])
    assert not is_multipart_game_names([
        "Game (Side 1).tap",
        "Game (Side 2).d64",
    ])
    # Arbitrary words after Side/Disk must not be treated as part numbers.
    assert not is_multipart_game_names([
        "Game - Side Story.tap",
        "Game - Side Quest.tap",
    ])
    # Conflicting parent folders (e.g. different regions) must not collapse.
    assert not is_multipart_game_names([
        "USA/Game (Disk 1).adf",
        "Japan/Game (Disk 2).adf",
    ])
    # Duplicate canonical part numbers must not qualify as distinct disks.
    assert not is_multipart_game_names([
        "Game (Disk 1).adf",
        "Game (Disk 01).adf",
    ])
    assert not is_multipart_game_names([
        "Game (Disk 1).adf",
        "Game - Disk 1.adf",
    ])
    # Reordered duplicate tags must not qualify as distinct parts.
    assert not is_multipart_game_names([
        "Game (Disk 1) (Side A).adf",
        "Game (Side A) (Disk 1).adf",
    ])
    # Per-disk archives inside one folder still group together.
    assert is_multipart_game_names([
        "Game (Disk 1).zip/Game (Disk 1).adf",
        "Game (Disk 2).zip/Game (Disk 2).adf",
    ])


def test_multi_side_c64_archive_does_not_require_review(tmp_path):
    archive = _zip(
        tmp_path / "Game (Europe).zip",
        {
            "Game (Europe) (Side 1).tap": b"SIDE1" * 64,
            "Game (Europe) (Side 2).tap": b"SIDE2" * 64,
        },
    )
    preview = preview_import(archive, resolve("c64"), tmp_path / "lib")
    assert preview["requires_review"] is False
    assert len(preview["items"]) == 2
    assert all(item["selected"] for item in preview["items"])


def test_multi_disk_different_games_still_require_review(tmp_path):
    archive = _zip(
        tmp_path / "Bundle.zip",
        {
            "Game A (Europe) (Disk 1).adf": b"DISKA" * 64,
            "Game B (Europe) (Disk 2).adf": b"DISKB" * 64,
        },
    )
    preview = preview_import(archive, resolve("amiga"), tmp_path / "lib")
    assert preview["requires_review"] is True


def test_multi_disk_partial_verification_refuses_all_disks(tmp_path):
    disk1 = b"DISK1" * 64
    disk2 = b"DISK2" * 64
    disk3 = b"DISK3" * 64
    archive = _zip(
        tmp_path / "AmigaGame.zip",
        {
            "Amiga Game (Europe) (Disk 1).adf": disk1,
            "Amiga Game (Europe) (Disk 2).adf": disk2,
            "Amiga Game (Europe) (Disk 3).adf": disk3,
        },
    )
    # Only Disk 1 is in the DAT; Disk 2 and Disk 3 are unknown.
    dats = _dat_for({"Amiga Game (Europe) (Disk 1).adf": disk1})
    lib = tmp_path / "lib"
    outcomes = import_rom(archive, resolve("amiga"), lib, dats=dats, require_verified=True)
    assert outcomes
    assert all(not o.ok for o in outcomes)
    assert any("incomplete multi-part set" in o.reason for o in outcomes)
    # Nothing must have been written to the library.
    assert not list(lib.rglob("*.adf"))


def test_multi_side_all_verified_imports_together(tmp_path):
    side1 = b"SIDE1" * 64
    side2 = b"SIDE2" * 64
    archive = _zip(
        tmp_path / "C64Game.zip",
        {
            "C64 Game (Europe) (Side 1).tap": side1,
            "C64 Game (Europe) (Side 2).tap": side2,
        },
    )
    dats = _dat_for({
        "C64 Game (Europe) (Side 1).tap": side1,
        "C64 Game (Europe) (Side 2).tap": side2,
    })
    lib = tmp_path / "lib"
    outcomes = import_rom(archive, resolve("c64"), lib, dats=dats, require_verified=True)
    assert len(outcomes) == 2
    assert all(o.ok for o in outcomes)
    imported = sorted(p.name for p in lib.rglob("*.tap"))
    assert imported == ["C64 Game (Europe) (Side 1).tap", "C64 Game (Europe) (Side 2).tap"]


def test_queue_import_plan_uses_longer_configurable_probe_timeout(tmp_path, monkeypatch):
    from romarr.scheduler import Scheduler

    monkeypatch.setattr(Scheduler, "start", lambda self: None)
    archive = _zip(tmp_path / "Game.zip", {"Game (USA).nes": b"NES\x1a" + b"\x00" * 64})
    seen_timeouts: list[float] = []

    def completed(timeout=5):
        seen_timeouts.append(float(timeout))
        return [{"name": "Game.zip", "id": "dl1", "content_path": str(archive)}]

    service = ROMarr({
        "ROMARR_DATA": str(tmp_path / "state.json"),
        "ROMARR_API_KEY": "testkey",
        "ROMARR_QUEUE_PROBE_TIMEOUT": "42",
    })
    service.queue.append(QueueItem("Game", "nes", "Game.zip", 1, "grabbed", download_id="dl1"))
    service.clients = [SimpleNamespace(
        configured=True,
        _config=SimpleNamespace(timeout=15),
        completed=completed,
    )]
    cfg = {"path": str(tmp_path / "library"), "type": "folder"}
    monkeypatch.setattr(service, "library_for", lambda slug: (cfg, None))

    res = service.queue_import_plan(0, {})
    assert "preview" in res
    assert seen_timeouts and seen_timeouts[0] >= 40.0


def test_multi_side_staged_check_failure_rolls_back_first_side(tmp_path):
    side1 = b"SIDE1" * 64
    side2 = b"SIDE2" * 64
    archive = _zip(
        tmp_path / "C64Game.zip",
        {
            "C64 Game (Europe) (Side 1).tap": side1,
            "C64 Game (Europe) (Side 2).tap": side2,
        },
    )
    dats = _dat_for({
        "C64 Game (Europe) (Side 1).tap": side1,
        "C64 Game (Europe) (Side 2).tap": side2,
    })
    lib = tmp_path / "lib"

    def fail_side_2(staged):
        if "Side 2" in staged.name:
            raise ValueError("synthetic staged_check failure on Side 2")

    outcomes = import_rom(
        archive, resolve("c64"), lib, dats=dats, require_verified=True, staged_check=fail_side_2
    )
    assert outcomes and all(not o.ok for o in outcomes)
    assert any("rolled back" in o.reason for o in outcomes)
    # Side 1 must have been rolled back so the library has zero files.
    assert not list(lib.rglob("*.tap"))
