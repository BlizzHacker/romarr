"""After a repair: hash refusals do not block a release for good, and RomM's leftover entries are hidden."""

import pytest

from romarr.app import ROMarr
from romarr.libraries import Game
from romarr.store import Event
from tests.test_repairs_single_action import (_release, history, md5, patching, picker,  # noqa: F401 - fixtures
                                              sweep)
from tests.test_rom_patches import SNES_BASE, SNES_TARGET
from tests.test_repairs_app import library  # noqa: F401 - fixture


# -- blocklist ---------------------------------------------------------------

def _refuse_base(svc, tmp, old):
    """The old flow: a request without bases refuses the clean base, which is blocklisted."""
    svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)])
    item = sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert item.state == "import-failed" and item.refused_hash == md5(SNES_BASE)
    item.release_id = "hub:test|clock tower (japan)|0"
    svc._remove_dead_from_client = lambda row: None
    assert svc._blocklist_row(item, "download import-failed")
    return item


def test_a_hash_refusal_is_blocklisted_with_the_refused_hash(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    _refuse_base(svc, tmp, old)
    [entry] = svc.blocklist.as_items()
    assert entry["refused_hash"] == md5(SNES_BASE), entry
    assert svc.store.list_items("blocklist")[0]["refused_hash"] == md5(SNES_BASE), "the hash is saved"


def test_a_repair_that_wants_the_refused_hash_lifts_the_block(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    _refuse_base(svc, tmp, old)
    code, out = svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)],
                                        names=["Clock Tower (Japan)"], bases=[md5(SNES_BASE)])
    assert code == 200 and out["unblocked"] == ["Clock Tower"], out
    assert len(svc.blocklist) == 0 and svc.store.list_items("blocklist") == []
    wanted = history(svc, "wanted")[0]["detail"]
    assert "lifted the block on Clock Tower" in wanted, wanted


def test_other_blocks_stay(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    svc.block_id("a", title="Other hash", game="Clock Tower", platform="snes", refused_hash="f" * 32)
    svc.block_id("b", title="Other game", game="Alien 3", platform="snes", refused_hash=md5(SNES_BASE))
    svc.block_id("c", title="Bad file", game="Clock Tower", platform="snes")
    code, out = svc.request_replacement("Clock Tower", "snes", str(old), [md5(SNES_TARGET)],
                                        bases=[md5(SNES_BASE)])
    assert code == 200 and out["unblocked"] == []
    assert {e["id"] for e in svc.blocklist.as_items()} == {"a", "b", "c"}


def test_a_failed_search_says_how_many_results_are_blocklisted(picker):
    svc, old, grabbed, monkeypatch = picker
    blocked = _release("Alien 3 (USA).zip")
    svc.blocklist.add(blocked, "download import-failed")
    svc.store.request_replacement("Alien 3", "snes", str(old), [md5(b"usa")])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [blocked])
    out = svc.request("Alien 3", "snes")
    assert not out["ok"] and "1 is on the blocklist" in out["error"], out


# -- RomM's leftover entries -------------------------------------------------

class EndRefresh(Exception):
    pass


class Server:
    BACKGROUND_TIMEOUT = 5
    name = "RomM"

    def __init__(self, rows):
        self.rows = rows

    def fingerprint(self):
        return ("a",)

    def count(self):
        return len(self.rows)

    def games(self, limit=60, offset=0, timeout=None):
        return [] if offset else list(self.rows)


def _shelf(tmp_path, rows, before=lambda svc, root: None, *, configured=None):
    root = tmp_path / "romm" / "roms"
    (root / "snes").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(tmp_path / "local"),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    before(svc, root)
    svc.game_libraries = [({"name": "RomM", "id": "r1", "type": "romm", "path": str(configured or root)},
                           Server(rows))]

    def wait(seconds):
        raise EndRefresh()

    svc._wait = wait
    with pytest.raises(EndRefresh):
        svc._refresh_counts()
    return {g.file_name for g in svc._library_cache[0]}, svc


ROWS = [Game(id="1", name="Alien 3", platform="snes", file_name="Alien 3 (USA) (Rev 1).zip", origin="cloud"),
        Game(id="2", name="Alien 3", platform="snes", file_name="Alien 3 (USA).sfc", origin="local"),
        Game(id="3", name="Catalogued", platform="snes", file_name="Catalogued (USA).zip", origin="cloud")]


def test_the_entry_a_replacement_left_behind_is_hidden(tmp_path):
    def retire(svc, root):
        svc._remember_retired(str(root / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, svc = _shelf(tmp_path, ROWS, retire)
    assert shown == {"Alien 3 (USA).sfc", "Catalogued (USA).zip"}, "other catalogued entries stay"
    assert svc._count_cache[0] == 2, "the count leaves the hidden entry out"


def test_a_library_configured_through_a_symlink_hides_its_retired_entry(tmp_path):
    link = tmp_path / "romm-link"
    link.symlink_to(tmp_path / "romm" / "roms", target_is_directory=True)

    def retire(svc, root):
        svc._remember_retired(str(root.resolve() / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, svc = _shelf(tmp_path, ROWS, retire, configured=link)
    assert "Alien 3 (USA) (Rev 1).zip" not in shown, "the stored path is resolved, the configured root is not"
    assert [row[1] for row in svc._romm_leftovers] == ["1"]


def test_a_library_root_in_a_symlink_loop_does_not_stop_the_refresh(tmp_path, monkeypatch):
    """Python 3.11 and 3.12 raise RuntimeError resolving a symlink loop; later versions do not."""
    import pathlib
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    real = pathlib.Path.resolve

    def resolve(self, strict=False):
        if self == loop:
            raise RuntimeError(f"Symlink loop from {self!r}")
        return real(self, strict=strict)

    monkeypatch.setattr(pathlib.Path, "resolve", resolve)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(tmp_path / "local"),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc._remember_retired(str(tmp_path / "elsewhere" / "Old.sfc"), "snes")
    assert svc._retired_names({"path": str(loop)}) == set()


def test_replacements_recorded_only_in_history_are_hidden_too(tmp_path):
    def replaced(svc, root):
        old, new = root / "snes" / "Alien 3 (USA) (Rev 1).zip", root / "snes" / "Alien 3 (USA).sfc"
        svc.store.record(Event(kind="replaced", game="Alien 3", platform="snes", detail=f"{old} replaced by {new}"))
    shown, _ = _shelf(tmp_path, ROWS, replaced)
    assert "Alien 3 (USA) (Rev 1).zip" not in shown


def test_a_retired_name_back_on_disk_is_shown(tmp_path):
    rows = [Game(id="1", name="Alien 3", platform="snes", file_name="Alien 3 (USA) (Rev 1).zip", origin="local")]

    def retire(svc, root):
        svc._remember_retired(str(root / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, _ = _shelf(tmp_path, rows, retire)
    assert shown == {"Alien 3 (USA) (Rev 1).zip"}


def test_a_file_retired_from_another_library_hides_nothing_here(tmp_path):
    def retire(svc, root):
        svc._remember_retired(str(tmp_path / "local" / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, _ = _shelf(tmp_path, ROWS, retire)
    assert "Alien 3 (USA) (Rev 1).zip" in shown


def test_a_same_named_file_on_another_platform_stays(tmp_path):
    rows = ROWS + [Game(id="4", name="Alien 3", platform="genesis-slash-megadrive",
                        file_name="Alien 3 (USA) (Rev 1).zip", origin="cloud")]

    def retire(svc, root):
        svc._remember_retired(str(root / "snes" / "Alien 3 (USA) (Rev 1).zip"), "snes")
    shown, svc = _shelf(tmp_path, rows, retire)
    assert "Alien 3 (USA) (Rev 1).zip" in shown, "only the SNES entry is the retired file"
    assert svc._count_cache[0] == 3


def test_romm_genesis_and_the_row_spelling_are_one_platform(tmp_path):
    rows = [Game(id="1", name="Sonic", platform="Sega Genesis", platform_slug="genesis-slash-megadrive",
                 file_name="Sonic (USA).zip", origin="cloud"),
            Game(id="2", name="Sonic 2", platform="genesis-slash-megadrive", file_name="Sonic 2 (USA).zip",
                 origin="cloud")]

    def retire(svc, root):
        svc._remember_retired(str(root / "genesis" / "Sonic (USA).zip"), "genesis")
        svc._remember_retired(str(root / "genesis" / "Sonic 2 (USA).zip"), "genesis")
    shown, _ = _shelf(tmp_path, rows, retire)
    assert shown == set(), "RomM's rows name the platform for display; the slug is what matches"


def test_a_romm_row_is_matched_by_its_slug_not_its_display_name(tmp_path):
    rows = [Game(id="1", name="Old", platform="Game Boy Advance", platform_slug="gba",
                 file_name="Old (USA).gba", origin="cloud")]

    def retire(svc, root):
        svc._remember_retired(str(root / "gba" / "Old (USA).gba"), "gba")
    shown, svc = _shelf(tmp_path, rows, retire)
    assert shown == set()
    assert [row[1] for row in svc._romm_leftovers] == ["1"], "and it is queued for cleanup"


def test_a_verified_replacement_remembers_the_file_it_retired(patching):
    svc, lib, old, listed, patches, calls, tmp = patching
    sweep(svc, tmp, "Clock Tower", "Clock Tower (Japan).sfc", SNES_BASE)
    assert not old.exists()
    assert [i["path"] for i in svc.store.list_items("retired_files")] == [str(old)]


# -- a named release under its own title ---------------------------------------

def test_a_replacement_takes_a_named_release_under_its_own_title(picker):
    svc, old, grabbed, monkeypatch = picker
    base = "Dragon Quest VI - Maboroshi no Daichi (Japan)"
    svc.store.request_replacement("Dragon Quest VI", "snes", str(old), [md5(b"en")],
                                  names=[base + ".sfc"], bases=[md5(b"jp")])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [
        _release("Dragon Quest VII Fragments Of The Forgotten Past USA 3DS"), _release(base + ".zip")])
    assert svc.request("Dragon Quest VI", "snes")["ok"], history(svc, "failed")
    assert grabbed == [base + ".zip"], "the named base, not a sequel"


def test_an_ordinary_request_still_wants_the_game_title(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.want("Dragon Quest VI", "snes")
    monkeypatch.setattr(svc, "_search_releases",
                        lambda g, p: [_release("Dragon Quest VI - Maboroshi no Daichi (Japan).zip")])
    assert not svc.request("Dragon Quest VI", "snes")["ok"] and grabbed == []


# -- a fix patch for the file the library holds ---------------------------------

def test_a_release_tagged_with_its_platform_is_still_the_file_being_replaced(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.request_replacement("Alien 3", "snes", str(old), [md5(b"usa")], names=["Alien 3 (USA).sfc"])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [_release("Alien 3 (USA) (Rev 1) (SNES)")])
    out = svc.request("Alien 3", "snes")
    assert not out["ok"] and grabbed == [] and "1 is the file being replaced" in out["error"], out


FIXED = bytes(reversed(range(256))) * 31 + bytes(256)


@pytest.fixture
def fix_patch(library, monkeypatch):
    """Alien 3's only supported release is a fix patch made for the Rev 1 the library holds."""
    from romarr import retroachievements as ra
    from tests.test_repairs_app import REV1, release
    from tests.test_rom_patches import ups
    svc, root, rev1, base, old_ct = library
    url = "https://github.com/RetroAchievements/RAPatches/raw/main/SNES/Fix/273-Fix.zip"
    monkeypatch.setattr(ra.Catalogue, "releases", lambda _s, p, k, gid: {
        "status": "available", "game_id": gid, "title": "Alien 3",
        "releases": [release("Alien 3 (USA) (Rev 1) (Fix) (Someone)", FIXED, patch_url=url)]})
    monkeypatch.setattr(ra.Catalogue, "patch_for", lambda _s, p, k, d: {
        "status": "available", "game_id": 273, "name": "Alien 3 (USA) (Rev 1) (Fix) (Someone).sfc", "url": url})
    patches = [("Fix.ups", ups(REV1, FIXED))]
    monkeypatch.setattr(ra, "fetch_patches", lambda *a: list(patches))
    svc._rescan_library = lambda *a, **k: None
    case = next(c for c in svc.repair_cases()["cases"] if c["game_id"] == 273)
    assert case["candidates"][0]["bases"] == [], "RetroAchievements lists no base"
    return svc, root, rev1, case, patches


def test_a_fix_patch_is_applied_to_the_file_the_library_holds(fix_patch):
    svc, root, rev1, case, patches = fix_patch
    code, out = svc.repair_case(case["key"], md5(FIXED))
    assert code == 200 and out["action"] == "patch-current", out
    built = root / "snes" / "Alien 3 (USA) (Rev 1) (Fix) (Someone).sfc"
    assert built.read_bytes() == FIXED, "filed under the release's name with the exact bytes"
    assert not rev1.exists(), "the old file is retired after the verified import"
    assert list((svc.store.path.parent / "cache" / "repair-staging").iterdir()) == [], "nothing left staged"
    assert any(e["kind"] == "patched" and "Your file Alien 3 (USA) (Rev 1).zip" in e["detail"]
               for e in svc.store.history(50))


def test_a_fix_patch_that_does_not_fit_changes_nothing(fix_patch):
    from tests.test_rom_patches import ups
    svc, root, rev1, case, patches = fix_patch
    patches[:] = [("Fix.ups", ups(b"\x07" * len(FIXED), FIXED))]
    code, out = svc.repair_case(case["key"], md5(FIXED))
    # The UPS patch records the ROM it is made for, and the file is not it:
    # refused before anything is patched or downloaded.
    assert code == 409 and "is made for a ROM with CRC32" in out["error"], out
    assert "Nothing was downloaded" in out["error"]
    assert rev1.exists() and not list((root / "snes").glob("*Fix*"))


# -- the hash cache survives a restart ------------------------------------------

def test_library_hashes_are_not_read_again_after_a_restart(library, monkeypatch):
    from romarr import retroachievements as ra
    from romarr.app import ROMarr
    svc, root, rev1, base, old_ct = library
    first = svc._library_ra_files()
    assert first and (svc.store.path.parent / "cache" / "retroachievements-hashes.json").exists()
    again = ROMarr.__new__(ROMarr)
    again.store, again._library_cache = svc.store, svc._library_cache
    again._ra_catalogue, again.game_libraries = svc._ra_catalogue, svc.game_libraries
    monkeypatch.setattr(ra, "rom_hash", lambda *a: (_ for _ in ()).throw(AssertionError("read again")))
    for name in ("_slug_of", "_is_local", "_owned_media"):
        monkeypatch.setattr(again, name, getattr(svc, name))
    assert [f["hash"] for f in again._library_ra_files()] == [f["hash"] for f in first]


def test_a_changed_file_is_hashed_again(library):
    import os
    svc, root, rev1, base, old_ct = library
    before = {f["path"]: f["hash"] for f in svc._library_ra_files()}
    base.write_bytes(b"\x01" * 4096)
    os.utime(base, ns=(1, 1))
    after = {f["path"]: f["hash"] for f in svc._library_ra_files()}
    assert after[str(base.resolve())] != before[str(base.resolve())]


def test_an_unreadable_hash_cache_is_ignored(library):
    svc, *_ = library
    path = svc.store.path.parent / "cache" / "retroachievements-hashes.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    assert svc._load_ra_hash_cache() == {}
    path.write_text('{"version": 1, "rows": [["/x", 1, 2, "not-a-hash"]]}')
    assert svc._load_ra_hash_cache() == {}


# -- deferred lookups catch up ---------------------------------------------------

def test_deferred_release_lists_are_fetched_on_later_visits(library, monkeypatch, tmp_path):
    import zipfile
    from romarr import retroachievements as ra
    from romarr.libraries import Game as LibraryGame
    from tests.test_repairs_app import release
    svc, root, rev1, base, old_ct = library
    other = root / "snes" / "Batman Returns (USA) (Rev 1).zip"
    with zipfile.ZipFile(other, "w") as bundle:
        bundle.writestr("Batman Returns (USA) (Rev 1).sfc", b"\x09" * 8192)
    rows = list(svc._library_cache[0]) + [LibraryGame(str(other), other.stem, platform="snes", library_id="folder1",
                                                       source="ROMs", local_path=str(other), file_name=other.name)]
    svc._library_cache = (rows, 0, "")
    titles = {273: "Alien 3", 274: "Batman Returns"}
    monkeypatch.setattr(ra.Catalogue, "games_named", lambda _s, p, k, name: next((
        {"status": "available", "games": [{"game_id": gid, "title": t}]}
        for gid, t in titles.items() if name.startswith(t)), {"status": "no_match"}))
    fetched = set()

    def releases(_s, p, k, gid):
        fetched.add(gid)
        return {"status": "available", "game_id": gid, "title": titles[gid],
                "releases": [release(titles[gid] + " (USA)", digest=str(gid) * 8 + "a" * (32 - len(str(gid)) * 8))]}
    monkeypatch.setattr(ra.Catalogue, "releases", releases)
    monkeypatch.setattr(ra.Catalogue, "has_releases", lambda _s, gid: gid in fetched)
    monkeypatch.setattr(svc, "REVISION_RELEASE_LOOKUPS", 1)

    first = svc.repair_cases()
    assert first["summary"]["deferred"] == 1 and len(fetched) == 1
    second = svc.repair_cases()
    assert second["summary"]["deferred"] == 0 and fetched == {273, 274}, "the deferred list follows"
    assert {c["game_id"] for c in second["cases"]} >= {273, 274}


def test_a_backends_platform_name_routes_like_romarrs(tmp_path):
    from romarr.app import ROMarr
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(tmp_path / "lib"),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.game_libraries = [({"id": "folder", "name": "Folder", "is_default": True, "platforms": []}, object()),
                          ({"id": "romm", "name": "RomM", "platforms": ["snes", "genesis-slash-megadrive"]}, object())]
    assert svc.library_for("genesis")[0]["id"] == "romm", "RomM's name for the platform"
    assert svc.library_for("genesis-slash-megadrive")[0]["id"] == "romm"
    assert svc.library_for("nes")[0]["id"] == "folder", "unlisted platforms go to the default"
    svc.game_libraries[1][0]["platforms"] = ["genesis"]
    assert svc.library_for("genesis")[0]["id"] == "romm", "a name listed as given still matches"


def test_a_replacement_searches_for_the_releases_it_names(picker, monkeypatch):
    svc, old, grabbed, monkeypatch = picker
    from romarr.platforms import resolve
    asked = []
    monkeypatch.setattr(svc, "_hub_releases", lambda query, platform=None, **kw: asked.append(query) or [])
    svc.store.request_replacement("X", "snes", str(old), [md5(b"proto")],
                                  names=["Lunar Chase (USA) (Proto 2).gb", "X (Japan).gb"])
    svc._search_releases("X", resolve("snes"))
    assert sorted(asked) == ["Lunar Chase", "X"], "the set's title, and the named release's own"
    svc.store.want("Y", "snes")
    asked.clear()
    svc._search_releases("Y", resolve("snes"))
    assert asked == ["Y"], "an ordinary request searches as before"


def test_a_replacement_takes_the_exact_named_release_even_when_scoring_rejects_it(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.request_replacement("X", "snes", str(old), [md5(b"proto")], names=["Lunar Chase (USA) (Proto 2).gb"])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [
        _release("Lunar Chase (USA) (Proto 1).zip"), _release("Lunar Chase (USA) (Proto 2).zip")])
    assert svc.request("X", "snes")["ok"], history(svc, "failed")
    assert grabbed == ["Lunar Chase (USA) (Proto 2).zip"], "the named prototype, not its sibling"


def test_an_ordinary_request_still_avoids_prototypes(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.want("Lunar Chase", "snes")
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [_release("Lunar Chase (USA) (Proto 2).zip")])
    assert not svc.request("Lunar Chase", "snes")["ok"] and grabbed == []


def test_a_goodtools_count_does_not_hide_the_named_release(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.request_replacement("Final Fantasy VI: Advance", "snes", str(old), [md5(b"eu")],
                                  names=["Final Fantasy VI Advance (Europe) (En,Fr,De,Es,It).gba"])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [
        _release("Final Fantasy VI Advance (E) (M6) [sound_restoration_v2_1_eu_sanza_orchestra]"),
        _release("Final Fantasy VI Advance (E) (M6) [sound_restoration_v2_1_eu_with_orchestra]"),
        _release("Final Fantasy VI Advance (E) (M6)")])
    assert svc.request("Final Fantasy VI: Advance", "snes")["ok"]
    assert grabbed == ["Final Fantasy VI Advance (E) (M6)"]


def test_without_a_named_match_plain_releases_come_before_tagged_ones(picker):
    svc, old, grabbed, monkeypatch = picker
    svc.store.request_replacement("Alien 3", "snes", str(old), [md5(b"eu")], names=["Alien 3 (Japan).sfc"])
    monkeypatch.setattr(svc, "_search_releases", lambda g, p: [
        _release("Alien 3 (Europe) [h1]"), _release("Alien 3 (Europe)")])
    assert svc.request("Alien 3", "snes")["ok"] and grabbed == ["Alien 3 (Europe)"]


# -- the page follows a repair --------------------------------------------------

def test_a_cases_history_matches_a_backends_platform_name():
    from romarr.app import ROMarr
    from romarr import repairs
    case = repairs.Case(platform="genesis", game_id=1, title="Aero the Acro-Bat 2", current_hash="a" * 32,
                        current_file="/r/genesis/Aero the Acro-Bat 2 (USA).zip",
                        current_name="Aero the Acro-Bat 2 (USA).zip", candidates=(), sources=("romarr",))
    events = [{"kind": "grabbed", "at": "2026-12-28T06:00:00+00:00", "game": "Aero the Acro-Bat 2",
               "platform": "genesis-slash-megadrive", "release": "Aero the Acro-Bat 2 (E)", "detail": ""}]
    rows = ROMarr._repair_history(events, case, "Aero the Acro-Bat 2")
    assert rows == [{"kind": "grabbed", "at": "2026-12-28T06:00:00+00:00", "release": "Aero the Acro-Bat 2 (E)",
                     "detail": ""}]


def test_the_page_follows_a_repair_without_a_reload():
    from romarr.ui import JS
    start = JS.index("RENDER.repairs=async()=>{")
    body = JS[start:JS.index("let MISSING_VIEW", start)]
    assert "go('repairs')" not in body.split("$('#page').querySelectorAll('[data-repair-act]')")[1], \
        "a repair no longer reloads the page"
    assert "watch(" in body and "Repaired." in body
    # The steps, drawn again in place, carry the status line.
    assert "function repairSteps(c,pick)" in JS and "repair-status" in JS and "drawRepairSteps" in body


def test_the_page_says_when_the_library_is_still_being_read(library):
    from tests.test_repairs_app import served
    import requests
    svc, *_ = library
    svc._library_scan = {"running": True}
    server, url = served(svc)
    try:
        page = requests.get(url + "/api/v1/repairs", headers={"X-Api-Key": "k"}, timeout=5).json()
        assert page["library_reading"] is True
    finally:
        server.shutdown()
    from romarr.ui import JS
    assert "still reading the library" in JS
