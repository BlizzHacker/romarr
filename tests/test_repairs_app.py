"""The repairs page's service: cases, the saved handoff, and replacements from Manual Import and patches."""

import base64
import hashlib
import json
import threading
import zipfile
from pathlib import Path
from http.server import ThreadingHTTPServer

import pytest
import requests

from romarr import retroachievements as ra
from romarr.app import ROMarr, make_handler
from romarr.libraries import FolderConfig, FolderLibrary, Game
from tests.test_rom_patches import SNES_BASE, SNES_TARGET, ups

REV1 = bytes(reversed(range(256))) * 32
USA = bytes(range(128)) * 64


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def release(name, data=None, digest="", patch_url=""):
    return {"name": name, "hash": digest or md5(data), "labels": [], "patch_url": patch_url,
            "english": ra.english(name)}


@pytest.fixture
def library(tmp_path, monkeypatch):
    """A folder library: an unsupported zipped Rev 1, a clean base, and a translation of it."""
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    root = tmp_path / "roms"
    (root / "snes").mkdir(parents=True)
    rev1 = root / "snes" / "Alien 3 (USA) (Rev 1).zip"
    with zipfile.ZipFile(rev1, "w") as bundle:
        bundle.writestr("Alien 3 (USA) (Rev 1).sfc", REV1)
    base = root / "snes" / "Clock Tower (Japan).sfc"
    base.write_bytes(SNES_BASE)
    old_ct = root / "snes" / "Clock Tower (Japan) (Translated).sfc"
    old_ct.write_bytes(b"\x05" * 8192)
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k",
                  "ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key"})
    svc.store.update_settings({"retroachievements_compatibility": True})
    config = {"id": "folder1", "name": "ROMs", "path": str(root)}
    svc.game_libraries = [(config, FolderLibrary(FolderConfig(root=str(root))))]
    rows = [Game(str(p), p.stem, platform="snes", library_id="folder1", source="ROMs",
                 local_path=str(p), file_name=p.name) for p in (rev1, base, old_ct)]
    svc._library_cache = (rows, 0, "")
    supported = {md5(SNES_BASE): 2374}
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, d: (
        {"status": "available", "game_id": supported[d], "achievements": 38} if d in supported
        else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: (
        {"status": "available", "games": [{"game_id": 273, "title": "Alien 3"}]} if name.startswith("Alien 3")
        else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "title", lambda _s, p, k, gid: {2374: "Clock Tower", 273: "Alien 3"}.get(gid, ""))
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, p, k, gid: {
        "status": "available", "game_id": gid, "title": "Alien 3",
        "releases": [release("Alien 3 (Europe)", digest="e" * 32), release("Alien 3 (USA)", USA)]})
    return svc, root, rev1, base, old_ct


def served(svc):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def handoff_for(old_ct):
    return {"schema_version": 1, "items": [{
        "platform": "snes", "game_id": 2374,
        "current_file": {"path": "/rachecker/roms/snes/" + old_ct.name, "archive_member": "", "hash": md5(old_ct.read_bytes())},
        "candidates": [{"name": "Clock Tower (Japan) (En) (v1.01) (Aeon Genesis)", "expected_hash": md5(SNES_TARGET),
                        "english": "explicit", "english_detail": "No-Intro language tags (en)",
                        "patch_url": "https://github.com/RetroAchievements/RAPatches/ct.zip",
                        "patch_base_hash": md5(SNES_BASE)}]}]}


def test_cases_come_from_the_check_and_the_handoff(library):
    svc, root, rev1, base, old_ct = library
    server, url = served(svc)
    headers = {"X-Api-Key": "k"}
    try:
        empty = requests.get(url + "/api/v1/repairs", headers=headers, timeout=5).json()
        assert empty["handoff"] == {"loaded": False}
        assert [c["current_name"] for c in empty["cases"]] == ["Alien 3 (USA) (Rev 1).zip"], "only the zipped Rev 1"
        alien = empty["cases"][0]
        assert alien["state"] == "open" and alien["current_file"] == str(rev1.resolve())
        assert [c["name"] for c in alien["candidates"]][0] == "Alien 3 (USA)", "the owned USA region first"

        assert requests.post(url + "/api/v1/repairs/handoff", json={"schema_version": 2, "items": []},
                             headers=headers, timeout=5).status_code == 400
        too_big = requests.post(url + "/api/v1/repairs/handoff", data=b"{" + b" " * (4 << 20) + b"}",
                                headers={**headers, "Content-Type": "application/json"}, timeout=10)
        assert too_big.status_code == 413
        saved = requests.post(url + "/api/v1/repairs/handoff", json=handoff_for(old_ct), headers=headers, timeout=5)
        assert saved.json() == {"ok": True, "items": 1, "skipped": 0}

        out = requests.get(url + "/api/v1/repairs", headers=headers, timeout=5)
        assert "never-return-this-key" not in out.text
        cases = {c["current_name"]: c for c in out.json()["cases"]}
        ct = cases["Clock Tower (Japan) (Translated).sfc"]
        assert ct["current_file"] == str(old_ct.resolve()), "matched by hash, not RAChecker's path"
        assert ct["title"] == "Clock Tower" and ct["sources"] == ["handoff"] and ct["state"] == "open"
        [english] = ct["candidates"]
        assert english["patch_base"]["id"] == str(base), "the clean base is in the library, ready to patch"
        assert out.json()["handoff"]["loaded"] is True

        assert requests.post(url + "/api/v1/repairs/handoff/clear", json={}, headers=headers, timeout=5).ok
        assert requests.get(url + "/api/v1/repairs", headers=headers, timeout=5).json()["handoff"] == {"loaded": False}
    finally:
        server.shutdown()
        server.server_close()


def test_a_requested_replacement_shows_on_its_case(library):
    svc, root, rev1, base, old_ct = library
    code, _ = svc.request_replacement("Alien 3", "snes", str(rev1), [md5(USA)])
    assert code == 200
    [alien] = svc.repair_cases()["cases"]
    assert alien["state"] == "requested"
    assert any(e["kind"] == "wanted" for e in alien["history"]), "the case log is the game's History"
    steps = {s["id"]: s["status"] for s in alien["progress"]["stages"]}
    assert steps["request"] == "done" and steps["find"] == "active", "the steps come from the same History"
    assert alien["platform_label"] == "Super Nintendo"
    assert alien["cover"] == "", "no cover is known for a fixture file, and the page never waits on one"


def test_a_case_shows_the_cover_its_file_has_in_the_library(library):
    svc, root, rev1, base, old_ct = library
    svc.folder_cover_url = lambda game: "/api/v1/library/cover?key=k&v=1"
    [alien] = svc.repair_cases()["cases"]
    assert alien["cover"] == "/api/v1/library/cover?key=k&v=1"
    assert alien["progress"]["current"] == "" and alien["state"] == "open"



def test_without_a_key_only_the_handoff_gives_cases(library):
    svc, root, rev1, base, old_ct = library
    svc._ra_key = ""
    assert svc.repair_cases()["cases"] == [] and svc.repair_cases()["retroachievements"] == "disabled"
    assert svc.save_repairs_handoff(handoff_for(old_ct))[0] == 200
    assert [c["current_name"] for c in svc.repair_cases()["cases"]] == ["Clock Tower (Japan) (Translated).sfc"]


def test_manual_import_replaces_the_old_file_only_after_the_hash_check(library, tmp_path):
    svc, root, rev1, base, old_ct = library
    staged = tmp_path / "staged"
    staged.mkdir()
    good = staged / "Alien 3 (USA).sfc"
    good.write_bytes(USA)
    refused = svc.adopt(str(good), "snes", replaces=str(rev1))
    assert not refused.get("ok") and "expected RetroAchievements hash" in refused["reason"] and rev1.exists()
    outside = svc.adopt(str(good), "snes", expected_retroachievements_hash=md5(USA), replaces=str(good))
    assert not outside.get("ok") and "cannot be replaced" in outside["reason"]
    wrong = svc.adopt(str(good), "snes", expected_retroachievements_hash=md5(REV1), replaces=str(rev1))
    assert not wrong.get("ok") and rev1.exists(), "a wrong file leaves the old one"
    done = svc.adopt(str(good), "snes", expected_retroachievements_hash=md5(USA), replaces=str(rev1))
    assert done.get("ok") and done["replaced"]["ok"] is True, done
    assert not rev1.exists() and (root / "snes" / "Alien 3 (USA).sfc").read_bytes() == USA
    assert svc.store.history(5, "replaced")


def test_a_fetched_or_uploaded_patch_can_replace_the_old_file(library):
    svc, root, rev1, base, old_ct = library
    body = {"id": str(base), "library_id": "folder1", "filename": "English.ups",
            "data": base64.b64encode(ups(SNES_BASE, SNES_TARGET)).decode()}
    from romarr import rom_patches as rp
    with pytest.raises(rp.PatchError, match="expected RetroAchievements hash"):
        svc.patch_game({**body, "replaces": str(old_ct)})
    with pytest.raises(rp.PatchError, match="cannot be replaced"):
        svc.patch_game({**body, "expected_retroachievements_hash": md5(SNES_TARGET), "replaces": "relative.sfc"})
    with pytest.raises(rp.PatchError):
        svc.patch_game({**body, "expected_retroachievements_hash": "0" * 32, "replaces": str(old_ct)})
    assert old_ct.exists(), "a patch that misses the hash replaces nothing"
    result = svc.patch_game({**body, "expected_retroachievements_hash": md5(SNES_TARGET), "replaces": str(old_ct)})
    assert result["replaced"]["ok"] is True and not old_ct.exists()
    assert base.read_bytes() == SNES_BASE, "the clean base stays"
    assert base.with_name("Clock Tower (Japan) [English].sfc").read_bytes() == SNES_TARGET


def test_a_handoff_case_repaired_with_a_release_it_does_not_list_is_confirmed(library):
    """The handoff names one release; the library now holds another the game supports."""
    svc, root, rev1, base, old_ct = library
    item = handoff_for(old_ct)
    item["items"][0]["candidates"] = [{"name": "Clock Tower (Japan) (Rev 9)", "expected_hash": "c" * 32,
                                       "english": "unknown", "english_detail": ""}]
    other = json.loads(json.dumps(item["items"][0]))
    other.update(game_id=9999, current_file={**other["current_file"], "hash": "d" * 32})
    item["items"].append(other)
    assert svc.save_repairs_handoff(item)[0] == 200
    old_ct.unlink()
    svc._library_cache = ([g for g in svc._library_cache[0] if g.file_name != old_ct.name], 0, "")
    cases = {c["game_id"]: c for c in svc.repair_cases()["cases"]}
    assert cases[2374]["state"] == "confirmed", "the clean base in the library is a supported release of the game"
    assert cases[9999]["state"] == "missing", "a supported file of another game confirms nothing"


def test_another_release_confirms_nothing_while_the_old_file_may_be_there_unread(library, monkeypatch):
    """A partial library read, or an old file ROMarr could not hash, is not a repaired case."""
    svc, root, rev1, base, old_ct = library
    item = handoff_for(old_ct)
    item["items"][0]["candidates"] = [{"name": "Clock Tower (Japan) (Rev 9)", "expected_hash": "c" * 32,
                                       "english": "unknown", "english_detail": ""}]
    assert svc.save_repairs_handoff(item)[0] == 200
    real = ra.rom_hash
    monkeypatch.setattr(ra, "rom_hash", lambda path, *a, **k: None if Path(path).name == old_ct.name
                        else real(path, *a, **k))
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "missing", "the old file is in the library, only unread"
    monkeypatch.setattr(ra, "rom_hash", real)
    old_ct.unlink()
    svc._library_cache = ([g for g in svc._library_cache[0] if g.file_name != old_ct.name], 0, "")
    svc._library_partial = True
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "missing", "the library is still being read"
    svc._library_partial = False
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "confirmed"


def test_a_confirmed_case_keeps_its_log(library):
    svc, root, rev1, base, old_ct = library
    assert svc.save_repairs_handoff(handoff_for(old_ct))[0] == 200
    body = {"id": str(base), "library_id": "folder1", "filename": "English.ups",
            "data": base64.b64encode(ups(SNES_BASE, SNES_TARGET)).decode(),
            "expected_retroachievements_hash": md5(SNES_TARGET), "replaces": str(old_ct)}
    svc.patch_game(body)
    svc._library_cache = (svc._library_cache[0] + [Game(
        str(base.with_name("Clock Tower (Japan) [English].sfc")), "Clock Tower (Japan) [English]", platform="snes",
        library_id="folder1", source="ROMs", local_path=str(base.with_name("Clock Tower (Japan) [English].sfc")),
        file_name="Clock Tower (Japan) [English].sfc")], 0, "")
    ct = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374)
    assert ct["state"] == "confirmed" and ct["current_file"] == ""
    assert [e["kind"] for e in ct["history"]][:1] == ["replaced"], "History recorded under the base's name still shows"
    assert [s["status"] for s in ct["progress"]["stages"]] == ["done", "skipped", "skipped", "done", "done"]
    # The old file is gone, so the supported copy's cover stands in.
    svc.folder_cover_url = lambda game: "/cover/" + game.file_name if "[English]" in game.file_name else ""
    ct = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374)
    assert ct["cover"] == "/cover/Clock Tower (Japan) [English].sfc"


def test_the_page_offers_actions_whenever_the_old_file_is_present():
    from romarr import ui
    start = ui.JS.index("RENDER.repairs=")
    page = ui.JS[start:ui.JS.index("let MISSING_VIEW=", start)]
    live = page[page.index("const live="):page.index(";", page.index("const live="))]
    assert all(f"'{state}'" in live for state in ("open", "requested", "both-present")), live
    assert "'confirmed'" not in live and "'missing'" not in live, "no old file, nothing to replace"
    for endpoint in ("/api/v1/repairs/repair", "/api/v1/manualimport"):
        assert endpoint in page, endpoint
    assert page.count("data-repair-act=") == 2, "one repair action, plus the staged file"
    assert "key:c.key,hash:pick.hash" in page and page.count("replaces:c.current_file") == 1


@pytest.mark.parametrize("order", ["sandbox first", "target first"])
def test_a_file_in_two_libraries_is_repaired_where_its_platform_imports_go(tmp_path, monkeypatch, order):
    monkeypatch.setattr(ROMarr, "_refresh_counts", lambda self: None)
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"), "ROMARR_API_KEY": "k",
                  "ROMARR_RETROACHIEVEMENTS_API_KEY": "never-return-this-key"})
    libraries, rows = [], []
    for name, platforms, default in (("Sandbox", [], True), ("RomM copy", ["snes"], False)):
        root = tmp_path / name / "snes"
        root.mkdir(parents=True)
        rev1 = root / "Alien 3 (USA) (Rev 1).zip"
        with zipfile.ZipFile(rev1, "w") as bundle:
            bundle.writestr("Alien 3 (USA) (Rev 1).sfc", REV1)
        cfg = {"id": name.lower().replace(" ", "-"), "name": name, "type": "folder", "path": str(root.parent),
               "platforms": platforms, "is_default": default, "enable": True}
        libraries.append((cfg, FolderLibrary(FolderConfig(root=str(root.parent)))))
        rows.append(Game(str(rev1), rev1.stem, platform="snes", library_id=cfg["id"], source=name,
                         local_path=str(rev1), file_name=rev1.name))
    if order == "target first":
        libraries.reverse()
        rows.reverse()
    svc.game_libraries = libraries
    svc._library_cache = (rows, 0, "")
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, d: (
        {"status": "available", "game_id": 273, "achievements": 30} if d == md5(USA) else {"status": "no_match"}))
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: {
        "status": "available", "games": [{"game_id": 273, "title": "Alien 3"}]})
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, p, k, gid: {
        "status": "available", "game_id": gid, "title": "Alien 3", "releases": [release("Alien 3 (USA)", USA)]})
    monkeypatch.setattr(ra.Catalogue, "title", lambda _s, p, k, gid: {273: "Alien 3"}.get(gid, ""))
    target = tmp_path / "RomM copy" / "snes" / "Alien 3 (USA) (Rev 1).zip"
    sandbox = tmp_path / "Sandbox" / "snes" / "Alien 3 (USA) (Rev 1).zip"
    [case] = svc.repair_cases()["cases"]
    assert case["current_file"] == str(target.resolve()), "the copy where SNES imports go"
    assert case["also_at"] == [str(sandbox.resolve())]
    staged = tmp_path / "Alien 3 (USA).sfc"
    staged.write_bytes(USA)
    done = svc.adopt(str(staged), "snes", expected_retroachievements_hash=md5(USA), replaces=case["current_file"])
    assert done.get("ok") and done["replaced"]["ok"], done
    assert not target.exists() and sandbox.exists(), "only the target copy is retired"
    imported = tmp_path / "RomM copy" / "snes" / "Alien 3 (USA).sfc"
    cfg = next(c for c, _ in svc.game_libraries if c["id"] == "romm-copy")
    svc._library_cache = ([r for r in rows if r.library_id != "romm-copy"] + [Game(
        str(imported), imported.stem, platform="snes", library_id=cfg["id"], source=cfg["name"],
        local_path=str(imported), file_name=imported.name)], 0, "")
    assert svc.repair_cases()["cases"] == [], "the sandbox copy never becomes a case once the target copy is fixed"
    assert svc.save_repairs_handoff({"schema_version": 1, "items": [{
        "platform": "snes", "game_id": 273,
        "current_file": {"path": "/rachecker/Alien 3 (USA) (Rev 1).zip", "archive_member": "", "hash": md5(REV1)},
        "candidates": [{"name": "Alien 3 (USA)", "expected_hash": md5(USA), "english": "inferred",
                        "english_detail": "inferred from the release region"}]}]})[0] == 200
    [after] = svc.repair_cases()["cases"]
    assert after["current_file"] == "", "the sandbox copy never stands in for the retired target copy"
    assert after["state"] == "confirmed", "judged in the target library: old file gone, supported copy in"
    assert after["also_at"] == [str(sandbox.resolve())]


def test_a_title_lookup_that_cannot_answer_counts_as_skipped(library, monkeypatch):
    """A file whose set cannot be looked up yet is not missing from a complete answer."""
    svc, *_ = library
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: (
        {"status": "busy"} if name.startswith("Alien 3") else {"status": "no_match"}))
    out = svc.repair_cases()
    assert out["cases"] == [] and out["summary"]["skipped"] == 1, out["summary"]
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: {"status": "no_match"})
    assert svc.repair_cases()["summary"]["skipped"] == 0, "no set by that title is an answer, not a skip"


# -- a supported copy already beside the case's file ------------------------------

@pytest.fixture
def both_present(library, monkeypatch):
    """Alien 3's unsupported Rev 1 zip, with the supported USA release beside it."""
    svc, root, rev1, base, old_ct = library
    usa = root / "snes" / "Alien 3 (USA).sfc"
    usa.write_bytes(USA)
    rows, *rest = svc._library_cache
    svc._library_cache = (rows + [Game(str(usa), "Alien 3", platform="snes", library_id="folder1",
                                       source="ROMs", local_path=str(usa), file_name=usa.name)], *rest)
    supported = {md5(SNES_BASE): 2374, md5(USA): 273}
    monkeypatch.setattr(ra.Catalogue, "check", lambda _s, p, k, d: (
        {"status": "available", "game_id": supported[d], "achievements": 30} if d in supported
        else {"status": "no_match"}))
    case = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 273)
    assert case["state"] == "both-present"
    return svc, root, rev1, usa, case


def test_the_unsupported_copy_beside_a_supported_one_can_be_removed(both_present):
    svc, root, rev1, usa, case = both_present
    svc.store.want("Alien 3", "snes")
    code, out = svc.remove_unsupported_copy(case["key"])
    assert code == 200 and out["ok"], out
    assert not rev1.exists() and usa.read_bytes() == USA, "only the unsupported file goes"
    assert "Alien 3 (USA).sfc" in out["message"]
    assert any(e["kind"] == "replaced" and rev1.name in e["detail"] for e in svc.store.history(20))


def test_a_case_without_a_supported_copy_beside_it_keeps_its_file(library):
    svc, root, rev1, base, old_ct = library
    case = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 273)
    assert case["state"] == "open"
    code, out = svc.remove_unsupported_copy(case["key"])
    assert code == 409 and rev1.exists(), out


def test_a_supported_copy_in_another_library_does_not_count(both_present, tmp_path):
    svc, root, rev1, usa, case = both_present
    elsewhere = tmp_path / "other" / "snes"
    elsewhere.mkdir(parents=True)
    usa.rename(elsewhere / usa.name)
    svc.game_libraries = svc.game_libraries + [({"id": "other", "name": "Other", "path": str(tmp_path / "other")},
                                                 svc.game_libraries[0][1])]
    rows, *rest = svc._library_cache
    svc._library_cache = ([r for r in rows if r.local_path != str(usa)]
                          + [Game(str(elsewhere / usa.name), "Alien 3", platform="snes", library_id="other",
                                  source="Other", local_path=str(elsewhere / usa.name), file_name=usa.name)],
                          *rest)
    case = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 273)
    code, out = svc.remove_unsupported_copy(case["key"])
    assert code == 409 and rev1.exists(), out


def test_remove_copy_needs_the_switch_over_http(both_present):
    svc, root, rev1, usa, case = both_present
    server, url = served(svc)
    try:
        svc.store.update_settings({"retroachievements_compatibility": False})
        off = requests.post(url + "/api/v1/repairs/remove-copy", json={"key": case["key"]},
                            headers={"X-Api-Key": "k"}, timeout=10)
        assert off.status_code == 409 and rev1.exists()
        svc.store.update_settings({"retroachievements_compatibility": True})
        on = requests.post(url + "/api/v1/repairs/remove-copy", json={"key": case["key"]},
                           headers={"X-Api-Key": "k"}, timeout=10)
        assert on.status_code == 200 and not rev1.exists(), on.text
    finally:
        server.shutdown()


def test_the_copy_to_keep_may_be_one_the_criteria_hide(both_present, monkeypatch):
    svc, root, rev1, usa, case = both_present
    monkeypatch.setattr(ROMarr, "_repair_candidates", lambda self, case: ([], len(case.candidates)))
    case = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 273)
    assert case["candidates"] == [] and case["state"] == "both-present"
    code, out = svc.remove_unsupported_copy(case["key"])
    assert code == 200 and not rev1.exists() and usa.exists(), out


def test_one_action_at_a_time_on_a_case(both_present):
    svc, root, rev1, usa, case = both_present
    with svc._case_action(case["key"]) as free:
        assert free
        code, out = svc.remove_unsupported_copy(case["key"])
        assert code == 409 and "already running" in out["error"] and rev1.exists()
        code, out = svc.repair_case(case["key"], md5(USA))
        assert code == 409 and "already running" in out["error"]
    code, out = svc.remove_unsupported_copy(case["key"])
    assert code == 200 and not rev1.exists(), "free again afterwards"



def test_a_malformed_key_is_refused_before_any_action_is_claimed(library):
    svc, *_ = library
    for key in (["snes:x"], {"a": 1}, 7):
        assert svc.repair_case(key, "0" * 32)[0] == 400
        assert svc.remove_unsupported_copy(key)[0] == 400


def test_the_steps_read_the_whole_attempt_not_only_the_log(library):
    svc, root, rev1, base, old_ct = library
    from romarr.store import Event
    code, _ = svc.request_replacement("Alien 3", "snes", str(rev1), [md5(USA)])
    assert code == 200
    for _ in range(25):
        svc.store.record(Event(kind="failed", game="Alien 3", platform="snes",
                               detail="no usable release among 0 result(s)"))
    [alien] = svc.repair_cases()["cases"]
    assert len(alien["history"]) == 5, "the log stays short"
    assert alien["progress"]["stages"][0]["summary"] == "On Wanted", "the request is still found"


def _only_listing_the_game_elsewhere(svc, old_ct):
    item = handoff_for(old_ct)
    item["items"][0]["candidates"] = [{"name": "Clock Tower (Japan) (Rev 9)", "expected_hash": "c" * 32,
                                       "english": "unknown", "english_detail": ""}]
    assert svc.save_repairs_handoff(item)[0] == 200


def test_the_library_list_and_its_partial_flag_are_read_together(library, monkeypatch):
    """A complete list published while a partial one is hashed does not make that one count as whole."""
    svc, root, rev1, base, old_ct = library
    _only_listing_the_game_elsewhere(svc, old_ct)
    full = svc._library_cache
    svc._library_cache = ([g for g in full[0] if g.file_name != old_ct.name], 0, "")
    svc._library_partial = True
    reading = svc._library_ra_files

    def published_meanwhile(*args, **kwargs):
        out = reading(*args, **kwargs)
        svc._library_cache, svc._library_partial = full, False
        return out

    monkeypatch.setattr(svc, "_library_ra_files", published_meanwhile)
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "missing", "judged by the partial list it read"


def test_an_unread_file_of_the_same_name_in_another_library_confirms_nothing_away(library, monkeypatch, tmp_path):
    svc, root, rev1, base, old_ct = library
    _only_listing_the_game_elsewhere(svc, old_ct)
    old_ct.unlink()
    other = tmp_path / "other"
    (other / "snes").mkdir(parents=True)
    (other / "snes" / old_ct.name).write_bytes(b"")
    rows = [g for g in svc._library_cache[0] if g.file_name != old_ct.name]
    rows.append(Game(str(other / "snes" / old_ct.name), old_ct.stem, platform="snes", library_id="folder2",
                     source="Other", local_path=str(other / "snes" / old_ct.name), file_name=old_ct.name))
    svc.game_libraries = svc.game_libraries + [({"id": "folder2", "name": "Other", "path": str(other)},
                                                FolderLibrary(FolderConfig(root=str(other))))]
    svc._library_cache = (rows, 0, "")
    assert svc.library_for("snes")[0]["id"] == "folder1"
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "confirmed", "judged in the library the platform imports into"


def test_an_old_file_that_cannot_be_read_is_not_taken_for_gone(library, monkeypatch):
    """A file ROMarr cannot reach (a folder it may not read) may still be there; a deleted one is gone."""
    svc, root, rev1, base, old_ct = library
    _only_listing_the_game_elsewhere(svc, old_ct)
    owned = svc._owned_media
    monkeypatch.setattr(svc, "_owned_media", lambda row, slug: "unreadable" if row.file_name == old_ct.name
                        else owned(row, slug))
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "missing", "it is still there, only unreadable"
    old_ct.unlink()
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "confirmed", "a row left for a deleted file does not hold the case open"


def test_a_row_named_only_by_its_file_is_not_taken_for_gone_either(library, monkeypatch):
    """A server's row carries a file name, found under the library's path; it is checked there."""
    from dataclasses import replace as changed

    svc, root, rev1, base, old_ct = library
    _only_listing_the_game_elsewhere(svc, old_ct)
    rows = [changed(g, local_path="") if g.file_name == old_ct.name else g for g in svc._library_cache[0]]
    svc._library_cache = (rows, 0, "")
    owned = svc._owned_media
    monkeypatch.setattr(svc, "_owned_media", lambda row, slug: "unreadable" if row.file_name == old_ct.name
                        else owned(row, slug))
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "missing", "it is still there under the library's path"
    old_ct.unlink()
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "confirmed"


def test_an_unreadable_file_under_another_name_holds_the_case_open(library, monkeypatch):
    """A handoff's file name need not be the library's; a file that could not be read may be the old one."""
    svc, root, rev1, base, old_ct = library
    _only_listing_the_game_elsewhere(svc, old_ct)
    renamed = old_ct.with_name("Clock Tower (renamed).sfc")
    old_ct.rename(renamed)
    rows = [g for g in svc._library_cache[0] if g.file_name != old_ct.name]
    rows.append(Game(str(renamed), renamed.stem, platform="snes", library_id="folder1", source="ROMs",
                     local_path=str(renamed), file_name=renamed.name))
    svc._library_cache = (rows, 0, "")
    owned = svc._owned_media
    monkeypatch.setattr(svc, "_owned_media", lambda row, slug: "unreadable" if row.file_name == renamed.name
                        else owned(row, slug))
    [ct] = [c for c in svc.repair_cases()["cases"] if c["game_id"] == 2374]
    assert ct["state"] == "missing", "the unreadable file may be the old one"
