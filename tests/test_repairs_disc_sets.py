"""A multi-disc game through Repairs: found as one case, repaired only with a whole set."""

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
    assert case["current_hash"] == owned[0] and case["key"] == f"psx:{owned[0]}"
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
