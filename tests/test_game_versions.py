"""A game that matches several library entries opens, compares and recommends.

The rows below are the five SNES "Super Mario World" entries on the live
server that used to end at "This game matches more than one library
entry": the same ZIP seen by two libraries, a verified (U) [!] dump, a save
file RomM catalogued as a game, and a hack RomM matched to the original.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from romarr.app import ROMarr, make_handler
from romarr.clients import Romm, RommConfig
from romarr.game_versions import compare, describe, inner_extension
from romarr.libraries import Game


def smw_rows():
    snes = dict(platform="Super Nintendo Entertainment System", platform_slug="snes")
    return [
        Game(id="/mnt/usb3/roms/snes/Super Mario World.zip", name="Super Mario World",
             platform="snes", source="Folder", extension=".zip",
             file_name="Super Mario World.zip"),
        Game(id="61588", name="Super Mario World", source="RomM", extension=".zip",
             file_name="Super Demo World - The Legend Continues.zip", **snes),
        Game(id="61627", name="Super Mario World", source="RomM", extension=".smc.zip",
             file_name="Super Mario World (U) [!].smc.zip", regions=("USA",), **snes),
        Game(id="61628", name="Super Mario World", source="RomM", extension=".srm.zip",
             file_name="Super Mario World (U) [!].srm.zip", regions=("USA",), **snes),
        Game(id="61637", name="Super Mario World", source="RomM", extension=".zip",
             file_name="Super Mario World.zip", **snes),
        # Another platform's game of the same name never joins the comparison.
        Game(id="70936", name="Super Mario World", platform="Wii U", platform_slug="wiiu",
             source="RomM", file_name="Super Mario World [Game] [0005000010108e00].7z"),
    ]


@pytest.fixture
def server(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "ROMARR_API_KEY": "k"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    service._library_cache = (smw_rows(), 0.0, "")
    yield f"http://127.0.0.1:{httpd.server_address[1]}", service
    httpd.shutdown()
    httpd.server_close()


def call(base, path, body=None):
    req = urllib.request.Request(base + path, method="POST" if body is not None else "GET")
    req.add_header("X-Api-Key", "k")
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


TITLE_URL = "/api/v1/game/detail?platform=snes&title=Super%20Mario%20World&source="


def test_super_mario_world_opens_instead_of_stopping(server):
    base, _ = server
    code, out = call(base, TITLE_URL)
    assert code == 200 and "error" not in out
    assert out["title"] == "Super Mario World" and out["in_library"] is True
    assert out["ambiguous"] is True
    assert out["rom_id"] == "61627" and out["source"] == "RomM"
    assert len(out["versions"]) == 5
    assert "filename has a good dump tag" in out["recommended_reason"]
    assert "USA" in out["recommended_reason"]


def test_every_version_says_what_it_is(server):
    base, _ = server
    _, out = call(base, TITLE_URL)
    by_id = {v["id"]: v for v in out["versions"]}
    assert by_id["61627"]["recommended"] and by_id["61627"]["current"]
    assert by_id["61627"]["verified"] and by_id["61627"]["regions"] == ["USA"]
    assert any("Save file (.srm)" in w for w in by_id["61628"]["warnings"])
    assert any("different game" in w for w in by_id["61588"]["warnings"])
    folder = by_id["/mnt/usb3/roms/snes/Super Mario World.zip"]
    romm_copy = by_id["61637"]
    assert {folder["duplicate_of"], romm_copy["duplicate_of"]} == {"", "Folder"}
    assert [(v["source"], v["id"]) for v in out["versions"]] == [
        ("RomM", "61627"),                                   # verified (U) [!]
        ("Folder", "/mnt/usb3/roms/snes/Super Mario World.zip"),
        ("RomM", "61637"),                                   # same file, second library
        ("RomM", "61588"),                                   # hack matched to SMW
        ("RomM", "61628"),                                   # save file
    ]


def test_a_specific_version_link_still_opens_that_version(server):
    base, _ = server
    code, out = call(base, "/api/v1/game/detail?platform=snes&id=61637&source=RomM")
    assert code == 200 and out["rom_id"] == "61637" and out["ambiguous"] is False
    assert len(out["versions"]) == 5
    assert [v["id"] for v in out["versions"] if v["current"]] == ["61637"]


def test_a_chosen_default_version_opens_first_and_can_be_cleared(server):
    base, svc = server
    code, _ = call(base, "/api/v1/game/meta", {
        "platform": "snes", "game": "Super Mario World",
        "preferred_version": {"source": "Folder", "id": "/mnt/usb3/roms/snes/Super Mario World.zip"}})
    assert code == 200
    _, out = call(base, TITLE_URL)
    assert out["source"] == "Folder"
    assert [v["preferred"] for v in out["versions"]].count(True) == 1
    call(base, "/api/v1/game/meta", {"platform": "snes", "game": "Super Mario World",
                                     "preferred_version": {}})
    _, out = call(base, TITLE_URL)
    assert out["rom_id"] == "61627"
    assert svc.store.game_meta("snes", "Super Mario World") == {}


def test_a_bad_preference_is_refused(server):
    base, _ = server
    code, out = call(base, "/api/v1/game/meta", {"platform": "snes", "game": "x",
                                                 "preferred_version": "61627"})
    assert code == 400 and "preferred_version" in out["error"]


def test_single_and_missing_matches_are_unchanged(server):
    base, svc = server
    svc._library_cache = ([smw_rows()[2]], 0.0, "")
    _, out = call(base, TITLE_URL)
    assert out["rom_id"] == "61627" and out["versions"] == [] and out["ambiguous"] is False
    _, out = call(base, "/api/v1/game/detail?platform=snes&title=Chrono%20Trigger&source=")
    assert out["in_library"] is False and out["versions"] == []


def test_file_name_tags():
    assert describe("Super Mario World (U) [!].smc")["regions"] == ["USA"]
    assert describe("Game (USA, Europe) (Rev 1).zip")["regions"] == ["USA", "Europe"]
    assert describe("Game (USA, Europe) (Rev 1).zip")["revision"] == "Rev 1"
    assert describe("Game (J) [b1].sfc")["notes"] == ["Bad dump"]
    assert describe("Game (Beta).zip")["notes"] == ["Beta"]
    assert inner_extension("Super Mario World (U) [!].srm.zip") == ".srm"
    assert inner_extension("Game.zip") == ".zip"


def test_preferred_regions_order_the_recommendation():
    rows = [Game(id="1", name="Game", file_name="Game (Europe).zip"),
            Game(id="2", name="Game", file_name="Game (Japan).zip")]
    assert compare(rows, ["japan", "europe"])["versions"][0]["id"] == "2"
    assert compare(rows, ["europe"])["versions"][0]["id"] == "1"


def test_a_source_link_never_opens_another_librarys_default(server):
    base, _ = server
    call(base, "/api/v1/game/meta", {
        "platform": "snes", "game": "Super Mario World",
        "preferred_version": {"source": "Folder", "id": "/mnt/usb3/roms/snes/Super Mario World.zip"}})
    _, out = call(base, "/api/v1/game/detail?platform=snes&title=Super%20Mario%20World&source=RomM")
    assert (out["source"], out["rom_id"]) == ("RomM", "61627")
    assert len(out["versions"]) == 5


def test_an_id_two_libraries_share_compares_both_games(server):
    base, svc = server
    svc._library_cache = ([Game(id="1", name="Alpha", platform_slug="snes", source="A",
                                file_name="Alpha.sfc"),
                           Game(id="1", name="Beta", platform_slug="snes", source="B",
                                file_name="Beta.sfc")], 0.0, "")
    _, out = call(base, "/api/v1/game/detail?platform=snes&id=1&source=")
    assert out["ambiguous"] is True
    assert sorted(v["source"] for v in out["versions"]) == ["A", "B"]


def test_a_compilation_is_not_the_game():
    rows = [Game(id="1", name="Super Mario World", file_name="Super Mario World.zip"),
            Game(id="2", name="Super Mario World",
                 file_name="Super Mario World + Super Mario All-Stars (U) [!].zip")]
    got = compare(rows, ["usa"])["versions"]
    assert got[0]["id"] == "1"
    assert any("different game" in w for w in got[1]["warnings"])


def test_subtitles_and_articles_still_match():
    from romarr.game_versions import same_title
    assert same_title("The Legend of Zelda", "Legend of Zelda, The")
    assert same_title("Zelda", "Zelda - A Link to the Past")
    assert not same_title("Super Mario World", "Super Demo World - The Legend Continues")


def test_tags_need_word_boundaries_and_keep_revisions():
    assert describe("Game (Demolition).zip")["notes"] == []
    assert describe("Game (Hackensack).zip")["notes"] == []
    assert describe("Game (Beta 1).zip")["notes"] == ["Beta 1"]
    assert describe("Game (USA) (Rev 1.1).zip")["revision"] == "Rev 1.1"


def test_a_too_long_default_is_refused_not_truncated(server):
    base, _ = server
    code, out = call(base, "/api/v1/game/meta", {"platform": "snes", "game": "x",
                                                 "preferred_version": {"source": "Folder",
                                                                       "id": "a" * 5000}})
    assert code == 400 and "4096" in out["error"]


def test_one_library_resolves_its_empty_source():
    from romarr.app import ROMarr
    svc = ROMarr.__new__(ROMarr)
    only = object()
    svc.game_libraries = [({"name": "RomM"}, only)]
    assert svc._library_source("")[1] is only
    svc.game_libraries = [({"name": "RomM"}, only), ({"name": "Folder"}, object())]
    assert svc._library_source("") is None


def test_the_default_saves_and_loads_under_one_title(server):
    base, svc = server
    svc._library_cache = ([Game(id="1", name="Alpha", platform_slug="snes", source="A",
                                file_name="Alpha.sfc"),
                           Game(id="1", name="Beta", platform_slug="snes", source="B",
                                file_name="Beta (U) [!].sfc")], 0.0, "")
    _, out = call(base, "/api/v1/game/detail?platform=snes&id=1&source=")
    key = out["preference_title"]
    call(base, "/api/v1/game/meta", {"platform": "snes", "game": key,
                                     "preferred_version": {"source": "A", "id": "1"}})
    _, again = call(base, "/api/v1/game/detail?platform=snes&id=1&source=")
    assert again["source"] == "A" and again["preference_title"] == key


def test_non_latin_titles_keep_their_identity():
    from romarr.game_versions import same_title
    assert not same_title("ゼルダの伝説", "スーパーマリオワールド")
    assert same_title("ゼルダの伝説", "ゼルダの伝説")
    assert same_title("Pokémon Red", "Pokemon Red")
    assert not same_title("", "Super Mario World")


def test_a_numbered_sequel_is_not_a_subtitle():
    from romarr.game_versions import same_title
    assert not same_title("Dragon Quest", "Dragon Quest VIII - Journey of the Cursed King")
    assert same_title("Dragon Quest VIII", "Dragon Quest VIII - Journey of the Cursed King")
    assert same_title("Zelda", "Zelda: A Link to the Past")


def overlapping_libraries(svc):
    """Two RomM instances can share a display name and a backend-local game ID."""
    configs = [
        {"id": "games-east", "name": "Games", "url": "https://east.example"},
        {"id": "games-west", "name": "Games", "url": "https://west.example"},
    ]
    svc.game_libraries = [(cfg, Romm(RommConfig(base_url=cfg["url"]))) for cfg in configs]
    svc._library_cache = ([
        Game(id="61627", name="Super Mario World", platform_slug="snes", source="Games",
             library_id="games-east", file_name="Super Mario World (U) [!].sfc",
             languages=("English",), size_bytes=524288),
        Game(id="61627", name="Super Mario World", platform_slug="snes", source="Games",
             library_id="games-west", file_name="Super Mario World (J).sfc"),
    ], 0.0, "")


def test_same_named_libraries_open_the_exact_version(server):
    """A backend-local ID cannot send the browser to the other RomM."""
    base, svc = server
    overlapping_libraries(svc)
    _, out = call(base, TITLE_URL)
    assert out["library_id"] == "games-east"
    assert out["romm_url"] == "https://east.example/rom/61627"
    assert [(v["library_id"], v["current"], v["romm_url"]) for v in out["versions"]] == [
        ("games-east", True, "https://east.example/rom/61627"),
        ("games-west", False, "https://west.example/rom/61627"),
    ]

    _, out = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=games-west")
    assert out["library_id"] == "games-west"
    assert not out["ambiguous"]
    assert out["romm_url"] == "https://west.example/rom/61627"


def test_library_id_survives_a_name_change_and_legacy_defaults_are_safe(server):
    """Keep a new default across a rename and ignore a collided older default."""
    from dataclasses import replace

    base, svc = server
    overlapping_libraries(svc)
    preference = {"platform": "snes", "game": "Super Mario World"}
    call(base, "/api/v1/game/meta", {**preference, "preferred_version": {"source": "Games", "id": "61627"}})
    _, out = call(base, TITLE_URL)
    assert out["library_id"] == "games-east"
    assert not any(v["preferred"] for v in out["versions"])

    choice = {"source": "Games", "id": "61627", "library_id": "games-west"}
    assert call(base, "/api/v1/game/meta", {**preference, "preferred_version": choice})[0] == 200
    cfg, backend = svc.game_libraries[1]
    svc.game_libraries[1] = ({**cfg, "name": "Renamed"}, backend)
    first, second = svc._library_cache[0]
    svc._library_cache = ([first, replace(second, source="Renamed")], 0.0, "")
    _, out = call(base, TITLE_URL)
    assert out["library_id"] == "games-west"
    assert [v["source"] for v in out["versions"] if v["preferred"]] == ["Renamed"]
    _, out = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=games-west")
    assert out["source"] == "Renamed"


def test_missing_qualified_version_offers_other_versions_without_opening_them(server):
    """Keep the clicked source unavailable while offering exact alternatives."""
    base, svc = server
    overlapping_libraries(svc)
    svc._library_cache = (svc._library_cache[0][:1], 0.0, "")
    svc.game_libraries.pop()
    result, out = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games"
                       "&library_id=games-west&title=Super%20Mario%20World")
    assert result == 200 and out["result"] == "source-unavailable"
    assert out["title"] == "Super Mario World"
    assert out["item"] is None and not out["romm_url"]
    assert [(v["library_id"], v["current"]) for v in out["versions"]] == [("games-east", False)]

    _, out = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=missing")
    assert out["result"] == "source-unavailable" and out["item"] is None and out["versions"] == []


def test_library_still_reading_does_not_report_a_missing_game(server):
    """A deep link can be reopened once the background library read completes."""
    base, svc = server
    svc._library_cache = (None, 0.0, "")
    _, out = call(base, TITLE_URL)
    assert out["result"] == "reading" and out["title"] == "Super Mario World"


def test_compare_offers_source_actions_only_for_present_game_files(server):
    """Use the chosen RomM for playable files and leave save rows actionable only there."""
    base, svc = server
    overlapping_libraries(svc)
    extra = [
        Game(id="7", name="Super Mario World", platform_slug="snes", source="Games", library_id="games-east",
             file_name="Super Mario World (U).srm.zip"),
        Game(id="8", name="Super Mario World", platform_slug="snes", source="Games", library_id="games-west",
             file_name="Super Mario World.zip", origin="cloud"),
    ]
    svc._library_cache = (svc._library_cache[0] + extra, 0.0, "")
    _, result = call(base, TITLE_URL)
    versions = {(v["library_id"], v["id"]): v for v in result["versions"]}
    east = versions["games-east", "61627"]
    assert east["languages"] == ["English"] and east["size_bytes"] == 524288
    assert east["download_url"] == "https://east.example/api/roms/61627/content/Super%20Mario%20World%20%28U%29%20%5B%21%5D.sfc"
    assert east["play_url"] == "https://east.example/rom/61627/ejs"
    for key in (("games-east", "7"), ("games-west", "8")):
        row = versions[key]
        assert row["romm_url"] and not row["play_url"] and not row["download_url"]


def test_romm_version_metadata_uses_the_existing_library_response(monkeypatch):
    """Missing, malformed, and valid metadata require no per-game network fetch."""
    from types import SimpleNamespace

    backend = Romm(RommConfig(base_url="https://example.test"))
    response = SimpleNamespace(
        json=lambda: {"items": [
            {"id": 1, "name": "Game", "languages": ["English", "French", "English"], "fs_size_bytes": 524288},
            {"id": 2, "name": "Game", "languages": "English", "fs_size_bytes": True},
            {"id": 3, "name": "Game"},
        ]},
        raise_for_status=lambda: None)
    monkeypatch.setattr(backend, "_get", lambda *_: response)
    a, b, c = backend.games()
    assert a.languages == ("English", "French") and a.size_bytes == 524288
    assert b.languages == c.languages == () and b.size_bytes is c.size_bytes is None


def test_unavailable_library_status_is_specific_with_duplicate_labels(server):
    """A failure in one backend with the same name does not mark both unavailable."""
    base, svc = server
    overlapping_libraries(svc)
    svc._library_cache = ([], 0.0, "")
    svc._library_reasons = {"games-west": "TimeoutError"}
    _, west = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=games-west")
    _, east = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=games-east")
    assert west["result"] == "source-unavailable"
    assert east["result"] == "missing"


# ---- 1.20: identity across libraries and recovery for an unavailable source ----

def test_refresh_stamps_every_row_with_its_librarys_stable_id():
    """Two libraries with one display name and one record ID stay two rows."""
    from test_library_change_check import Server, make_service, run

    class Backend(Server):
        def __init__(self, title):
            super().__init__()
            self.title = title

        def count(self):
            return 1

        def games(self, limit=60, offset=0, timeout=None):
            return [] if offset else [Game(id="7", name=self.title, platform="snes",
                                           platform_slug="snes", file_name=f"{self.title}.sfc")]

    service = make_service(Backend("Chrono Trigger"))
    service.game_libraries = [({"id": "lib-a", "name": "Games"}, Backend("Chrono Trigger")),
                              ({"id": "lib-b", "name": "Games"}, Backend("Chrono Trigger"))]
    run(service, 1)
    rows = service._library_cache[0]
    assert [(g.id, g.library_id, g.source) for g in rows] == [("7", "lib-a", "Games"), ("7", "lib-b", "Games")]
    assert [r["library_id"] for r in call_rows(rows)] == ["lib-a", "lib-b"]


def call_rows(rows):
    from dataclasses import asdict
    return [asdict(g) for g in rows]


def test_a_default_in_one_same_named_library_never_marks_the_other(server):
    """Both libraries hold record 61627; the default belongs to one of them."""
    base, svc = server
    overlapping_libraries(svc)
    pref = {"platform": "snes", "game": "Super Mario World"}
    choice = {"source": "Games", "id": "61627", "library_id": "games-west"}
    assert call(base, "/api/v1/game/meta", {**pref, "preferred_version": choice})[0] == 200
    _, out = call(base, TITLE_URL)
    assert [(v["library_id"], v["preferred"]) for v in out["versions"]] == [
        ("games-east", False), ("games-west", True)]
    assert out["library_id"] == "games-west"
    # The other library's own link still opens the other library's row.
    _, east = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=games-east")
    assert east["library_id"] == "games-east" and east["item"]["file_name"].endswith("[!].sfc")


def test_an_old_link_with_a_shared_name_says_it_was_ambiguous(server):
    """`#game/snes/61627/Games` predates library IDs: open one, but say so."""
    base, svc = server
    overlapping_libraries(svc)
    _, out = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games")
    assert out["result"] == "found" and out["ambiguous"]
    assert "61627" in out["link_notice"] and "2 libraries" in out["link_notice"]
    assert len(out["versions"]) == 2
    # A link that names its library, or a title link, needs no warning.
    _, exact = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=games-east")
    assert exact["link_notice"] == ""
    _, titled = call(base, TITLE_URL)
    assert titled["link_notice"] == ""


@pytest.mark.parametrize("link, kind, wording", [
    ("&id=61627&source=Games&library_id=gone&title=Super%20Mario%20World", "library-removed", "no longer configured"),
    ("&id=61627&source=Old%20name&title=Super%20Mario%20World", "library-not-found", "renamed or removed"),
])
def test_a_link_to_a_library_that_is_gone_explains_and_opens_nothing(server, link, kind, wording):
    """Removed, or an older name-only link whose library was renamed away."""
    base, svc = server
    overlapping_libraries(svc)
    _, out = call(base, "/api/v1/game/detail?platform=snes" + link)
    assert out["result"] == "source-unavailable" and out["recovery"]["kind"] == kind
    assert wording in out["recovery"]["message"]
    assert out["item"] is None and out["library_id"] == "" and out["romm_url"] == ""
    # The same-title entries are offered for the person to choose, never chosen.
    assert [(v["library_id"], v["current"]) for v in out["versions"]] == [
        ("games-east", False), ("games-west", False)]
    assert out["recovery"]["basis"] == "title"
    assert {c["library_id"] for c in out["recovery"]["candidates"]} == {"games-east", "games-west"}


def test_an_offline_library_is_not_called_gone(server):
    """The reason ROMarr last recorded is passed on, and its sibling still answers."""
    base, svc = server
    overlapping_libraries(svc)
    svc._library_cache = (svc._library_cache[0][:1], 0.0, "")
    svc._library_reasons = {"games-west": "credentials rejected (HTTP 401). Check the API key."}
    _, out = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games"
                  "&library_id=games-west&title=Super%20Mario%20World")
    recovery = out["recovery"]
    assert recovery["kind"] == "library-offline" and out["result"] == "source-unavailable"
    assert "could not be read just now" in recovery["message"]
    assert "credentials rejected" in recovery["message"]
    assert recovery["library"] == {"id": "games-west", "name": "Games"}
    assert out["item"] is None
    assert [v["library_id"] for v in out["versions"]] == ["games-east"]
    assert not any(v["current"] for v in out["versions"])
    # Nothing is double-reported: the failing library is the subject, not a footnote.
    assert recovery["offline"] == [{"id": "games-west", "name": "Games",
                                    "detail": "credentials rejected (HTTP 401). Check the API key."}]


def test_a_readable_library_that_dropped_the_record_says_so(server):
    base, svc = server
    overlapping_libraries(svc)
    _, out = call(base, "/api/v1/game/detail?platform=snes&id=99999&source=Games"
                  "&library_id=games-west&title=Super%20Mario%20World")
    assert out["result"] == "missing" and out["recovery"]["kind"] == "missing"
    assert "no longer lists this version" in out["recovery"]["message"]
    assert out["item"] is None and out["recovery"]["library"]["id"] == "games-west"
    assert len(out["versions"]) == 2


def test_an_id_only_link_to_a_gone_library_offers_record_matches_with_a_warning(server):
    """No title in an old bookmark: same-ID rows are listed, flagged as a guess, never opened."""
    base, svc = server
    overlapping_libraries(svc)
    _, out = call(base, "/api/v1/game/detail?platform=snes&id=61627&source=Games&library_id=gone")
    recovery = out["recovery"]
    assert recovery["kind"] == "library-removed" and recovery["basis"] == "record-id"
    assert out["item"] is None and out["title"] == "" and out["versions"] == []
    assert [c["library_id"] for c in recovery["candidates"]] == ["games-east", "games-west"]
    assert all(c["library_name"] == "Games" for c in recovery["candidates"])

    _, nothing = call(base, "/api/v1/game/detail?platform=snes&id=424242&source=Gone")
    assert nothing["recovery"]["candidates"] == [] and nothing["item"] is None


def test_an_unresolved_title_mentions_libraries_that_could_not_be_read(server):
    base, svc = server
    overlapping_libraries(svc)
    svc._library_reasons = {"games-west": "HTTP 502 from the library server."}
    _, out = call(base, "/api/v1/game/detail?platform=snes&title=Nonexistent%20Game")
    assert out["result"] == "missing" and out["recovery"]["kind"] == "missing"
    assert "1 could not be read" in out["recovery"]["message"]
    assert out["item"] is None and out["recovery"]["candidates"] == []


def test_a_found_game_has_no_recovery_block(server):
    base, _ = server
    _, out = call(base, TITLE_URL)
    assert out["result"] == "found" and out["recovery"] is None


def test_the_game_page_script_keeps_the_phone_layout_and_recovery_hooks():
    """The versions card is one card per version on a phone, with real cell labels."""
    from romarr.ui import JS, CSS
    card = JS[JS.index("function gameVersionsCard(d){"):JS.index("function gameRecoveryCard(d){")]
    cells = card.count("<td role=\"cell\"")
    assert cells == 8
    assert card.count("data-label=") == 6 and "class=\"vfile\"" in card and "class=\"vact\"" in card
    assert "class=\"vtable\"" in card and "data-ver-current" in card and "data-ver-jump" in card
    assert "@media(max-width:700px){\n  table.vtable," in CSS
    assert "content:attr(data-label)" in CSS and "table.vtable thead{position:absolute" in CSS
    assert "gameRecoveryCard(d)+gameVersionsCard(d)" in JS and "d.recovery" in JS
    # Old links keep working: the route still takes `#game/<slug>/<id>/<source>`.
    assert "const version=pageVersion,[slug,idOrTitle,source,libraryId,fallbackTitle]=ROUTE_ARGS;" in JS
