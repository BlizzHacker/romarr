"""A title-only source's own words decide whether its result is the right copy.

The item texts are real Archive.org listings, frozen on 2026-12-28.
"""
import pytest

from romarr import hub
from romarr.app import ROMarr
from romarr.downloaders import HubConfig, HubDownloader
from romarr.platform_evidence import (
    DEVELOPMENT,
    EXTRA_WORDS,
    ONE_DISC,
    UNCONFIRMED,
    read,
)
from romarr.platforms import resolve
from romarr.selection import Release, best_release, judge

X360 = resolve("xbox360")
GAME = "Viva Pinata"
TAGS_PC = "Viva Pinata; Viva Piñata; Rare; Microsoft; Redump; IBM - PC Compatible; ibm pc compatible"


@pytest.mark.parametrize("title, texts, expected", [
    ("Viva Pinata (USA, Europe) (Disc 1)", {"subjects": TAGS_PC}, ("win", ONE_DISC)),
    ("Viva Pinata", {"subjects": "xbox", "description": "Xbox 360 Game"},
     ("xbox360", "")),
    ("Viva Pinata", {"subjects": "Xbox 360; Xbox; Redump"}, ("xbox360", "")),
    ("Viva Pinata", {"subjects": "Xbox; 360; Viva; Pinata"}, ("xbox360", "")),
    ("Viva Pinata [Xbox 360]", {}, ("xbox360", "")),
    ("Viva Pinata", {"subjects": "Video Games", "description": "Viva Pinata (2007)"},
     ("", UNCONFIRMED)),
    ("Viva Pinata", {"subjects": "xbox"}, ("", UNCONFIRMED)),
    ("Viva Pinata", {"subjects": "Xbox 360; PC"}, ("", UNCONFIRMED)),
    ("Viva Pinata", {"description": "Released for Xbox 360 and later for Windows."},
     ("", UNCONFIRMED)),
    ("Viva Pinata (October 13, 2006 prototype)", {"subjects": "prototype; xbox360; rare"},
     ("xbox360", DEVELOPMENT)),
    ("Viva Pinata", {"subjects": "xbox360", "collections": "xbox360pressprotos"},
     ("xbox360", DEVELOPMENT)),
])
def test_evidence_from_real_listings(title, texts, expected):
    assert tuple(read(X360, GAME, title, **texts)) == expected


@pytest.mark.parametrize("title", [
    "Halo 3 (Mar 11 2007) (Delta)", "Halo 3 ( Delta, Mar 07, 2007)",
    "Halo 3 (Aug 10 2007) (Expo Build)", "Halo 3 (Australia) (Press Kit) (20070511)",
])
def test_dated_builds_are_left_to_a_person(title):
    assert read(X360, "Halo 3", title, subjects="Xbox 360").manual_only == DEVELOPMENT


def test_the_games_own_name_is_not_evidence():
    """"Wii Sports" names the Wii; so does every file about it."""
    wii = resolve("wii")
    assert read(wii, "Wii Sports", "Wii Sports", description="Wii Sports is fun") == ("", UNCONFIRMED)
    assert read(wii, "Wii Sports", "Wii Sports (Europe) Wii").hint == "wii"
    assert read(X360, "Alpha Protocol", "Alpha Protocol", subjects="Xbox 360") == ("xbox360", "")


@pytest.mark.parametrize("prose", ["Switch to disc 2 at the end.", "A 7 GB download.",
                                   "The genesis of a series, near Saturn."])
def test_ordinary_words_in_prose_name_no_platform(prose):
    assert read(resolve("switch"), "Some Game", "Some Game", description=prose).hint == ""


@pytest.mark.parametrize("game, title, manual", [
    ("Halo 3", "Halo 3 Xbox 360 Fileshare Files", EXTRA_WORDS),
    ("Halo 3", "Halo 3 with all dlc, armor unlock and colored mainmenu", EXTRA_WORDS),
    ("Halo 3", "Halo 3 (USA) (En,Fr) [Redump]", ""),
    ("Super Mario Galaxy", "Super Mario Galaxy (USA) Nintendo Wii ROM", ""),
    ("Wii Sports", "Wii Sports ( USA) ( Rev 1). 7z", ""),
    ("Wii Sports", "Wii Sports (USA) wbfs file", ""),
])
def test_unexplained_words_in_a_title_are_left_to_a_person(game, title, manual):
    """Seen live: the only "confirmed" Halo 3 was a bundle of shared files."""
    wanted = resolve("xbox360" if game == "Halo 3" else "wii")
    assert read(wanted, game, title, subjects=wanted.name).manual_only == manual


@pytest.mark.parametrize("slug", ["win", "dos"])
def test_a_pc_label_fits_either_pc_platform(slug):
    """The catalogue files "IBM PC compatible" under DOS; Windows discs carry it too."""
    assert read(resolve(slug), GAME, GAME, subjects=TAGS_PC) == (slug, "")


def _release(title, **kw):
    return Release(title=title, size=7 * 10**9, seeders=0, categories=(1000,),
                   download_url="hub://x", protocol="hub", indexer="hub:archive-org", **kw)


def test_an_unconfirmed_release_is_offered_but_never_picked():
    loose = _release(GAME, manual_only=UNCONFIRMED)
    assert judge(loose, GAME, X360).accepted
    assert best_release([loose], GAME, X360) is None
    sure = _release(GAME, platform_hint="xbox360")
    assert best_release([loose, sure], GAME, X360) is sure


def _row(n, title, **extra):
    return {"title": title, "plugin": "archive-org", "source_id": f"item-{n}", "platform": None,
            "size_bytes": 7 * 10**9, "url": f"https://archive.org/details/item-{n}",
            "extra": {"requested_platform": "xbox360", **extra}}


def _service(tmp_path, monkeypatch, rows):
    """A ROMarr whose only source is an Archive.org plugin returning `rows`."""
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})
    svc.clients = [HubDownloader(HubConfig(save_path=str(tmp_path / "hub")))]
    monkeypatch.setattr(hub, "searchable_plugins", lambda: ["archive-org"])
    monkeypatch.setattr(hub, "search", lambda *a, **k: (rows, ""))
    monkeypatch.setattr(hub, "resolve_torrents", lambda r: r)
    monkeypatch.setattr(svc, "downloads_allowed", lambda: True)
    return svc


PC = _row(1, "Viva Pinata (USA, Europe) (Disc 1)", subjects=TAGS_PC)
LOOSE = _row(2, "Viva Pinata", subjects="Video Games")
SURE = _row(3, "Viva Pinata", subjects="Xbox 360")


def test_an_automatic_request_grabs_the_confirmed_copy(tmp_path, monkeypatch):
    svc = _service(tmp_path, monkeypatch, [PC, LOOSE, SURE])
    grabbed = []
    monkeypatch.setattr(svc, "grab", lambda release, *a, **k: grabbed.append(release) or {"ok": True})
    assert svc.request(GAME, "xbox360")["ok"]
    assert [hub.decode_result(r.download_url)["source_id"] for r in grabbed] == ["item-3"]


def test_an_automatic_request_leaves_an_unconfirmed_copy_and_says_so(tmp_path, monkeypatch):
    svc = _service(tmp_path, monkeypatch, [PC, LOOSE])
    monkeypatch.setattr(svc, "grab", lambda *a, **k: pytest.fail("grabbed an unconfirmed copy"))
    out = svc.request(GAME, "xbox360")
    assert not out["ok"] and "1 to choose from in Interactive Search" in out["error"]


def test_interactive_search_shows_why_a_copy_is_not_automatic(tmp_path, monkeypatch):
    svc = _service(tmp_path, monkeypatch, [PC, LOOSE, SURE])
    items = {i["hub_source_id"]: i for i in svc.candidates(GAME, "xbox360")["items"]}
    assert not items["item-1"]["accepted"]
    assert items["item-2"]["accepted"] and items["item-2"]["grabbable"]
    assert any("platform unconfirmed" in why for why in items["item-2"]["reasons"])
    assert items["item-3"]["score"] > items["item-2"]["score"]


def test_rows_from_other_plugins_are_untouched(tmp_path, monkeypatch):
    row = {**LOOSE, "extra": {}}
    (release,) = _service(tmp_path, monkeypatch, [row])._hub_releases(GAME, X360)
    assert (release.platform_hint, release.manual_only) == ("", "")


@pytest.mark.parametrize("error, next_item", [
    ("PluginCallError: plugin archive-org: ItemUnusable: split into parts", "item-4"),
    ("PluginCallError: plugin archive-org: ImportRefused: HTTP 503", None),
])
def test_an_item_that_can_never_import_gives_way_to_the_next(tmp_path, monkeypatch, error, next_item):
    """Otherwise every later search would choose the same unusable item."""
    other = _row(4, "Viva Pinata (USA)", subjects="Xbox 360")
    svc = _service(tmp_path, monkeypatch, [SURE, other])
    client = svc.clients[0]
    client.romarr_id = "hub-1"
    client._fetch = lambda row, target: {"ok": False, "error": error, "files": []}
    monkeypatch.setattr(svc, "_replacement_waits_for_backoff", lambda *a: False)
    assert svc.request(GAME, "xbox360")["ok"]
    first = hub.decode_result(client._read()[0]["url"])["source_id"]
    client.completed()
    svc._fail_dead_ledger_rows()
    svc.retire_dead_downloads()
    tried = [hub.decode_result(row["url"])["source_id"] for row in client._read()]
    if next_item:
        assert len(tried) == 2 and set(tried) == {"item-3", "item-4"}
    else:
        assert tried == [first]


@pytest.mark.parametrize("slug, title, texts", [
    ("xbox", "Halo", {"subjects": "Xbox One"}),
    ("xbox", "Halo", {"subjects": "Xbox Series X"}),
    ("wiiu", "Halo (Wii) (U)", {}),
    ("wiiu", "Halo", {"subjects": "Nintendo Wii; U.S."}),
    ("ps2", "Halo", {"subjects": "PlayStation; 2 players"}),
    ("ps3", "Halo", {"subjects": "PlayStation; PSX", "description": "Playable on PS3."}),
    ("xbox360", "Halo", {"description": "Works with an Xbox 360 controller. Run setup.exe."}),
    ("xbox360", "Halo", {"subjects": "repack; xbox 360 controller"}),
    ("xbox360", "Halo", {"subjects": "Xbox", "description": "Backwards compatible with Xbox 360."}),
    ("xbox360", "Halo", {"subjects": "Xbox 360; repack"}),
    ("wiiu", "Halo", {"subjects": "Wii", "description": "Runs on Wii U too."}),
])
def test_a_neighbouring_machine_or_an_accessory_confirms_nothing(slug, title, texts):
    wanted = resolve(slug)
    hint, manual = read(wanted, "Halo", title, **texts)
    offer = _release(title, platform_hint=hint, manual_only=manual)
    assert hint != slug
    assert best_release([offer], "Halo", wanted) is None


@pytest.mark.parametrize("what", ["Manual", "Soundtrack", "Save Files", "Mods", "Mod Tools",
                                  "Map Pack", "Strategy Guide", "Theme", "Covers"])
def test_things_made_for_a_game_are_not_the_game(what):
    assert read(X360, "Halo 3", f"Halo 3 ({what})", subjects="Xbox 360").manual_only == EXTRA_WORDS


def test_one_disc_of_several_is_left_to_a_person():
    assert read(X360, "Halo 3", "Halo 3 (Disc 2)", subjects="Xbox 360").manual_only == ONE_DISC


@pytest.mark.parametrize("game, title, aliases", [
    ("Viva Pinata", "Viva Piñata", ()), ("Assassin's Creed", "Assassins Creed", ()),
    ("Fable II", "Fable 2", ()), ("The Orange Box", "Orange Box, The", ()),
    ("Resident Evil 5", "Biohazard 5 (Japan)", ("Biohazard 5",)),
    ("Mod Nation Racers", "Mod Nation Racers", ()),
])
def test_another_spelling_of_the_game_is_still_the_game(game, title, aliases):
    assert read(X360, game, title, subjects="Xbox 360", aliases=aliases) == ("xbox360", "")


def test_files_fetched_together_get_a_folder_of_their_own():
    """The importer is given that folder, not the one all downloads share."""
    from types import SimpleNamespace
    one = hub._plan_folder(SimpleNamespace(title="Halo 3: a/b", source_id="x"))
    two = hub._plan_folder(SimpleNamespace(title="Halo 3: a/b", source_id="y"))
    assert one != two and not set(one) & set('/\\:*?"<>|')


@pytest.mark.parametrize("title", [
    "Viva Pinata (Viva Pinata + Viva Pinata Trouble in Paradise)",
    "Viva Pinata (Xbox 360 controller support)",
])
def test_unexplained_words_in_brackets_are_left_to_a_person(title):
    assert read(X360, GAME, title, subjects="Xbox 360").manual_only == EXTRA_WORDS


@pytest.mark.parametrize("title", [
    "Viva Pinata (USA, Europe) (En,Ja,Fr,De,Es,It) (Rev 2)", "Viva Pinata [4D5307E6]",
    "Viva Pinata (2006) [Xbox 360] [Region Free]", "Viva Pinata (Viva Pinata) (v1.1) [!]",
])
def test_ordinary_dump_tags_do_not_hold_a_copy_back(title):
    assert read(X360, GAME, title, subjects="Xbox 360") == ("xbox360", "")
