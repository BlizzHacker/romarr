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
    assert "verified good dump" in out["recommended_reason"]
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
    assert out["versions"][-1]["id"] == "61628"          # the save file ranks last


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
