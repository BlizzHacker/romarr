"""Issue #545: ROMarr flooded a NAS with reads and writes.

Three repeat reads are gone: the post-import reconcile walked and hashed a
whole platform folder even with nothing on that platform wanted, its hashes
were forgotten at every restart, and a download waiting for review in Queue
was previewed (and virus scanned) again every minute.
"""

from __future__ import annotations

import hashlib
from xml.sax.saxutils import quoteattr

from romarr.app import ROMarr
from romarr.dat import DatIndex, parse_dat
from romarr.store import QueueItem

BODY = b"verified-rom-bytes-" + b"y" * 512


def _dat(game_name: str) -> DatIndex:
    xml = ("<datafile><header><name>Test</name></header>"
           "<game name=%s><rom name=%s size=%s sha1=%s/></game></datafile>"
           % (quoteattr(game_name), quoteattr(game_name + ".sfc"),
              quoteattr(str(len(BODY))), quoteattr(hashlib.sha1(BODY).hexdigest())))
    index = DatIndex()
    index.add(parse_dat(xml))
    return index


def _svc(tmp_path) -> ROMarr:
    s = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                "LIBRARY_KIND": "folder",
                "LIBRARY_PATH": str(tmp_path / "roms")})
    s.dats = _dat("Fantastic Night Dreams - Cotton (Japan)")
    folder = tmp_path / "roms" / "snes"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Cotton.smc").write_bytes(BODY)
    return s


def test_reconcile_reads_nothing_when_the_platform_has_no_wanted_titles(tmp_path, monkeypatch):
    s = _svc(tmp_path)
    hashed = []
    monkeypatch.setattr(s, "_reconcile_file_hashes", lambda path, platform: hashed.append(path) or ())
    result = s.reconcile_platform("snes")
    assert result["count"] == 0 and result.get("skipped")
    assert hashed == []


def test_reconcile_hashes_survive_a_restart(tmp_path, monkeypatch):
    s = _svc(tmp_path)
    s.store.want("Some Other Game", "snes")
    s.reconcile_platform("snes")
    assert (tmp_path / "reconcile-hashes.json").is_file()

    from romarr import library as lib

    def forbid(*a, **k):
        raise AssertionError("re-hashed an unchanged library file after restart")

    again = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                    "LIBRARY_KIND": "folder",
                    "LIBRARY_PATH": str(tmp_path / "roms")})
    again.dats = s.dats
    monkeypatch.setattr(lib, "_source_for", forbid)
    again.store.want("Cotton - Fantastic Night Dreams", "snes")
    assert again.reconcile_platform("snes")["count"] == 1


def test_a_download_waiting_for_review_is_not_reread_every_sweep(tmp_path):
    s = _svc(tmp_path)
    download = tmp_path / "dl" / "Bundle"
    download.mkdir(parents=True)
    (download / "game.sfc").write_bytes(BODY)
    item = QueueItem("Bundle", "snes", "Bundle", 1, "import-review")
    assert s._review_unchanged(item, download) is False   # first look runs
    assert s._review_unchanged(item, download) is True    # nothing moved
    (download / "extra.sfc").write_bytes(b"new")
    assert s._review_unchanged(item, download) is False   # a change runs again
    item.import_intent = {"token": "x"}
    assert s._review_unchanged(item, download) is False   # an answer always runs


def test_a_change_inside_a_nested_folder_reruns_the_review(tmp_path):
    import os

    s = _svc(tmp_path)
    game = tmp_path / "dl" / "Bundle" / "Game"
    game.mkdir(parents=True)
    payload = game / "payload.sfc"
    payload.write_bytes(BODY)
    item = QueueItem("Bundle", "snes", "Bundle", 1, "import-review")
    bundle = tmp_path / "dl" / "Bundle"
    assert s._review_unchanged(item, bundle) is False
    assert s._review_unchanged(item, bundle) is True
    before = (bundle.stat().st_mtime_ns, game.stat().st_mtime_ns)
    payload.write_bytes(BODY + b"changed")
    os.utime(bundle, ns=(before[0], before[0]))
    os.utime(game, ns=(before[1], before[1]))
    assert s._review_unchanged(item, bundle) is False


def test_a_failed_scan_is_retried_on_the_next_sweep(tmp_path):
    s = _svc(tmp_path)
    download = tmp_path / "dl" / "Bundle"
    download.mkdir(parents=True)
    (download / "game.sfc").write_bytes(BODY)
    item = QueueItem("Bundle", "snes", "Bundle", 1, "import-review")
    assert s._review_unchanged(item, download) is False
    s._forget_review_stamp(item, download)
    assert s._review_unchanged(item, download) is False


def test_overlapping_cache_saves_publish_valid_json(tmp_path):
    import json
    import threading

    s = _svc(tmp_path)
    cache, lock = s._reconcile_cache()
    errors = []

    def save(n):
        try:
            for i in range(20):
                with lock:
                    cache[(f"/x/{n}-{i}", False, i, i, i)] = ({"sha1": "a" * 40},)
                    s._reconcile_cache_dirty = True
                s._save_reconcile_hashes()
        except (OSError, ValueError) as err:  # pragma: no cover - the failure guarded
            errors.append(err)

    threads = [threading.Thread(target=save, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    rows = json.loads((tmp_path / "reconcile-hashes.json").read_text())
    assert len(rows) == 80
    assert not list(tmp_path.glob(".reconcile-hashes.json.*"))


def test_a_huge_download_stops_listing_at_the_cap(tmp_path, monkeypatch):
    s = _svc(tmp_path)
    big = tmp_path / "dl" / "Big"
    big.mkdir(parents=True)
    for i in range(12):
        (big / f"f{i}.bin").write_bytes(b"x")
    monkeypatch.setattr(ROMarr, "_DOWNLOAD_STAMP_MAX", 5)
    calls = []
    import romarr.app as app_mod

    original = app_mod.os.scandir

    def counting(path):
        it = original(path)

        class Wrap:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                it.close()

            def __iter__(self):
                for entry in it:
                    calls.append(entry.name)
                    yield entry
        return Wrap()

    monkeypatch.setattr(app_mod.os, "scandir", counting)
    assert s._download_stamp(big) is None
    assert len(calls) <= 6
