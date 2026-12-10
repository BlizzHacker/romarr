"""A good import stays a success when its staging folder lingers (#547)."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from romarr import library
from romarr.library import import_rom, only_releasing_files, remove_staging, staging_dir
from romarr.platforms import resolve


def test_cleanup_failure_after_publish_is_not_an_import_failure(tmp_path, monkeypatch):
    download = tmp_path / "dl" / "Game (USA).gba"
    download.parent.mkdir()
    download.write_bytes(b"\x01" * 4096)
    root = tmp_path / "roms"

    real_rmtree = shutil.rmtree

    def stubborn_rmtree(path, ignore_errors=False, **kwargs):
        # The filesystem keeps a hidden copy of the published file, the way
        # Unraid's shfs and NFS silly rename do.
        folder = Path(path)
        for entry in folder.iterdir():
            if not entry.name.startswith(".fuse_hidden"):
                entry.unlink()
        (folder / ".fuse_hidden00000f2b00000009").write_bytes(b"x")

    monkeypatch.setattr(library.shutil, "rmtree", stubborn_rmtree)
    monkeypatch.setattr(library.time, "sleep", lambda _s: None)
    results = import_rom(download, resolve("gba"), root)
    monkeypatch.setattr(library.shutil, "rmtree", real_rmtree)

    assert len(results) == 1 and results[0].ok, results[0].reason
    published = root / "gba" / "Game (USA).gba"
    assert published.read_bytes() == b"\x01" * 4096
    leftovers = [p for p in (root / "gba").iterdir() if p.name.startswith(".romarr-import-")]
    assert leftovers and only_releasing_files(leftovers[0])


def test_staging_dir_is_removed_normally(tmp_path):
    with staging_dir(tmp_path) as staging:
        (Path(staging) / "a.bin").write_bytes(b"a")
    assert not Path(staging).exists()


def test_staging_dir_never_masks_the_real_error(tmp_path):
    try:
        with staging_dir(tmp_path):
            raise ValueError("empty ROM payload")
    except ValueError as exc:
        assert str(exc) == "empty ROM payload"


def test_only_releasing_files(tmp_path):
    folder = tmp_path / ".romarr-import-x"
    folder.mkdir()
    assert not only_releasing_files(folder)
    (folder / ".nfs000000001").write_bytes(b"x")
    assert only_releasing_files(folder)
    (folder / "Game.gba").write_bytes(b"x")
    assert not only_releasing_files(folder)
    assert remove_staging(folder)


def test_health_removes_a_staging_folder_holding_only_released_files(tmp_path):
    from romarr.health import orphan_folders

    root = tmp_path / "roms"
    done = root / "gba" / ".romarr-import-done"
    done.mkdir(parents=True)
    (done / ".fuse_hidden0001").write_bytes(b"x")
    stopped = root / "gba" / ".romarr-import-stopped"
    stopped.mkdir()
    (stopped / "Game.gba").write_bytes(b"x")
    old = time.time() - 7 * 3600
    for folder in (done, stopped):
        os.utime(folder, (old, old))

    class Service:
        game_libraries = [({"path": str(root)}, None)]

        @staticmethod
        def library_root(cfg):
            return Path(cfg["path"])

    found = orphan_folders(Service())
    assert [Path(r["path"]).name for r in found["staging"]] == [".romarr-import-stopped"]
    assert not done.exists()
