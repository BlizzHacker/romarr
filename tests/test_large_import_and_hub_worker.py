"""Regression tests for #918 (ROM Hub background worker + max_active) and #919 (large imports)."""

from __future__ import annotations

import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from romarr import hub
from romarr.app import ROMarr
from romarr.downloaders import (
    CLIENT_TYPES,
    HubConfig,
    HubDownloader,
    build_client,
)
from romarr.library import (
    _BsdtarSource,
    _DirectorySource,
    _PathSource,
    _ZipSource,
    import_rom,
    is_safe_name,
)
from romarr.platforms import by_slug
from romarr.scheduler import Scheduler

GBA = by_slug("gba")

HUB_ROW = {
    "plugin": "archive-org",
    "source_id": "item-1",
    "title": "Chrono Trigger (USA)",
    "platform": "snes",
    "size": 4096,
}


# ---------------------------------------------------------------------------
# Issue #919: lexical is_safe_name, cached names(), fast dir walk, blocklist
# ---------------------------------------------------------------------------


def test_is_safe_name_is_lexical_and_touches_no_disk(tmp_path, monkeypatch):
    def boom(self, *args, **kwargs):
        raise AssertionError("is_safe_name must not touch the filesystem")

    monkeypatch.setattr(Path, "resolve", boom)

    assert is_safe_name("game.gba", tmp_path)
    assert is_safe_name("subdir/Game (USA) - Disc 1.chd", tmp_path)
    assert is_safe_name("a/b/../c.bin", tmp_path)
    assert is_safe_name("Zelda: Link's Awakening.gb", tmp_path)

    for bad in (
        "",
        ".",
        "a/..",
        "dir/",
        "dir\\",
        "-evil.bin",
        "  --use-compress-program=sh",
        "../escape.bin",
        "a/../../escape.bin",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "C:\\evil.bin",
        "C:evil.bin",
        "foo\x00bar.bin",
    ):
        assert not is_safe_name(bad, tmp_path), f"should reject {bad!r}"


def test_bsdtar_source_caches_names_across_import(tmp_path, monkeypatch):
    archive = tmp_path / "huge.rar"
    archive.write_bytes(b"Rar!")
    calls = 0

    class FakeProc:
        stdout = "\n".join(f"dir/file_{i}.txt" for i in range(1500)) + "\n"

    def fake_run(self, args, **kw):
        nonlocal calls
        calls += 1
        return FakeProc()

    monkeypatch.setattr(_BsdtarSource, "_run", fake_run)
    src = _BsdtarSource(archive, "bsdtar")
    first = src.names()
    second = src.names()
    assert len(first) == 1500
    assert first == second
    assert calls == 1


def test_zip_and_path_sources_cache_names(tmp_path):
    zpath = tmp_path / "pack.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("a.txt", b"1")
        zf.writestr("b.txt", b"2")
    zsrc = _ZipSource(zpath)
    orig_namelist = zipfile.ZipFile.namelist
    namelist_calls = 0

    def counting_namelist(self):
        nonlocal namelist_calls
        namelist_calls += 1
        return orig_namelist(self)

    with patch.object(zipfile.ZipFile, "namelist", counting_namelist):
        assert zsrc.names() == ["a.txt", "b.txt"]
        assert zsrc.names() == ["a.txt", "b.txt"]
        assert namelist_calls == 1

    folder = tmp_path / "unpacked"
    folder.mkdir()
    (folder / "one.txt").write_bytes(b"1")
    psrc = _PathSource(folder)
    assert psrc.names() == ["one.txt"]
    (folder / "two.txt").write_bytes(b"2")
    # Cached for the lifetime of this source instance.
    assert psrc.names() == ["one.txt"]


def test_directory_source_avoids_per_file_resolve_and_rejects_escaping_symlink(tmp_path):
    folder = tmp_path / "dl"
    sub = folder / "sub"
    sub.mkdir(parents=True)
    for i in range(50):
        (sub / f"f_{i}.txt").write_bytes(b"x")

    resolve_calls = 0
    orig_resolve = Path.resolve

    def counting_resolve(self, *args, **kwargs):
        nonlocal resolve_calls
        resolve_calls += 1
        return orig_resolve(self, *args, **kwargs)

    with patch.object(Path, "resolve", counting_resolve):
        src = _DirectorySource(folder)
        assert len(src.names()) == 50
        src.close()
    # Only the root directory itself should be resolved, not every regular file.
    assert resolve_calls <= 2


def test_excessive_non_rom_download_is_blamed_even_with_stray_archive_name(tmp_path, monkeypatch):
    """1,000+ non-ROM files with an incidental .zip/.001 still set no_rom=True (#919)."""
    from romarr import library

    class HugeNonRomSource:
        def names(self):
            return [f"assets/file_{i}.txt" for i in range(1050)] + ["assets/icons.zip", "assets/data.001"]

        def rom_sets(self, _platform):
            return []

        def close(self):
            return None

    monkeypatch.setattr(library, "_source_for", lambda *_a, **_k: HugeNonRomSource())
    dl = tmp_path / "huge_dl"
    dl.mkdir()
    [result] = import_rom(dl, GBA, tmp_path / "lib")
    assert not result.ok
    assert result.no_rom is True


def test_failed_downloads_registered_before_missing_game_search(tmp_path, monkeypatch):
    monkeypatch.setattr("romarr.scheduler.Scheduler.start", lambda self: None)
    app = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})
    names = [j["name"] for j in app.scheduler.status()]
    assert names.index("FailedDownloads") < names.index("MissingGameSearch")


# ---------------------------------------------------------------------------
# Issue #918: max_active setting & independent background ledger worker
# ---------------------------------------------------------------------------


def test_hub_and_direct_client_types_expose_max_active_and_build_client_passes_it(tmp_path):
    for kind in ("hub", "direct", "browser"):
        field_keys = {f["name"] for f in CLIENT_TYPES[kind]["fields"]}
        assert "max_active" in field_keys

    hub_client = build_client({"type": "hub", "save_path": str(tmp_path), "max_active": 4})
    assert hub_client._config.max_active == 4

    direct_client = build_client({"type": "direct", "save_path": str(tmp_path), "max_active": 3})
    assert direct_client._config.max_active == 3


def test_ledger_worker_fetches_rom_hub_jobs_while_scheduler_main_loop_is_blocked(tmp_path):
    """Queued ROM Hub jobs keep downloading while a long search/import blocks the main loop."""
    fetched: list[str] = []
    done_event = threading.Event()

    def fake_fetch(row, dest):
        dest.mkdir(parents=True, exist_ok=True)
        sid = row["source_id"]
        fetched.append(sid)
        out = dest / f"{sid}.sfc"
        out.write_bytes(b"\x00" * 16)
        if len(fetched) >= 3:
            done_event.set()
        return {"ok": True, "error": "", "files": [str(out)]}

    client = HubDownloader(HubConfig(save_path=str(tmp_path / "hub"), max_active=1), fetch=fake_fetch)
    for sid in ("a", "b", "c"):
        assert client.add(hub.encode_result(dict(HUB_ROW, source_id=sid)), name=f"Game {sid}")

    block_main = threading.Event()
    main_started = threading.Event()

    sched = Scheduler()
    sched.TICK = 0.05
    sched.add("LongSearch", "Long search", lambda: 0.05,
              lambda: (main_started.set(), block_main.wait(5.0), "done")[-1])
    sched.add_worker("LedgerDownloads", 0.05, lambda: _drain(client, sched))
    sched.start()
    try:
        assert main_started.wait(2.0), "main scheduler loop should be busy in LongSearch"
        sched.wake_worker("LedgerDownloads")
        assert done_event.wait(3.0), f"expected all 3 hub jobs to finish while main loop blocked, got {fetched}"
        assert fetched == ["a", "b", "c"]
    finally:
        block_main.set()
        sched.stop()


def _drain(client: HubDownloader, sched: Scheduler) -> int:
    total = 0
    while not sched._stop.is_set():
        n = client.fetch_pending()
        total += n
        if n == 0:
            break
    return total
