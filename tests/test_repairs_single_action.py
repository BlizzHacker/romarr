"""One repair action: the picker skips the replaced file, and a patched release is built from its clean base."""

import hashlib
import zlib

import pytest
import requests

from romarr import retroachievements as ra
from romarr.app import QueueItem, ROMarr
from romarr.selection import Release
from tests.test_repairs_app import USA, handoff_for, library, served  # noqa: F401 - fixture
from tests.test_rom_patches import SNES_BASE, SNES_TARGET, ups

PATCH_URL = "https://github.com/RetroAchievements/RAPatches/raw/main/SNES/ct.zip"
ENGLISH = "Clock Tower (Japan) (En) (v1.01) (Aeon Genesis)"


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def _service(tmp_path):
    lib = tmp_path / "roms"
    (lib / "snes").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib), "ROMARR_API_KEY": "k",
                      "ROMARR_RETROACHIEVEMENTS_API_KEY": "ra-key"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    return svc, lib


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Clock Tower", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def sweep(svc, tmp_path, game, name, data):
    folder = tmp_path / "dl"
    folder.mkdir(exist_ok=True)
    drop = folder / name
    drop.write_bytes(data)
    item = QueueItem(game=game, platform="snes", release=game, indexer="x", seeders=1, state="grabbed",
                     download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    svc._import_finished()
    return item


def _release(title):
    return Release(title=title, size=1_048_576, seeders=5, categories=(1000,),
                   download_url="https://example.org/" + title, protocol="torrent", indexer="hub:test")


@pytest.fixture
def picker(tmp_path, monkeypatch):
    svc, lib = _service(tmp_path)
    old = lib / "snes" / "Alien 3 (USA) (Rev 1).zip"
    old.write_bytes(b"rev 1")
    grabbed = []
    monkeypatch.setattr(svc, "downloads_allowed", lambda: True)
    monkeypatch.setattr(svc, "grab", lambda pick, *a, **k: grabbed.append(pick.title) or {"ok": True,
                                                                                         "release": pick.title})
    return svc, old, grabbed, monkeypatch


def test_a_replacement_never_grabs_the_file_it_replaces(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.request_replacement("Alien 3", "snes", str(old), [md5(USA)])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [_release("Alien 3 (USA) (Rev 1).zip")])
    out = svc.request("Alien 3", "snes")
    assert not out["ok"] and grabbed == [], "the same file is never its own replacement"
    assert "1 is the file being replaced" in out["error"], out


def test_a_replacement_tries_the_releases_it_names_first(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.request_replacement("Alien 3", "snes", str(old), [md5(USA)], names=["Alien 3 (USA)"])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [
        _release("Alien 3 (USA) (Rev 1).zip"), _release("Alien 3 (Europe).zip"), _release("Alien 3 (USA).zip")])
    assert svc.request("Alien 3", "snes")["ok"]
    assert grabbed == ["Alien 3 (USA).zip"]


def test_without_a_named_match_the_other_releases_are_still_tried(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.request_replacement("Alien 3", "snes", str(old), [md5(USA)], names=["Alien 3 (USA)"])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [
        _release("Alien 3 (USA) (Rev 1).zip"), _release("Alien 3 (Europe).zip")])
    assert svc.request("Alien 3", "snes")["ok"] and grabbed == ["Alien 3 (Europe).zip"]


def test_an_ordinary_request_is_picked_as_before(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.want("Alien 3", "snes")
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [_release("Alien 3 (USA) (Rev 1).zip")])
    assert svc.request("Alien 3", "snes")["ok"] and grabbed == ["Alien 3 (USA) (Rev 1).zip"]


@pytest.fixture
def patching(tmp_path, monkeypatch):
    svc, lib = _service(tmp_path)
    old = lib / "snes" / "Clock Tower (Japan) (Translated).sfc"
    old.write_bytes(b"\x05" * 8192)
    listed = {"status": "available", "game_id": 2374, "name": ENGLISH + ".sfc", "url": PATCH_URL}
    calls = []
    monkeypatch.setattr(ra.Catalogue, "patch_for", lambda _s, p, k, d: calls.append(d) or dict(listed))
    patches = [("Clock Tower (En).ups", ups(SNES_BASE, SNES_TARGET))]
    monkeypatch.setattr(ra, "fetch_patches", lambda url, suffixes, limit: list(patches))
    code, out = svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)],
                                        names=["Clock Tower (Japan)"], bases=[md5(SNES_BASE)])
    assert code == 200 and out["base_hashes"] == [md5(SNES_BASE)], out
    return svc, lib, old, listed, patches, calls, tmp_path


def history(svc, kind):
    return [e for e in svc.store.history(500) if e["kind"] == kind]


def test_a_clean_base_is_patched_on_import_and_replaces_the_old_file(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    item = sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert item.state == "imported", history(svc, "failed")
    out = lib / "snes" / (ENGLISH + ".sfc")
    assert out.read_bytes() == SNES_TARGET, "the patched release is published under its own name"
    assert not (lib / "snes" / "Clock Tower (Japan).sfc").exists(), "the clean base itself is not filed"
    assert not old.exists(), "the old file is retired after the verified import"
    assert calls == [md5(SNES_TARGET)], "the patch is the one listed for the required hash"
    [patched] = history(svc, "patched")
    assert md5(SNES_BASE) in patched["detail"] and PATCH_URL in patched["detail"]
    assert history(svc, "replaced") and not svc.store.wants("Clock Tower", "snes")


def test_a_base_no_listed_patch_fits_is_refused(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    patches[:] = [("Other.ups", ups(SNES_BASE, SNES_BASE[:50] + b"OTHER" + SNES_BASE[55:]))]
    item = sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert item.state == "import-failed" and item.release_fault is True
    assert item.refused_hash == md5(SNES_BASE), "the right base is blocked by its hash, so wanting it again lifts it"
    assert any("no RetroAchievements patch turns it into" in e["detail"] for e in history(svc, "failed"))
    assert old.exists() and sorted(p.name for p in (lib / "snes").iterdir()) == [old.name]


def test_an_unreachable_patch_keeps_the_download_for_a_retry(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    listed["status"] = "busy"
    item = sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert item.state == "import-failed" and item.release_fault is not True
    assert any("kept for a retry" in e["detail"] for e in history(svc, "failed"))
    assert old.exists() and not (lib / "snes" / (ENGLISH + ".sfc")).exists()


def test_the_required_release_itself_still_imports_unpatched(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    item = sweep(svc, tmp, "Clock Tower", ENGLISH + ".sfc", SNES_TARGET)
    assert item.state == "imported" and calls == [], "no patch is fetched for the release itself"
    assert not old.exists()


def test_a_base_is_only_patched_when_the_request_names_it(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)])
    assert svc.store.base_hashes("Clock Tower", "snes") == []
    item = sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert item.state == "import-failed"
    assert any("is not one this request requires" in e["detail"] for e in history(svc, "failed"))
    assert old.exists() and calls == []


def test_clearing_the_required_hashes_clears_the_names_and_bases(patching):
    svc = patching[0]
    assert svc.store.set_required_hashes("Clock Tower", "snes", [])
    assert svc.store.base_hashes("Clock Tower", "snes") == [] == svc.store.release_names("Clock Tower", "snes")


@pytest.mark.parametrize("field,value", [("names", "Alien 3"), ("names", ["x" * 301]), ("bases", ["nope"])])
def test_bad_names_or_bases_are_refused(patching, field, value):
    svc, lib, old, *_ = patching
    code, out = svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)], **{field: value})
    assert code == 400 and not out["ok"]


# The repairs page's single action.

def test_repair_searches_for_an_unpatched_release(library, monkeypatch):
    svc, root, rev1, base, old_ct = library
    searched = []
    monkeypatch.setattr(svc, "request", lambda game, slug: searched.append(game) or {
        "ok": False, "error": "no usable release among 0 result(s)"})
    alien = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 273)
    code, out = svc.repair_case(alien["key"], md5(USA).upper())
    assert code == 200 and out["action"] == "search" and out["found"] is False, out
    assert "stays on Wanted" in out["message"] and searched == ["Alien 3"]
    assert svc.store.required_hashes("Alien 3", "snes") == [md5(USA)]
    assert svc.store.release_names("Alien 3", "snes") == ["Alien 3 (USA)"]
    assert svc.store.base_hashes("Alien 3", "snes") == []


def test_repair_patches_a_base_already_in_a_folder_library(library, monkeypatch):
    svc, root, rev1, base, old_ct = library
    monkeypatch.setattr(ra.Catalogue, "patch_for", lambda _s, p, k, d: {
        "status": "available", "game_id": 2374, "name": ENGLISH, "url": PATCH_URL})
    monkeypatch.setattr(ra, "fetch_patches", lambda *a: [("English.ups", ups(SNES_BASE, SNES_TARGET))])
    assert svc.save_repairs_handoff(handoff_for(old_ct))[0] == 200
    ct = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374)
    assert ct["candidates"][0]["patch_base"], "the base is in the library"
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "patch" and out["replaced"]["ok"] is True, out
    assert not old_ct.exists() and base.read_bytes() == SNES_BASE
    assert not svc.store.wants("Clock Tower", "snes"), "nothing is downloaded"


def test_repair_downloads_the_base_when_the_library_has_none(library, monkeypatch):
    svc, root, rev1, base, old_ct = library
    svc._library_cache = ([g for g in svc._library_cache[0] if g.local_path != str(base)], 0, "")
    base.unlink()
    monkeypatch.setattr(svc, "request", lambda game, slug: {"ok": True, "release": "Clock Tower (Japan).zip"})
    data = handoff_for(old_ct)
    data["items"][0]["candidates"].append({"name": "Clock Tower (Japan)", "expected_hash": md5(SNES_BASE),
                                           "english": "unknown"})
    assert svc.save_repairs_handoff(data)[0] == 200
    ct = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374)
    english = next(c for c in ct["candidates"] if c["hash"] == md5(SNES_TARGET))
    assert english["bases"] == [{"name": "Clock Tower (Japan)", "hash": md5(SNES_BASE)}]
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "base-and-patch" and out["found"] is True, out
    assert "Clock Tower (Japan).zip" in out["message"]
    game = out["game"]
    assert svc.store.required_hashes(game, "snes") == [md5(SNES_TARGET)]
    assert svc.store.base_hashes(game, "snes") == [md5(SNES_BASE)]
    assert svc.store.release_names(game, "snes")[0] == "Clock Tower (Japan)", "the base's name is searched first"


def test_a_repair_with_many_clean_bases_stays_within_the_request_limits(library, monkeypatch):
    from romarr import repairs
    svc, root, rev1, base, old_ct = library
    svc._library_cache = ([g for g in svc._library_cache[0] if g.local_path != str(base)], 0, "")
    base.unlink()
    monkeypatch.setattr(svc, "request", lambda game, slug: {"ok": True, "release": "Clock Tower (Japan).zip"})
    many = tuple(repairs.Candidate(f"Clock Tower (Base {n})", f"{n:032x}") for n in range(70))
    monkeypatch.setattr(repairs, "patch_bases", lambda case, candidate: many if candidate.patch_url else ())
    assert svc.save_repairs_handoff(handoff_for(old_ct))[0] == 200
    ct = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374)
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "base-and-patch", out
    game = out["game"]
    assert len(svc.store.base_hashes(game, "snes")) == 63
    assert ENGLISH in svc.store.release_names(game, "snes"), "the chosen release stays in the request"


def test_repair_refuses_unknown_cases_and_releases_over_http(library):
    svc, *_ = library
    alien = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 273)
    server, url = served(svc)
    try:
        post = lambda body: requests.post(url + "/api/v1/repairs/repair", json=body, timeout=10,  # noqa: E731
                                          headers={"X-Api-Key": "k"})
        assert post({"key": "snes:" + "0" * 32, "hash": md5(USA)}).status_code == 404
        assert post({"key": alien["key"], "hash": "0" * 32}).status_code == 400
        assert post({"key": 5, "hash": md5(USA)}).status_code == 400
    finally:
        server.shutdown()


# -- a clean base named by a loaded DAT ------------------------------------------
#
# RetroAchievements often supports only the patched release (a translation) and
# links its patch without naming the clean ROM it applies to. A loaded No-Intro
# DAT names the original: the patched name's leading tags.

def _dat(name, data, dat_name="Nintendo - Super Nintendo Entertainment System (20261224-123524)"):
    from xml.sax.saxutils import quoteattr
    from romarr.dat import DatIndex, parse_dat
    index = DatIndex()
    import zlib
    index.add(parse_dat("<datafile><header><name>%s</name></header><game name=%s><rom name=%s size=%s crc=%s md5=%s/>"
                        "</game></datafile>" % (dat_name, quoteattr(name), quoteattr(name + ".sfc"),
                                                quoteattr(str(len(data))), quoteattr(f"{zlib.crc32(data):08x}"),
                                                quoteattr(md5(data)))))
    return index


@pytest.fixture
def patched_only(library, monkeypatch):
    """Clock Tower's set lists only the English translation, with its patch and no base."""
    svc, root, rev1, base, old_ct = library
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: (
        {"status": "available", "games": [{"game_id": 2374, "title": "Clock Tower"}]}
        if name.startswith("Clock Tower") else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, p, k, gid: {
        "status": "available", "game_id": gid, "title": "Clock Tower",
        "releases": [{"name": ENGLISH, "hash": md5(SNES_TARGET), "labels": [], "patch_url": PATCH_URL,
                      "english": "explicit"}]})
    monkeypatch.setattr(ra.Catalogue, "patch_for", lambda _s, p, k, d: {
        "status": "available", "game_id": 2374, "name": ENGLISH, "url": PATCH_URL})
    monkeypatch.setattr(ra, "fetch_patches", lambda *a: [("English.ups", ups(SNES_BASE, SNES_TARGET))])
    return svc, root, base, old_ct


def _clock_tower(svc):
    return next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374)


def test_without_a_dat_a_patched_only_release_has_no_base(patched_only):
    svc, root, base, old_ct = patched_only
    ct = _clock_tower(svc)
    assert ct["candidates"][0]["bases"] == [] and "patch_base" not in ct["candidates"][0]
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 409 and "is made for a ROM with CRC32" in out["error"], out
    assert "Nothing was downloaded" in out["error"] and old_ct.exists()
    assert "No DAT is loaded for Super Nintendo" in out["error"], "a DAT could have named the base"
    assert not svc.store.wants("Clock Tower", "snes")


def test_a_dat_names_the_clean_base_to_download(patched_only, monkeypatch):
    svc, root, base, old_ct = patched_only
    svc._library_cache = ([g for g in svc._library_cache[0] if g.local_path != str(base)], 0, "")
    base.unlink()
    svc.dats = _dat("Clock Tower (Japan)", SNES_BASE)
    searched = []
    monkeypatch.setattr(svc, "request", lambda game, slug: searched.append(game) or {
        "ok": True, "release": "Clock Tower (Japan).zip"})
    ct = _clock_tower(svc)
    assert ct["candidates"][0]["bases"] == [{"name": "Clock Tower (Japan)", "hash": md5(SNES_BASE)}], \
        "the longest run of the name's leading tags that is a DAT entry"
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "base-and-patch", out
    game = out["game"]
    assert svc.store.base_hashes(game, "snes") == [md5(SNES_BASE)]
    assert svc.store.required_hashes(game, "snes") == [md5(SNES_TARGET)], "the output hash is still required"
    assert svc.store.release_names(game, "snes")[0] == "Clock Tower (Japan)" and searched


def test_a_dat_base_already_in_the_library_is_patched_in_place(patched_only):
    svc, root, base, old_ct = patched_only
    svc.dats = _dat("Clock Tower (Japan)", SNES_BASE)
    ct = _clock_tower(svc)
    assert ct["candidates"][0]["patch_base"], "the library's own clean original"
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "patch" and out["replaced"]["ok"] is True, out
    assert not old_ct.exists() and base.read_bytes() == SNES_BASE
    assert not svc.store.wants("Clock Tower", "snes"), "nothing is downloaded"


def test_a_dat_for_another_platform_or_another_release_names_nothing(patched_only):
    svc, *_ = patched_only
    svc.dats = _dat("Clock Tower (Japan)", SNES_BASE, dat_name="Nintendo - Game Boy Advance (20261221-110137)")
    assert _clock_tower(svc)["candidates"][0]["bases"] == []
    svc.dats = _dat("Clock Tower (Japan) (Rev 1)", SNES_BASE)
    assert _clock_tower(svc)["candidates"][0]["bases"] == [], "only the name's own leading tags"


def _index(*dats):
    """A DAT index from (dat name, [(game name, size, md5)]) pairs."""
    from xml.sax.saxutils import quoteattr
    from romarr.dat import DatIndex, parse_dat
    index = DatIndex()
    for dat_name, games in dats:
        body = "".join("<game name=%s><rom name=%s size=%s md5=%s/></game>" % (
            quoteattr(name), quoteattr(name + ".rom"), quoteattr(str(size)), quoteattr(digest))
            for name, size, digest in games)
        index.add(parse_dat(f"<datafile><header><name>{dat_name}</name></header>{body}</datafile>"))
    return index


SNES_DAT = "Nintendo - Super Nintendo Entertainment System (20261224-123524)"


def test_a_dat_base_ignores_square_bracket_tags_after_the_region(patched_only):
    svc, *_ = patched_only
    svc.dats = _index((SNES_DAT, [("Example (Japan)", 8192, "a" * 32)]))
    assert svc._dat_bases("snes", "Example (Japan) [T-En by Someone].sfc") == [
        {"name": "Example (Japan)", "hash": "a" * 32}]
    assert svc._dat_bases("snes", "Example (Japan).sfc") == [], "never the release's own name"


def test_the_longest_dat_base_wins_whichever_dat_lists_it(patched_only):
    svc, *_ = patched_only
    for order in (1, -1):
        svc.dats = _index(*[(SNES_DAT, [("Example (Japan)", 8192, "a" * 32)]),
                            (SNES_DAT + " (Rev)", [("Example (Japan) (Rev 1)", 8192, "b" * 32)])][::order])
        assert svc._dat_bases("snes", "Example (Japan) (Rev 1) (En) (Translator).sfc") == [
            {"name": "Example (Japan) (Rev 1)", "hash": "b" * 32}], order


def test_a_headered_nes_dat_entry_is_not_a_retroachievements_hash(patched_only):
    svc, *_ = patched_only
    svc.dats = _index(("Nintendo - Nintendo Entertainment System (Headered)",
                       [("Example (Japan)", 16 + 262144, "c" * 32)]))
    assert svc._dat_bases("nes", "Example (Japan) (En) (Translator).nes") == []
    svc.dats = _index(("Nintendo - Nintendo Entertainment System (Headerless)",
                       [("Example (Japan)", 262144, "d" * 32)]))
    assert svc._dat_bases("nes", "Example (Japan) (En) (Translator).nes") == [
        {"name": "Example (Japan)", "hash": "d" * 32}]


def test_a_snes_dat_entry_with_a_copier_header_is_not_a_retroachievements_hash(patched_only):
    svc, *_ = patched_only
    svc.dats = _index((SNES_DAT, [("Example (Japan)", 512 + 1048576, "e" * 32)]))
    assert svc._dat_bases("snes", "Example (Japan) (En).sfc") == []


def test_repairs_do_not_wait_for_dats_still_loading(patched_only):
    import threading
    svc, *_ = patched_only
    svc.dats = _index((SNES_DAT, [("Example (Japan)", 8192, "a" * 32)]))
    svc.__dict__["_dats_ready"] = threading.Event()  # a background load still running
    answer = []
    worker = threading.Thread(target=lambda: answer.append(
        svc._dat_bases("snes", "Example (Japan) (En).sfc")), daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert answer == [[{"name": "Example (Japan)", "hash": "a" * 32}]], \
        "the Repairs page waited for the DAT load, or ignored the DATs loaded so far"


# -- the patch's own record of its base -------------------------------------------

def test_the_patch_names_its_base_whatever_the_release_name_suggests(patched_only, monkeypatch):
    """The DAT's entry for the name is not the patch's base; another entry, by CRC32, is."""
    svc, root, base, old_ct = patched_only
    svc._library_cache = ([g for g in svc._library_cache[0] if g.local_path != str(base)], 0, "")
    base.unlink()
    other = bytes(reversed(SNES_BASE))
    index = _dat("Clock Tower (Japan)", other)  # what the name suggests, but not the patch's base
    index.add(_dat("Clock Tower (Japan) (Rev 1)", SNES_BASE).dats[0])  # what the patch is made for
    svc.dats = index
    monkeypatch.setattr(svc, "request", lambda game, slug: {"ok": True, "release": "x"})
    ct = _clock_tower(svc)
    assert ct["candidates"][0]["bases"][0]["name"] == "Clock Tower (Japan)", "the page shows the name's guess"
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "base-and-patch", out
    assert svc.store.base_hashes(out["game"], "snes") == [md5(SNES_BASE)], "the patch's own base"
    assert svc.store.release_names(out["game"], "snes")[0] == "Clock Tower (Japan) (Rev 1)"


def test_a_patch_made_for_a_rom_nobody_has_downloads_nothing(patched_only, monkeypatch):
    svc, root, base, old_ct = patched_only
    svc._library_cache = ([g for g in svc._library_cache[0] if g.local_path != str(base)], 0, "")
    base.unlink()
    svc.dats = _dat("Clock Tower (Japan)", bytes(reversed(SNES_BASE)))
    searched = []
    monkeypatch.setattr(svc, "request", lambda game, slug: searched.append(game) or {"ok": True})
    code, out = svc.repair_case(_clock_tower(svc)["key"], md5(SNES_TARGET))
    assert code == 409 and f"CRC32 {zlib.crc32(SNES_BASE):08x}" in out["error"], out
    assert "DAT is loaded" not in out["error"], "the platform's DAT is loaded and lists no such ROM"
    assert searched == [] and not svc.store.wants("Clock Tower", "snes"), "nothing is requested"


def test_the_case_file_the_patch_is_made_for_is_patched_directly(patched_only, monkeypatch):
    svc, root, base, old_ct = patched_only
    old_ct.write_bytes(SNES_BASE)  # the library's file is itself the patch's base
    svc._library_cache = ([g for g in svc._library_cache[0] if g.local_path != str(base)], 0, "")
    base.unlink()
    svc.dats = _dat("Clock Tower (Japan)", bytes(reversed(SNES_BASE)))
    monkeypatch.setattr(svc, "request", lambda game, slug: pytest.fail("nothing is searched for"))
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, d: {"status": "no_match"})
    code, out = svc.repair_case(_clock_tower(svc)["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "patch-current", out


def test_an_ips_member_beside_a_recorded_one_still_gets_its_try(patched_only, monkeypatch):
    """A UPS member made for some other ROM must not refuse the repair before an IPS member is tried."""
    svc, *_ = patched_only
    other = ups(bytes(reversed(SNES_BASE)), SNES_TARGET)
    monkeypatch.setattr(ra, "fetch_patches", lambda *a: [("Other.ups", other), ("Fix.ips", b"PATCH" + b"EOF")])
    ct = _clock_tower(svc)
    pick = ct["candidates"][0]
    checked = svc._bases_by_patch(ct, pick)
    assert not isinstance(checked, tuple), checked
    assert checked == pick, "the exact output hash decides, as before"



# -- saying when a DAT would name the base ----------------------------------------

def _ips_only(patched_only, monkeypatch):
    """An IPS patch records no base, and this one does not turn the case's file into the release."""
    svc, root, base, old_ct = patched_only
    svc._library_cache = ([g for g in svc._library_cache[0] if g.local_path != str(base)], 0, "")
    base.unlink()
    monkeypatch.setattr(ra, "fetch_patches", lambda *a: [("Fix.ips", b"PATCH" + b"EOF")])
    monkeypatch.setattr(svc, "request", lambda game, slug: pytest.fail("nothing is searched for"))
    return svc


def test_a_patch_with_no_base_and_no_dat_says_a_dat_would_name_one(patched_only, monkeypatch):
    svc = _ips_only(patched_only, monkeypatch)
    code, out = svc.repair_case(_clock_tower(svc)["key"], md5(SNES_TARGET))
    assert code == 400 and out["error"].startswith("No clean base is known"), out
    assert out["error"].endswith("No DAT is loaded for Super Nintendo, and its No-Intro DAT can name the "
                                 "clean base: add a DAT folder under Settings → Media Management, then "
                                 "try again."), out


def test_a_loaded_dat_for_the_platform_gets_no_dat_hint(patched_only, monkeypatch):
    svc = _ips_only(patched_only, monkeypatch)
    svc.dats = _index((SNES_DAT, [("Another Game (Japan)", 8192, "a" * 32)]))
    code, out = svc.repair_case(_clock_tower(svc)["key"], md5(SNES_TARGET))
    assert code == 400 and "No clean base is known" in out["error"], out
    assert "DAT" not in out["error"], "the SNES DAT is loaded; it just lists no base"


def test_a_dat_for_another_platform_still_gets_the_hint(patched_only, monkeypatch):
    svc = _ips_only(patched_only, monkeypatch)
    svc.dats = _index(("Nintendo - Game Boy Advance (20261224-000000)", [("Other (Japan)", 8192, "a" * 32)]))
    code, out = svc.repair_case(_clock_tower(svc)["key"], md5(SNES_TARGET))
    assert "No DAT is loaded for Super Nintendo" in out["error"], out


def test_while_dats_load_the_hint_says_to_wait(patched_only, monkeypatch):
    import threading
    svc = _ips_only(patched_only, monkeypatch)
    svc.__dict__["_dats_ready"] = threading.Event()  # a background load still running
    code, out = svc.repair_case(_clock_tower(svc)["key"], md5(SNES_TARGET))
    assert "DATs are still loading" in out["error"] and "No DAT is loaded" not in out["error"], out


def test_an_unreachable_patch_gets_no_dat_hint(patched_only, monkeypatch):
    svc = _ips_only(patched_only, monkeypatch)

    def unreachable(*a):
        raise OSError("down")
    monkeypatch.setattr(ra, "fetch_patches", unreachable)
    code, out = svc.repair_case(_clock_tower(svc)["key"], md5(SNES_TARGET))
    assert code == 400 and "could not be downloaded" in out["error"], out
    assert "DAT" not in out["error"], "a DAT would not fetch the patch"


def test_only_cartridge_platforms_get_the_dat_hint(patched_only):
    svc, *_ = patched_only
    assert svc._no_dat_hint("snes") and svc._no_dat_hint("genesis-slash-megadrive")
    assert svc._no_dat_hint("psx") == "" and svc._no_dat_hint("n64") == ""


def test_a_base_retroachievements_lists_is_patched_in_place_without_a_dat(library, monkeypatch):
    """The set lists the clean Japanese release: owned, it is patched where it is, DAT or not."""
    svc, root, rev1, base, old_ct = library
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: (
        {"status": "available", "games": [{"game_id": 2374, "title": "Clock Tower"}]}
        if name.startswith("Clock Tower") else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, p, k, gid: {
        "status": "available", "game_id": gid, "title": "Clock Tower",
        "releases": [{"name": ENGLISH, "hash": md5(SNES_TARGET), "labels": [], "patch_url": PATCH_URL,
                      "english": "explicit"},
                     {"name": "Clock Tower (Japan)", "hash": md5(SNES_BASE), "labels": [], "patch_url": "",
                      "english": ""}]})
    monkeypatch.setattr(ra.Catalogue, "patch_for", lambda _s, p, k, d: {
        "status": "available", "game_id": 2374, "name": ENGLISH, "url": PATCH_URL})
    monkeypatch.setattr(ra, "fetch_patches", lambda *a: [("English.ups", ups(SNES_BASE, SNES_TARGET))])
    ct = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374)
    english = next(c for c in ct["candidates"] if c["hash"] == md5(SNES_TARGET))
    assert english["bases_from"] == "listed" and english["patch_base"], english
    code, out = svc.repair_case(ct["key"], md5(SNES_TARGET))
    assert code == 200 and out["action"] == "patch", out


def test_an_owned_base_counts_only_in_the_cases_library_and_by_its_bytes(library, tmp_path):
    import zlib
    svc, root, rev1, base, old_ct = library
    sources = {(len(SNES_BASE), zlib.crc32(SNES_BASE))}
    bases = [{"name": "Clock Tower (Japan)", "hash": md5(SNES_BASE)}]
    found = svc._owned_base("snes", bases, sources, str(old_ct))
    assert found and found["library_id"] == "folder1", "the clean base beside the case's file"
    elsewhere = tmp_path / "elsewhere" / "Clock Tower (Japan) (Translated).sfc"
    elsewhere.parent.mkdir()
    elsewhere.write_bytes(b"\x05" * 8192)
    assert svc._owned_base("snes", bases, sources, str(elsewhere)) is None, "not for a file in another library"
    base.write_bytes(b"\x00" * 512 + SNES_BASE)  # a copier header: same RetroAchievements hash, other bytes
    svc.__dict__.pop("_ra_hash_cache", None)
    assert svc._owned_base("snes", bases, sources, str(old_ct)) is None, "the patch needs the exact bytes"
