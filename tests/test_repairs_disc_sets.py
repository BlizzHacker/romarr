"""A multi-disc game through Repairs: found as one case, repaired only with a whole set."""

import os
from pathlib import Path

import pytest

from romarr import retroachievements as ra
from romarr.app import ROMarr
from romarr.libraries import FolderConfig, FolderLibrary, Game
from test_disc_set_repair import disc_chd, owned_set

EUROPE = "Shenmue (Europe) (En,Fr,De,Es)"


def _releases(europe_hashes):
    rows = [{"name": f"{EUROPE} (Disc {n})", "hash": h, "labels": [], "patch_url": "", "english": "explicit"}
            for n, h in enumerate(europe_hashes, 1)]
    rows.append({"name": "Shenmue Passport (Europe)", "hash": "e" * 32, "labels": [], "patch_url": "",
                 "english": "region"})
    return rows


@pytest.fixture
def library(tmp_path, monkeypatch):
    """A folder library holding `Shenmue (USA)/` as one game, its three discs unsupported."""
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    root = tmp_path / "roms"
    folder = root / "psx" / "Shenmue (USA)"
    owned = owned_set(folder, "Shenmue (USA)", 3, extra=["Shenmue (USA).m3u.onion.bak"])
    europe = [disc_chd(tmp_path / f"eu{n}.chd", f"eu{n}") for n in (1, 2, 3)]
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k",
                  "ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key"})
    svc.store.update_settings({"retroachievements_compatibility": True})
    config = {"id": "folder1", "name": "ROMs", "path": str(root)}
    svc.game_libraries = [(config, FolderLibrary(FolderConfig(root=str(root))))]
    svc._library_cache = ([Game(str(folder), folder.name, platform="psx", library_id="folder1", source="ROMs",
                                local_path=str(folder), file_name=folder.name)], 0, "")
    supported = set(europe)
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, d: {
        "status": "available" if d in supported else "no_match"})
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: (
        {"status": "available", "games": [{"game_id": 3398, "title": "Shenmue"}]}
        if name.startswith("Shenmue") else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "title", lambda _s, p, k, gid: "Shenmue")
    monkeypatch.setattr(ra.Catalogue, "has_releases", lambda _s, gid: True)
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, p, k, gid: {
        "status": "available", "game_id": gid, "title": "Shenmue", "releases": _releases(europe)})
    return svc, folder, owned, europe, supported


def test_a_multi_disc_game_is_one_case_offering_only_whole_sets(library):
    svc, folder, owned, europe, _ = library
    out = svc.repair_cases()
    assert out["summary"]["sets"] == 1
    [case] = out["cases"]
    assert (case["current_file"], case["current_name"]) == (str(folder.resolve()), "Shenmue (USA)")
    assert case["current_hash"] == owned[0] and case["key"].startswith(f"psx:{owned[0]}+")
    assert [(d["name"], d["hash"], d["supported"]) for d in case["current_discs"]] == [
        (f"Shenmue (USA) (Disc {n}).chd", h, False) for n, h in enumerate(owned, 1)]
    [pick] = case["candidates"]
    assert pick["name"] == EUROPE and pick["hash"] == europe[0]
    assert [(d["disc"], d["hash"]) for d in pick["discs"]] == list(enumerate(europe, 1))
    assert case["state"] == "open"


def test_a_set_with_one_unsupported_disc_is_a_case_that_says_which(library):
    svc, folder, owned, _, supported = library
    supported.update(owned[:2])
    [case] = svc.repair_cases()["cases"]
    assert [d["supported"] for d in case["current_discs"]] == [True, True, False]


def test_a_supported_set_is_no_case(library):
    svc, _, owned, _, supported = library
    supported.update(owned)
    assert svc.repair_cases()["cases"] == []


def test_a_supported_set_sharing_disc_1_does_not_hide_a_damaged_one(library):
    """Two folders with the same first disc are two sets; each is checked whole."""
    svc, folder, owned, europe, supported = library
    supported.update(owned[:2])
    good = folder.parent / "Shenmue (USA) [good]"
    shutil.copytree(folder, good)
    disc_chd(good / "Shenmue (USA) (Disc 3).chd", "good3")
    supported.add(ra.rom_hash(good / "Shenmue (USA) (Disc 3).chd", "psx", good.parent))
    rows = [Game(str(p), p.name, platform="psx", library_id="folder1", source="ROMs", local_path=str(p),
                 file_name=p.name) for p in (good, folder)]
    svc._library_cache = (rows, 0, "")
    out = svc.repair_cases()
    assert out["summary"]["sets"] == 2
    [case] = out["cases"]
    assert case["current_file"] == str(folder.resolve()) and case["also_at"] == [], case


def test_two_damaged_sets_sharing_disc_1_are_two_cases_each_with_its_own_discs(library):
    svc, folder, owned, europe, supported = library
    other = folder.parent / "Shenmue (USA) [b]"
    other.mkdir()
    shutil.copy(folder / "Shenmue (USA) (Disc 1).chd", other / "Shenmue (USA) (Disc 1).chd")
    disc_chd(other / "Shenmue (USA) (Disc 2).chd", "b2")
    rows = [Game(str(p), p.name, platform="psx", library_id="folder1", source="ROMs", local_path=str(p),
                 file_name=p.name) for p in (folder, other)]
    svc._library_cache = (rows, 0, "")
    cases = svc.repair_cases()["cases"]
    assert sorted(c["current_file"] for c in cases) == sorted(str(f.resolve()) for f in (folder, other))
    assert len({c["key"] for c in cases}) == 2
    assert {c["current_file"]: len(c["current_discs"]) for c in cases} == {
        str(folder.resolve()): 3, str(other.resolve()): 2}, "each folder shows its own discs"


def test_a_handoff_case_naming_a_sets_first_disc_joins_that_set():
    disc = tuple((f"d{n}", h * 32) for n, h in ((1, "1"), (2, "2")))
    pick = (repairs.Candidate(EUROPE, "a" * 32, discs=(("e1", "a" * 32), ("e2", "b" * 32))),)
    found = repairs.Case("psx", 3398, "Shenmue", "1" * 32, "/roms/psx/Shenmue", "Shenmue", pick, ("romarr",), disc)
    handed = repairs.Case("psx", 3398, "Shenmue", "1" * 32, "", "Shenmue (Disc 1).chd",
                          (repairs.Candidate(EUROPE, "a" * 32),), ("handoff",))
    [case] = repairs.merge_cases([found], [handed])
    assert case.sources == ("handoff", "romarr") and case.discs == disc


def test_a_set_sharing_disc_1_with_a_supported_one_is_not_present(library):
    """Supported Copy Present needs every disc of the supported set, not its first."""
    svc, folder, owned, europe, supported = library
    hybrid = folder.parent / "Shenmue (Europe) [mixed]"
    hybrid.mkdir()
    shutil.copy(folder / "Shenmue (USA) (Disc 1).chd", hybrid / "Shenmue (Europe) (Disc 1).chd")
    disc_chd(hybrid / "Shenmue (Europe) (Disc 2).chd", "eu2")
    disc_chd(hybrid / "Shenmue (Europe) (Disc 3).chd", "other3")
    case = repairs.Case("psx", 3398, "Shenmue", owned[0], str(folder), folder.name,
                        (repairs.Candidate(EUROPE, owned[0], discs=tuple((f"d{n}", h) for n, h in
                                                                        enumerate((owned[0], *europe[1:]), 1))),),
                        ("romarr",), tuple((f"c{n}", h) for n, h in enumerate(owned, 1)))
    present = {repairs.identity(case), "+".join((owned[0], europe[1], "f" * 32))}
    assert repairs.case_state(case, library_hashes=present, requested=()) == "open"
    present.add("+".join((owned[0], *europe[1:])))
    assert repairs.case_state(case, library_hashes=present, requested=()) == "both-present"


def test_rows_named_only_by_file_name_resolve_as_files_and_as_folders(library):
    """RomM's rows carry a file name and no local path: a loose disc and a set folder both resolve."""
    svc, folder, *_ = library
    loose = folder.parent / "Loose (USA).chd"
    disc_chd(loose, "loose")
    svc._library_cache = ([Game(name, name, platform="psx", library_id="folder1", source="ROMs",
                                local_path="", file_name=name)
                           for name in (folder.name, loose.name)], 0, "")
    summary = svc.repair_cases()["summary"]
    assert (summary["files"], summary["sets"]) == (1, 1), summary


def test_a_folder_that_is_not_clearly_one_set_is_left_alone(library):
    svc, folder, *_ = library
    (folder / "Shenmue (USA).m3u").write_text("Shenmue (USA) (Disc 1).chd\nShenmue (USA) (Disc 4).chd\n")
    out = svc.repair_cases()
    assert out["summary"]["sets"] == 0 and out["cases"] == []


# ------------------------------------------------------------ the pipeline --

import shutil  # noqa: E402

from romarr import repairs  # noqa: E402
from romarr.app import QueueItem  # noqa: E402
from test_retroachievements import _cue  # noqa: E402


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path, release):
        self._rows = [{"hash": "dl", "name": release, "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


@pytest.fixture
def service(tmp_path):
    lib = tmp_path / "roms"
    old = lib / "psx" / "Shenmue (USA)"
    owned = owned_set(old, "Shenmue (USA)", 3, extra=["Shenmue (USA).m3u.onion.bak"])
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    svc.next_searches = []
    svc._search_next_disc = lambda game, slug: svc.next_searches.append(game)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    europe = []
    for n in (1, 2, 3):
        folder = downloads / f"disc{n}"
        folder.mkdir()
        europe.append(disc_chd(folder / f"{EUROPE} (Disc {n}).chd", f"eu{n}"))
    return svc, lib, old, owned, europe, downloads


def _set(europe):
    return {"name": EUROPE, "discs": [{"disc": n, "name": f"{EUROPE} (Disc {n})", "hash": h}
                                      for n, h in enumerate(europe, 1)]}


def _arrive(svc, downloads, n):
    """Disc `n` finishes downloading, and the import sweep runs."""
    drop = downloads / f"disc{n}" / f"{EUROPE} (Disc {n}).chd"
    item = QueueItem(game="Shenmue", platform="psx", release=drop.stem, indexer="x", seeders=1,
                     state="grabbed", download_id="dl", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop, drop.stem)]
    return item, svc._import_finished()


def _files(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_a_set_is_held_disc_by_disc_and_filed_whole(service):
    svc, lib, old, owned, europe, downloads = service
    code, out = svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    assert code == 200 and out["replaces"] == str(old.resolve()) and out["required_hashes"] == europe, out
    assert svc.store.release_names("Shenmue", "psx") == [f"{EUROPE} (Disc {n})" for n in (1, 2, 3)]
    before = _files(old)
    for n in (2, 1):
        item, results = _arrive(svc, downloads, n)
        assert item.state == "imported", results
        assert _files(old) == before and _files(lib / "psx") == ["Shenmue (USA)"], "the library is untouched"
    assert svc.store.release_names("Shenmue", "psx") == [f"{EUROPE} (Disc 3)"], "the search asks for disc 3"
    assert svc.next_searches == ["Shenmue", "Shenmue"]
    steps = {s["id"]: s for s in repairs.progress(svc.store.history(50), state="requested")["stages"]}
    assert steps["verify"]["summary"] == "2 of 3 discs held", steps["verify"]
    assert steps["replace"]["summary"] == "Waiting for the rest of the set"
    item, results = _arrive(svc, downloads, 3)
    assert item.state == "imported", results
    new = lib / "psx" / EUROPE
    assert _files(lib / "psx") == [EUROPE], "the old folder is gone, OnionOS backup and all"
    assert _files(new) == sorted([f"{EUROPE} (Disc {n}).chd" for n in (1, 2, 3)] + [f"{EUROPE}.m3u"])
    from romarr import disc_set_repair
    assert [ra.rom_hash(p, "psx", new) for p in disc_set_repair.set_discs(new, {".chd"})] == europe
    assert not svc.store.wants("Shenmue", "psx"), "the request is fulfilled"
    assert not svc._disc_hold_folder("Shenmue", "psx").exists(), "nothing is left held"
    events = [(e["kind"], e["detail"]) for e in svc.store.history(50) if e["game"] == "Shenmue"]
    assert any(k == "replaced" and str(old.resolve()) in d and str(new) in d for k, d in events), events
    steps = {s["id"]: s for s in repairs.progress(svc.store.history(50), state="confirmed")["stages"]}
    assert steps["replace"]["status"] == "done" and EUROPE in steps["replace"]["detail"], steps["replace"]


def test_a_disc_of_another_set_is_refused_and_nothing_is_held(service):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set([europe[0], europe[1], "f" * 32]))
    item, results = _arrive(svc, downloads, 3)
    assert (item.state, item.release_fault) == ("import-failed", True), results
    assert "not one this request requires" in results[0]["reason"]
    assert svc.store.disc_set("Shenmue", "psx")["held"] == {}


def test_the_same_disc_twice_is_held_once(service):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    shutil.copy(downloads / "disc1" / f"{EUROPE} (Disc 1).chd", downloads / "disc2" / "again.chd")
    (downloads / "disc2" / f"{EUROPE} (Disc 2).chd").unlink()
    (downloads / "disc2" / "again.chd").rename(downloads / "disc2" / f"{EUROPE} (Disc 2).chd")
    item, results = _arrive(svc, downloads, 2)
    held = svc.store.disc_set("Shenmue", "psx")["held"]
    assert sorted(held) == ["1"] and svc.store.wants("Shenmue", "psx"), (held, results)
    assert _files(lib / "psx") == ["Shenmue (USA)"]


def test_a_set_that_cannot_be_filed_keeps_the_old_folder_and_its_held_discs(service):
    svc, lib, old, owned, europe, downloads = service
    (lib / "psx" / EUROPE).mkdir()  # in the way
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    for n in (1, 2, 3):
        _arrive(svc, downloads, n)
    assert _files(old) and _files(lib / "psx" / EUROPE) == []
    assert sorted(svc.store.disc_set("Shenmue", "psx")["held"]) == ["1", "2", "3"]
    wanted = next(w for w in svc.store.wanted if w.game == "Shenmue")
    assert not wanted.monitored, "nothing is left to search for"
    events = [e["detail"] for e in svc.store.history(50) if e["kind"] == "failed"]
    assert any("the set was not filed" in d and "already exists" in d for d in events), events
    shown = repairs.progress(svc.store.history(50), state="requested")
    steps = {s["id"]: s for s in shown["stages"]}
    assert steps["replace"]["status"] == "failed", steps["replace"]
    hint = shown["outcome"]["hint"]
    assert "discs stay held" in hint and "new file is in the library" not in hint, hint
    # Once the obstacle is gone, the same repair files the held discs without downloading them.
    (lib / "psx" / EUROPE).rmdir()
    code, out = svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    assert code == 200 and out["held"] == [1, 2, 3] and out["filed"]["ok"], out
    assert _files(lib / "psx") == [EUROPE]


def test_a_disc_that_arrives_as_cue_bin_is_not_held(service):
    svc, lib, old, owned, europe, downloads = service
    svc._compressatorium_client = lambda: None
    cue_folder = downloads / "cue"
    cue_folder.mkdir()
    cue, digest = _cue(cue_folder)
    svc.request_disc_set("Shenmue", "psx", str(old), _set([digest, europe[1], europe[2]]))
    item = QueueItem(game="Shenmue", platform="psx", release="Shenmue cue", indexer="x", seeders=1,
                     state="grabbed", download_id="dl", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(cue_folder, "Shenmue cue")]
    results = svc._import_finished()
    # It has its hash: only the CHD could not be made, which is not the release's fault.
    assert (item.state, item.release_fault) == ("import-failed", False), results
    assert "no CHD could be made of it" in item.detail
    assert [r["ok"] for r in results] == [False] and "no CHD could be made" in results[0]["reason"], results
    assert not next(w for w in svc.store.wanted if w.game == "Shenmue").monitored, "the set waits"
    assert not item.imported_paths, "nothing of it is in the library"
    assert svc.store.disc_set("Shenmue", "psx")["held"] == {}
    assert not [p for p in svc._disc_hold_folder("Shenmue", "psx").rglob("*") if p.is_file()]


def test_a_set_request_needs_a_set_folder_and_distinct_discs(service):
    svc, lib, old, owned, europe, downloads = service
    assert svc.request_disc_set("Shenmue", "psx", str(old), _set(europe[:1]))[0] == 400
    assert svc.request_disc_set("Shenmue", "psx", str(old), _set([europe[0]] * 3))[0] == 400
    assert svc.request_disc_set("Shenmue", "psx", str(lib / "psx"), _set(europe))[0] == 400
    assert svc.request_disc_set("Shenmue", "snes", str(old), _set(europe))[0] == 400
    loose = lib / "psx" / "Loose (USA).chd"
    shutil.copy(old / "Shenmue (USA) (Disc 1).chd", loose)
    assert svc.request_disc_set("Shenmue", "psx", str(loose), _set(europe))[0] == 400


def test_the_repairs_button_requests_the_whole_set(library, monkeypatch):
    svc, folder, owned, europe, _ = library
    searched = []
    monkeypatch.setattr(ROMarr, "request", lambda self, game, slug, *a, **k: searched.append(game) or {
        "ok": False, "error": "nothing matched"})
    [case] = svc.repair_cases()["cases"]
    code, out = svc.repair_case(case["key"], europe[0])
    assert code == 200 and out["set"] == EUROPE and searched == ["Shenmue"], out
    assert "3-disc set" in out["message"]
    assert svc.store.disc_set("Shenmue", "psx")["title"] == EUROPE
    [case] = svc.repair_cases()["cases"]
    assert case["state"] == "requested"


def test_a_cue_bin_disc_for_a_chd_set_is_converted_then_held(service):
    from test_disc_conversion import Chdman
    from test_retroachievements_discs import DISC_HASH
    svc, lib, old, owned, europe, downloads = service
    chdman = Chdman()
    svc._compressatorium_client = lambda: chdman
    cue_folder = downloads / "cue"
    cue_folder.mkdir()
    cue, digest = _cue(cue_folder)
    assert digest == DISC_HASH, "the stand-in's CHD is this disc"
    cue.rename(cue_folder / f"{EUROPE} (Disc 1).cue")
    svc.request_disc_set("Shenmue", "psx", str(old), _set([digest, europe[1], europe[2]]))
    item = QueueItem(game="Shenmue", platform="psx", release=f"{EUROPE} (Disc 1)", indexer="x", seeders=1,
                     state="grabbed", download_id="dl", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(cue_folder, item.release)]
    results = svc._import_finished()
    assert item.state == "imported", results
    held = svc.store.disc_set("Shenmue", "psx")["held"]
    assert list(held) == ["1"] and held["1"]["path"].endswith(".chd"), held
    assert [c["mode"] for c in chdman.calls] == ["createcd", "extractcd"]



def test_a_cue_bin_disc_for_a_cue_bin_set_is_converted_then_held_too(service):
    """A set is held as CHDs whatever the old folder holds; without conversion it could never be filed."""
    from test_disc_conversion import Chdman
    svc, lib, old, owned, europe, downloads = service
    cues = lib / "psx" / "Shenmue (USA) [cue]"
    cues.mkdir()
    for n in (1, 2, 3):
        (cues / f"Shenmue (USA) (Disc {n}).cue").write_text(f'FILE "d{n}.bin" BINARY\n  TRACK 01 MODE2/2352\n')
        (cues / f"d{n}.bin").write_bytes(bytes(2352))
    chdman = Chdman()
    svc._compressatorium_client = lambda: chdman
    cue_folder = downloads / "cue"
    cue_folder.mkdir()
    cue, digest = _cue(cue_folder)
    cue.rename(cue_folder / f"{EUROPE} (Disc 1).cue")
    assert svc.request_disc_set("Shenmue", "psx", str(cues), _set([digest, europe[1], europe[2]]))[0] == 200
    item = QueueItem(game="Shenmue", platform="psx", release=f"{EUROPE} (Disc 1)", indexer="x", seeders=1,
                     state="grabbed", download_id="dl", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(cue_folder, item.release)]
    results = svc._import_finished()
    assert item.state == "imported", results
    assert list(svc.store.disc_set("Shenmue", "psx")["held"]) == ["1"]


class _Romm:
    """A RomM backend holding the old folder's entry."""

    def __init__(self):
        self.deleted = []

    def rom_attachments(self, rom_id):
        return {"missing": True, "attached": {}}

    def delete_rom_entry(self, rom_id):
        self.deleted.append(rom_id)
        return True


def test_filing_a_set_removes_the_old_folders_romm_entry(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    romm = _Romm()
    asked = []

    def entries_for(path, *, folder=False):
        asked.append((Path(path), folder))
        return [(({"name": "RomM"}, romm), "77")] if folder else []

    monkeypatch.setattr(svc, "_entries_for", entries_for)
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    for n in (1, 2, 3):
        item, results = _arrive(svc, downloads, n)
        assert item.state == "imported", results
    assert (old.resolve(), True) in asked and romm.deleted == ["77"]
    kinds = [e["kind"] for e in svc.store.history(50) if e["game"] == "Shenmue"]
    assert "cleaned" in kinds and "replaced" in kinds, kinds
    assert not svc.store.wants("Shenmue", "psx") and not svc._disc_hold_folder("Shenmue", "psx").exists()


def test_a_set_request_reads_in_the_pages_words():
    hashes = ", ".join(c * 32 for c in "abc")
    detail = ("replacement for /romm/library/roms/dc/Shenmue (USA) with the 3-disc set "
              f"Shenmue (Europe) (En,Fr,De,Es); required RetroAchievements hashes: {hashes}")
    assert repairs._plain("wanted", detail) == (
        "Requested Shenmue (Europe) (En,Fr,De,Es) to replace Shenmue (USA). Each of its 3 discs "
        "must have its own RetroAchievements hash, and the set is filed only once every disc has arrived.")
    # A folder whose own name reads "with the" is still read to its end.
    odd = detail.replace("Shenmue (USA)", "Down with the Sickness (USA)")
    assert "to replace Down with the Sickness (USA)." in repairs._plain("wanted", odd)
    # Lowering "İ" makes two characters of one; the words around the names must still line up.
    turkish = detail.replace("Shenmue (USA)", "İstanbul").replace("Shenmue (Europe) (En,Fr,De,Es)", "New")
    assert repairs._plain("wanted", turkish).startswith("Requested New to replace İstanbul. Each of its 3 discs")
    single = "replacement for /romm/library/roms/dc/Shenmue (USA).chd; required RetroAchievements hashes: " + "a" * 32
    assert repairs._plain("wanted", single).startswith("Requested a replacement for Shenmue (USA).chd.")


def test_a_held_disc_publishes_no_paths_and_the_filed_set_its_own(service, monkeypatch):
    """Integrations reading a row's paths see the set where it was filed, never the hold."""
    svc, lib, old, owned, europe, downloads = service
    sent = []
    monkeypatch.setattr(svc, "_notify", lambda event: sent.append(event), raising=False)
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    for n in (1, 2):
        item, results = _arrive(svc, downloads, n)
        assert item.state == "imported" and not item.imported_paths, (item.imported_paths, results)
    item, results = _arrive(svc, downloads, 3)
    new = (lib / "psx" / EUROPE).resolve()
    assert item.imported_paths and all(Path(p).resolve().parent == new for p in item.imported_paths)
    assert sorted(Path(p).name for p in item.imported_paths) == _files(new)


def test_discs_held_for_a_folder_that_moved_are_kept(service):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    moved = old.with_name("Shenmue (USA) [moved]")
    old.rename(moved)
    code, out = svc.request_disc_set("Shenmue", "psx", str(moved), _set(europe))
    assert code == 200 and out["held"] == [1], out


def test_a_new_set_clears_the_discs_it_does_not_keep(service):
    """A disc left in the hold would block the same disc downloaded again."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    other = dict(_set(europe), name="Shenmue (Europe) (Rev 1)")
    assert svc.request_disc_set("Shenmue", "psx", str(old), other)[1]["held"] == []
    assert not [p for p in svc._disc_hold_folder("Shenmue", "psx").rglob("*") if p.is_file()]
    item, results = _arrive(svc, downloads, 1)
    assert item.state == "imported", results
    assert sorted(svc.store.disc_set("Shenmue", "psx")["held"]) == ["1"]


def test_a_disc_with_a_copy_elsewhere_in_the_library_is_still_held(service):
    """The library's duplicate check would refuse it, and the set could never be filed."""
    svc, lib, old, owned, europe, downloads = service
    drop = downloads / "disc1" / f"{EUROPE} (Disc 1).chd"
    elsewhere = lib / "psx" / "Spare" / drop.name
    elsewhere.parent.mkdir()
    shutil.copy(drop, elsewhere)
    import hashlib
    sha1 = hashlib.sha1(drop.read_bytes()).hexdigest()
    svc.hashes.add(sha1, "Shenmue", "psx", False, "psx/Spare/" + drop.name, physical_sha1=sha1)
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    item, results = _arrive(svc, downloads, 1)
    assert item.state == "imported", results
    assert sorted(svc.store.disc_set("Shenmue", "psx")["held"]) == ["1"]


def test_a_held_disc_is_not_searched_for_again(service, monkeypatch):
    """With no missing disc found, the search's fallback must not take a held one."""
    from romarr.selection import Release
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)

    def found(*names):
        return [Release(title=f"{name}.chd", size=600_000_000, seeders=5, categories=(1000,), protocol="torrent", indexer="x",
                        download_url=f"magnet:?xt=urn:btih:{n:040x}") for n, name in enumerate(names, 1)]

    grabbed = []
    monkeypatch.setattr(svc, "grab", lambda pick, *a, **k: grabbed.append(pick.title) or {"ok": True})
    monkeypatch.setattr(svc, "_search_releases", lambda *a: found(f"{EUROPE} (Disc 1)"))
    svc.request("Shenmue", "psx")
    assert grabbed == [], "disc 1 is held"
    monkeypatch.setattr(svc, "_search_releases", lambda *a: found(f"{EUROPE} (Disc 1)", f"{EUROPE} (Disc 2)"))
    svc.request("Shenmue", "psx")
    assert grabbed == [f"{EUROPE} (Disc 2).chd"]


def test_a_set_requests_hashes_are_changed_only_with_its_discs(service):
    """Other hashes would pass the import's check and then be refused by the set."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    with pytest.raises(ValueError, match="multi-disc set"):
        svc.store.set_required_hashes("Shenmue", "psx", ["c" * 32])
    assert svc.store.required_hashes("Shenmue", "psx") == europe
    assert svc.store.set_required_hashes("Shenmue", "psx", list(reversed(europe)))
    assert svc.store.set_required_hashes("Shenmue", "psx", []) and not svc.store.disc_set("Shenmue", "psx")


# ------------------------------------------------- filing, interrupted or raced --

import threading  # noqa: E402

from romarr import disc_set_repair  # noqa: E402


class _Stop(BaseException):
    """ROMarr stopping partway: nothing after it runs."""


def test_a_set_named_like_the_old_folder_takes_its_place(service):
    svc, lib, old, owned, europe, downloads = service
    same = dict(_set(europe), name=old.name)
    svc.request_disc_set("Shenmue", "psx", str(old), same)
    for n in (1, 2, 3):
        item, results = _arrive(svc, downloads, n)
    assert item.state == "imported", results
    assert _files(lib / "psx") == [old.name]
    assert [ra.rom_hash(p, "psx", old) for p in disc_set_repair.set_discs(old, {".chd"})] == europe
    assert not svc.store.wants("Shenmue", "psx")


def test_a_set_filed_before_romarr_stopped_is_finished_not_filed_again(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)

    def stop(*a, **k):
        raise _Stop

    monkeypatch.setattr(disc_set_repair, "retire_folder", stop)
    with pytest.raises(_Stop):
        _arrive(svc, downloads, 3)
    assert sorted(_files(lib / "psx")) == sorted([EUROPE, old.name]), "filed, the old folder not yet retired"
    monkeypatch.undo()
    code, out = svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    assert code == 200 and out["filed"]["ok"], out
    assert _files(lib / "psx") == [EUROPE] and not svc.store.wants("Shenmue", "psx")


def test_a_set_whose_old_folder_went_before_romarr_stopped_is_finished(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)

    def stop(*a, **k):
        raise _Stop

    monkeypatch.setattr(svc.store, "finish_disc_set", stop)
    with pytest.raises(_Stop):
        _arrive(svc, downloads, 3)
    monkeypatch.undo()
    assert _files(lib / "psx") == [EUROPE] and svc.store.wants("Shenmue", "psx")
    # The old folder is gone, so the repairs page has no case left; the next search finishes it.
    out = svc.request("Shenmue", "psx")
    assert out["ok"] and out["filed"]["ok"], out
    assert _files(lib / "psx") == [EUROPE] and not svc.store.wants("Shenmue", "psx")


def test_no_new_set_is_chosen_while_one_is_filed(service, monkeypatch):
    """The repairs page and the import sweep share the game's set lock."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    filing, answers = disc_set_repair.file_set, []

    def file_while_asked(*args, **kwargs):
        other = dict(_set(europe), name="Shenmue (Europe) (Rev 1)")
        asker = threading.Thread(target=lambda: answers.append(svc.request_disc_set("Shenmue", "psx", str(old), other)))
        asker.start()
        asker.join()
        return filing(*args, **kwargs)

    monkeypatch.setattr(disc_set_repair, "file_set", file_while_asked)
    item, results = _arrive(svc, downloads, 3)
    assert item.state == "imported", results
    assert answers[0][0] == 409 and "being filed" in answers[0][1]["error"], answers
    assert _files(lib / "psx") == [EUROPE] and not svc.store.wants("Shenmue", "psx")


def test_a_disc_checked_for_a_request_chosen_again_meanwhile_is_not_held(service, monkeypatch):
    """A snapshot taken before the hash never overwrites the newer choice."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    other = dict(_set(europe), name="Shenmue (Europe) (Rev 1)")
    hashing, asked = ra.rom_hash, []

    def hash_while_chosen_again(path, slug, root):
        if not asked and "held-discs" in str(path) and ".romarr-" not in str(path):  # the hold's own check
            asked.append(svc.request_disc_set("Shenmue", "psx", str(old), other))
        return hashing(path, slug, root)

    monkeypatch.setattr(ra, "rom_hash", hash_while_chosen_again)
    item, results = _arrive(svc, downloads, 1)
    assert asked and asked[0][0] == 200, asked
    assert item.state == "import-failed" and not item.release_fault and "changed while it was checked" in item.detail, item.detail
    now = svc.store.disc_set("Shenmue", "psx")
    assert now["title"] == other["name"] and now["held"] == {}, now
    assert not [p for p in svc._disc_hold_folder("Shenmue", "psx").rglob("*") if p.is_file()]


# -- CodeRabbit's third round: filing acts on its own request, and only safely ----

def test_filing_leaves_a_newer_request_as_it_is(service, monkeypatch):
    """A request stored between the last disc's update and filing is not filed or stopped."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    updating, other = svc.store.update_disc_set, dict(_set(europe), name="Shenmue (Europe) (Rev 1)")

    def newer_after_update(*args, **kwargs):
        done = updating(*args, **kwargs)
        if done and len(args[2].get("held") or {}) == 3:
            svc._request_disc_set("Shenmue", "psx", str(old), other)  # in the window before the lock
        return done

    monkeypatch.setattr(svc.store, "update_disc_set", newer_after_update)
    item, results = _arrive(svc, downloads, 3)
    wanted = next(w for w in svc.store.wanted if w.game == "Shenmue")
    assert wanted.monitored, "the newer request keeps searching"
    assert svc.store.disc_set("Shenmue", "psx")["title"] == other["name"]
    assert _files(lib / "psx") == ["Shenmue (USA)"], "nothing filed, the old folder kept"


def test_a_request_cancelled_while_its_set_is_filed_keeps_the_old_folder(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    filing, answers = disc_set_repair.file_set, []

    def cancelled_while_filed(*args, **kwargs):
        asker = threading.Thread(target=lambda: answers.append(svc.request_replacement(
            "Shenmue", "psx", str(old / "Shenmue (USA) (Disc 1).chd"), ["f" * 32])))
        asker.start()
        asker.join()
        svc.store.set_required_hashes("Shenmue", "psx", [])  # a change that bypassed the lock
        return filing(*args, **kwargs)

    monkeypatch.setattr(disc_set_repair, "file_set", cancelled_while_filed)
    before = {p.name: p.read_bytes() for p in old.iterdir()}
    _arrive(svc, downloads, 3)
    assert answers[0][0] == 409 and "being filed" in answers[0][1]["error"], answers
    assert sorted(_files(lib / "psx")) == sorted([EUROPE, old.name]), "the old folder stays"
    assert {p.name: p.read_bytes() for p in old.iterdir()} == before, "with everything in it, unchanged"
    events = [e["detail"] for e in svc.store.history(50) if e["kind"] == "failed"]
    assert any("was kept: the set request changed" in d for d in events), events


def test_a_held_disc_that_changed_is_held_no_longer(service):
    """Its copy fails the hash check where it is filed: it is downloaded again, the others stay."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    held = svc.store.disc_set("Shenmue", "psx")["held"]
    disc_chd(Path(held["2"]["path"]), "changed")
    _arrive(svc, downloads, 3)
    now = svc.store.disc_set("Shenmue", "psx")
    assert sorted(now["held"]) == ["1", "3"], now["held"]
    assert not Path(held["2"]["path"]).exists()
    wanted = next(w for w in svc.store.wanted if w.game == "Shenmue")
    assert wanted.release_names == [f"{EUROPE} (Disc 2)"], wanted.release_names
    assert _files(lib / "psx") == ["Shenmue (USA)"]


def test_a_same_name_set_stopped_before_taking_its_name_is_finished(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    same = dict(_set(europe), name=old.name)
    svc.request_disc_set("Shenmue", "psx", str(old), same)
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    retiring = disc_set_repair.retire_folder

    def retire_then_stop(*args, **kwargs):
        retiring(*args, **kwargs)
        raise _Stop

    monkeypatch.setattr(disc_set_repair, "retire_folder", retire_then_stop)
    with pytest.raises(_Stop):
        _arrive(svc, downloads, 3)
    monkeypatch.undo()
    assert _files(lib / "psx") == [f"{old.name} (replacement)"]
    out = svc.request("Shenmue", "psx")
    assert out["ok"] and out["filed"]["ok"], out
    assert _files(lib / "psx") == [old.name] and not svc.store.wants("Shenmue", "psx")
    assert [ra.rom_hash(p, "psx", old) for p in disc_set_repair.set_discs(old, {".chd"})] == europe


def test_a_same_name_set_stopped_after_taking_its_name_is_not_filed_again(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    same = dict(_set(europe), name=old.name)
    svc.request_disc_set("Shenmue", "psx", str(old), same)
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)

    def stop(*a, **k):
        raise _Stop

    monkeypatch.setattr(svc.store, "finish_disc_set", stop)
    with pytest.raises(_Stop):
        _arrive(svc, downloads, 3)
    monkeypatch.undo()
    assert _files(lib / "psx") == [old.name]

    def never(*a, **k):
        raise AssertionError("filed again")

    monkeypatch.setattr(disc_set_repair, "file_set", never)
    out = svc.request("Shenmue", "psx")
    assert out["ok"] and out["filed"]["ok"], out
    assert _files(lib / "psx") == [old.name] and not svc.store.wants("Shenmue", "psx")


def test_a_waiting_name_differs_from_a_long_titles_own():
    long = "Shenmue " + "x" * 200
    assert disc_set_repair.waiting_name(long) != disc_set_repair.folder_name(long)
    assert len(disc_set_repair.waiting_name(long)) <= 180
    assert disc_set_repair.waiting_name("Shenmue (USA)") == "Shenmue (USA) (replacement)"


def test_a_disc_imported_for_a_request_cancelled_meanwhile_is_not_counted(service, monkeypatch):
    """The hold was chosen, then the request went: the disc is neither held nor in the library."""
    import romarr.app as app_module

    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    confirming, sent = app_module.confirm_in_library, []
    monkeypatch.setattr(svc, "notify", lambda message, **k: sent.append(message.title))

    def cancelled_meanwhile(outcomes, root):
        svc.store.set_required_hashes("Shenmue", "psx", [])
        return confirming(outcomes, root)

    monkeypatch.setattr(app_module, "confirm_in_library", cancelled_meanwhile)
    item, results = _arrive(svc, downloads, 1)
    assert item.state == "import-failed" and not item.release_fault, (item.state, item.detail)
    assert "cancelled or changed while it was imported" in item.detail
    assert not item.imported_paths and not any(t.startswith("Imported") for t in sent), sent
    assert not [p for p in svc._disc_hold_folder("Shenmue", "psx").rglob("*") if p.is_file()]
    assert _files(lib / "psx") == ["Shenmue (USA)"]


def test_a_refused_disc_keeps_its_download(service):
    """Refused after it imported into the hold: the download is not cleaned up as imported."""
    svc, lib, old, owned, europe, downloads = service
    svc._compressatorium_client = lambda: None
    cue_folder = downloads / "cue"
    cue_folder.mkdir()
    cue, digest = _cue(cue_folder)
    svc.request_disc_set("Shenmue", "psx", str(old), _set([digest, europe[1], europe[2]]))
    item = QueueItem(game="Shenmue", platform="psx", release="Shenmue cue", indexer="x", seeders=1,
                     state="grabbed", download_id="dl", download_client="fake-1")
    client = _Client(cue_folder, "Shenmue cue")
    client.remove_completed = True
    removed = []
    svc._remove_imported_job = lambda *job: removed.append(job)
    svc.queue, svc.clients = [item], [client]
    svc._import_finished()
    assert item.state == "import-failed" and removed == [], removed
    assert cue.exists()


def test_a_set_filed_from_held_discs_answers_the_request_that_asked(service, monkeypatch):
    """An integration's request reaching a set whose discs are all held gets the filed paths."""
    svc, lib, old, owned, europe, downloads = service
    (lib / "psx" / EUROPE).mkdir()  # in the way, so the discs stay held
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    for n in (1, 2, 3):
        _arrive(svc, downloads, n)
    (lib / "psx" / EUROPE).rmdir()
    answered, sent = [], []
    monkeypatch.setattr(svc.store, "update_seerr_request",
                        lambda rid, **k: answered.append((rid, k["status"], k["assets"])))
    monkeypatch.setattr(svc, "notify", lambda message, **k: sent.append(message))
    out = svc.request("Shenmue", "psx", external_request_id="ext-1")
    assert out["ok"], out
    [(rid, status, assets)] = answered
    assert (rid, status) == ("ext-1", "available") and assets == out["filed"]["paths"]
    assert [m.external_request_id for m in sent if m.title == "Imported Shenmue"] == ["ext-1"]



# -- CodeRabbit's fourth round ---------------------------------------------------

def test_the_next_disc_is_searched_for_once_the_row_is_imported(service):
    """A grab for the game is skipped while its row is `grabbed`, so the search waits for `imported`."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    seen = []
    svc._search_next_disc = lambda game, slug: seen.append([q.state for q in svc.queue])
    _arrive(svc, downloads, 1)
    assert seen == [["imported"]], seen


def test_a_bulk_drop_skips_a_game_whose_set_is_being_filed(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    filing, dropped = disc_set_repair.file_set, []

    def dropped_while_filed(*args, **kwargs):
        asker = threading.Thread(target=lambda: dropped.append(
            svc.drop_requests([{"game": "Shenmue", "platform": "psx"}])))
        asker.start()
        asker.join()
        return filing(*args, **kwargs)

    monkeypatch.setattr(disc_set_repair, "file_set", dropped_while_filed)
    _arrive(svc, downloads, 3)
    assert dropped == [0], "nothing dropped while the set was filed"
    assert _files(lib / "psx") == [EUROPE] and not svc.store.wants("Shenmue", "psx"), "the set was filed"


@pytest.mark.parametrize("cancel", ["drop", "bulk-drop", "ordinary-replacement", "clear-hashes"])
def test_a_cancelled_set_request_leaves_no_held_discs(service, cancel):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    hold = svc._disc_hold_folder("Shenmue", "psx")
    assert [p for p in hold.rglob("*") if p.is_file()], "disc 1 is held"
    if cancel == "drop":
        assert svc.drop_request("Shenmue", "psx")
    elif cancel == "bulk-drop":
        assert svc.drop_requests([{"game": "Shenmue", "platform": "psx"}]) == 1
    elif cancel == "ordinary-replacement":
        disc = old / "Shenmue (USA) (Disc 1).chd"
        assert svc.request_replacement("Shenmue", "psx", str(disc), ["f" * 32])[0] == 200
    else:
        import requests
        from http.server import ThreadingHTTPServer
        from romarr.app import make_handler
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            out = requests.post(f"http://127.0.0.1:{server.server_port}/api/v1/wanted/required-hashes",
                                json={"game": "Shenmue", "platform": "psx", "hashes": []},
                                headers={"X-Api-Key": "k"}, timeout=5)
            assert out.status_code == 200, out.text
        finally:
            server.shutdown()
            server.server_close()
    assert not [p for p in hold.rglob("*") if p.is_file()], "the abandoned disc is deleted"


def test_a_disc_accepted_while_the_set_is_chosen_again_is_kept_or_refused_never_lost(service, monkeypatch):
    """Acceptance holds the set lock: choosing the set again meanwhile answers 409."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    updating, answers = svc.store.update_disc_set, []

    def chosen_again_meanwhile(*args, **kwargs):
        asker = threading.Thread(target=lambda: answers.append(
            svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))))
        asker.start()
        asker.join()
        return updating(*args, **kwargs)

    monkeypatch.setattr(svc.store, "update_disc_set", chosen_again_meanwhile)
    item, results = _arrive(svc, downloads, 1)
    assert answers and answers[0][0] == 409, answers
    held = svc.store.disc_set("Shenmue", "psx")["held"]
    assert sorted(held) == ["1"] and Path(held["1"]["path"]).is_file(), held


def test_a_request_cancelled_before_its_disc_is_read_refuses_it(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    holding = svc._hold_disc

    def cancelled_first(*args, **kwargs):
        svc.store.set_required_hashes("Shenmue", "psx", [])
        return holding(*args, **kwargs)

    monkeypatch.setattr(svc, "_hold_disc", cancelled_first)
    item, results = _arrive(svc, downloads, 1)
    assert item.state == "import-failed" and not item.release_fault, (item.state, item.detail)


def test_a_retirement_that_stopped_partway_says_so(service, monkeypatch):
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    unlinking, calls = os.unlink, []

    def second_fails(path, *args, **kwargs):
        if "dir_fd" in kwargs or Path(str(path)).parent == old:
            calls.append(path)
            if len(calls) == 2:
                raise PermissionError(13, "Permission denied")
        return unlinking(path, *args, **kwargs)

    monkeypatch.setattr(disc_set_repair.os, "unlink", second_fails)
    _arrive(svc, downloads, 3)
    monkeypatch.undo()
    events = [e["detail"] for e in svc.store.history(50) if e["kind"] == "failed"]
    assert any("may be partly deleted" in d for d in events), events
    assert not any("the old folder was kept" in d for d in events), events


def test_a_disc_that_is_only_held_is_not_announced_on_discord(service):
    svc, lib, old, owned, europe, downloads = service
    published = []
    svc.discord_bot.publish = lambda kind, game, slug: published.append((kind, game))
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    assert published == []
    _arrive(svc, downloads, 3)
    assert [g for _, g in published] == ["Shenmue"], published


def test_a_loose_disc_a_handoff_named_beside_a_set_does_not_make_it_present():
    case = repairs.Case("psx", 3398, "Shenmue", "a" * 32, "/roms/psx/Shenmue", "Shenmue",
                        (repairs.Candidate("Shenmue (Europe)", "c" * 32,
                                           discs=(("e1", "c" * 32), ("e2", "d" * 32))),
                         repairs.Candidate("Shenmue (Disc 1)", "e" * 32)),
                        ("handoff", "romarr"), (("d1", "a" * 32), ("d2", "b" * 32)))
    present = {repairs.identity(case), "e" * 32}
    assert repairs.case_state(case, library_hashes=present, requested=()) == "open"


# -- CodeRabbit's fifth round ------------------------------------------------------

def test_the_chat_tool_cannot_drop_a_request_whose_set_is_being_filed(service, monkeypatch):
    from romarr import chat_agent

    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    filing, answers = disc_set_repair.file_set, []

    def dropped_by_chat(*args, **kwargs):
        asker = threading.Thread(target=lambda: answers.append(
            chat_agent._drop(svc, {"game": "Shenmue", "platform": "psx"}, None)))
        asker.start()
        asker.join()
        return filing(*args, **kwargs)

    monkeypatch.setattr(disc_set_repair, "file_set", dropped_by_chat)
    _arrive(svc, downloads, 3)
    assert answers[0]["ok"] is False and "being filed" in answers[0]["error"], answers
    assert _files(lib / "psx") == [EUROPE], "the set was filed and the old folder retired"


def test_an_import_checked_for_one_request_is_not_dispatched_into_another(service, monkeypatch):
    """The request is checked and acted on under the set lock; a set chosen meanwhile waits."""
    import sys

    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    replaces, answers = svc.store.replaces, []
    other = dict(_set(europe), name="Shenmue (Europe) (Rev 1)")

    def chosen_while_checked(game, slug):
        out = replaces(game, slug)
        if sys._getframe(1).f_code.co_name.startswith("_retire_replaced") and not answers:
            asker = threading.Thread(target=lambda: answers.append(
                svc.request_disc_set("Shenmue", "psx", str(old), other)))
            asker.start()
            asker.join()
        return out

    monkeypatch.setattr(svc.store, "replaces", chosen_while_checked)
    _arrive(svc, downloads, 1)
    assert answers and answers[0][0] == 409, answers
    assert svc.store.disc_set("Shenmue", "psx")["title"] == EUROPE


# -- CodeRabbit's sixth round ------------------------------------------------------

def test_a_disc_whose_staged_copy_was_cleared_meanwhile_is_not_blamed(service, monkeypatch):
    """Choosing again or dropping clears the hold; the disc being staged there is not the release's fault."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    checking = svc._retroachievements_import_check

    def cleared_first(platform, queue_item):
        check = checking(platform, queue_item)

        def run(path):
            shutil.rmtree(svc._disc_hold_folder("Shenmue", "psx"), ignore_errors=True)
            return check(path)
        return run

    monkeypatch.setattr(svc, "_retroachievements_import_check", cleared_first)
    item, results = _arrive(svc, downloads, 1)
    assert item.state == "import-failed" and not item.release_fault, (item.state, item.detail)


def test_a_different_folder_at_the_chosen_path_is_never_retired(service):
    """The request notes the chosen folder's discs; another folder moved to its path is kept."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    old.rename(old.with_name("Shenmue (USA) moved"))
    owned_set(old, "Shenmue (USA)", 2)  # another real folder, now at the chosen path
    (old / "keep.txt").write_text("someone else's\n")
    before = {p.name: p.read_bytes() for p in old.iterdir()}
    _arrive(svc, downloads, 3)
    assert {p.name: p.read_bytes() for p in old.iterdir()} == before, "the folder at the path is untouched"
    assert not (lib / "psx" / EUROPE).exists(), "nothing was filed"
    assert sorted(svc.store.disc_set("Shenmue", "psx")["held"]) == ["1", "2", "3"], "the discs stay held"
    events = [e["detail"] for e in svc.store.history(50) if e["kind"] == "failed"]
    assert any("not the folder that was chosen" in d for d in events), events


def test_a_set_whose_retirement_stopped_partway_is_finished_on_the_next_attempt(service, monkeypatch):
    """The set is filed and an old disc deleted before ROMarr stopped: the retry finishes, keeping the rest."""
    svc, lib, old, owned, europe, downloads = service
    svc.request_disc_set("Shenmue", "psx", str(old), _set(europe))
    _arrive(svc, downloads, 1)
    _arrive(svc, downloads, 2)
    unlinking, calls = os.unlink, []

    def stop_after_one(path, *args, **kwargs):
        out = unlinking(path, *args, **kwargs)
        if Path(str(path)).name.startswith("Shenmue (USA)"):  # one of the old folder's files
            calls.append(path)
            raise _Stop
        return out

    monkeypatch.setattr(disc_set_repair.os, "unlink", stop_after_one)
    with pytest.raises(_Stop):
        _arrive(svc, downloads, 3)
    monkeypatch.undo()
    assert (lib / "psx" / EUROPE).is_dir() and len(_files(old)) == 4, "filed, one old file gone"
    out = svc.request("Shenmue", "psx")
    assert out["ok"] and out["filed"]["ok"], out
    assert not svc.store.wants("Shenmue", "psx") and (lib / "psx" / EUROPE).is_dir()
    events = [e["detail"] for e in svc.store.history(50) if e["kind"] == "failed"]
    assert any("the old folder was kept" in d for d in events), events
