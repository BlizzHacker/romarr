"""Box art and metadata for a folder library (#542)."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from romarr import frontends, scrape_media
from romarr.libraries import LIBRARY_TYPES
from romarr.retro_metadata import screenscraper_game

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


def rom(tmp_path: Path, system: str = "snes", name: str = "Chrono Trigger (USA).sfc") -> Path:
    path = tmp_path / "roms" / system / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"rom")
    return path


IDENTITY = {"title": "Chrono Trigger", "summary": "Time travel.",
            "released": "1995-03-11", "developer": "Square",
            "genres": ["RPG"], "cover_url": "https://example.test/cover",
            "screenshot_url": "https://example.test/ss",
            "marquee_url": "https://example.test/wheel"}


def test_folder_import_writes_art_but_defers_gamelist_until_launch_file_is_known(tmp_path):
    launch = rom(tmp_path, "xbox360", "Sample Game/default.xex")
    folder = launch.parent
    gamelist = folder.parent / "gamelist.xml"
    kinds = ("cover",)
    scrape_media.run([{"path": str(folder), "folder": str(folder)}],
                     lambda item: IDENTITY, style="legacy", kinds=kinds,
                     fetch=lambda url: PNG, pause=0)
    assert (folder.parent / "images" / "Sample Game-thumb.png").is_file()
    assert not gamelist.exists()

    items = scrape_media.plan([{"path": str(launch), "folder": str(folder)}],
                              "legacy", kinds, known=lambda row: IDENTITY)
    assert len(items) == 1
    assert items[0]["missing"] == []
    scrape_media.run(items, lambda item: IDENTITY, style="legacy", kinds=kinds,
                     fetch=lambda url: pytest.fail("already cached art"), pause=0)
    entries = ET.parse(gamelist).findall("game")
    assert [entry.findtext("path") for entry in entries] == ["./Sample Game/default.xex"]
    assert entries[0].findtext("thumbnail") == "./images/Sample Game-thumb.png"


def test_es_date_handles_every_shape_providers_send():
    assert scrape_media.es_date("1995-03-11") == "19950311T000000"
    assert scrape_media.es_date("1995-3") == "19950301T000000"
    assert scrape_media.es_date("1995") == "19950101T000000"
    assert scrape_media.es_date("") == ""
    assert scrape_media.es_date("March") == ""


def test_only_images_are_saved():
    assert scrape_media.sniff_image(PNG) == ".png"
    assert scrape_media.sniff_image(JPG) == ".jpg"
    assert scrape_media.sniff_image(b"<html>not an image") == ""


def test_es_de_layout_puts_media_by_rom_name(tmp_path):
    path = rom(tmp_path)
    root = tmp_path / "downloaded_media"
    cover = scrape_media.targets("es-de", path, ("cover",), root=root)[0]
    assert cover.folder == root / "snes" / "covers"
    assert cover.base == "Chrono Trigger (USA)"
    assert scrape_media.gamelist_path("es-de", path.parent, root=root) == \
        tmp_path / "gamelists" / "snes" / "gamelist.xml"


def test_nested_layout_keeps_the_system_name(tmp_path):
    path = rom(tmp_path, system="snes/roms")
    assert scrape_media.system_of(path.parent) == "snes"


def test_legacy_layout_uses_an_images_folder(tmp_path):
    path = rom(tmp_path)
    cover = scrape_media.targets("legacy", path, ("cover",))[0]
    assert cover.folder == path.parent / "images"
    assert cover.base == "Chrono Trigger (USA)-thumb"
    assert cover.tag == "thumbnail"


def test_preview_lists_only_games_missing_media(tmp_path):
    have = rom(tmp_path, name="Have.sfc")
    want = rom(tmp_path, name="Want.sfc")
    images = have.parent / "images"
    images.mkdir()
    (images / "Have-thumb.jpg").write_bytes(JPG)
    rows = [{"path": str(have), "title": "Have"}, {"path": str(want), "title": "Want"}]
    items = scrape_media.plan(rows, "legacy", ("cover",))
    assert [i["file"] for i in items] == ["Want.sfc"]
    assert items[0]["missing"] == ["cover"]


def test_a_run_saves_media_and_fills_the_gamelist(tmp_path):
    path = rom(tmp_path)
    fetched = []

    def fetch(url):
        fetched.append(url)
        return PNG

    items = scrape_media.plan([{"path": str(path)}], "legacy", scrape_media.KINDS)
    state = scrape_media.run(items, lambda item: IDENTITY, style="legacy",
                             fetch=fetch, pause=0)
    assert state.state == "done" and state.saved == 3 and state.found == 1
    assert sorted(fetched) == sorted([IDENTITY["cover_url"], IDENTITY["screenshot_url"],
                                      IDENTITY["marquee_url"]])
    game = ET.parse(path.parent / "gamelist.xml").getroot().find("game")
    assert game.findtext("path") == "./Chrono Trigger (USA).sfc"
    assert game.findtext("thumbnail") == "./images/Chrono Trigger (USA)-thumb.png"
    assert game.findtext("image") == "./images/Chrono Trigger (USA)-image.png"
    assert game.findtext("marquee") == "./images/Chrono Trigger (USA)-marquee.png"
    assert game.findtext("releasedate") == "19950311T000000"
    assert game.findtext("developer") == "Square"
    assert game.findtext("genre") == "RPG"
    assert game.findtext("desc") == "Time travel."


def test_existing_media_and_gamelist_fields_are_never_replaced(tmp_path):
    path = rom(tmp_path)
    images = path.parent / "images"
    images.mkdir()
    mine = images / "Chrono Trigger (USA)-thumb.jpg"
    mine.write_bytes(JPG)
    (path.parent / "gamelist.xml").write_text(
        "<gameList><game><path>./Chrono Trigger (USA).sfc</path>"
        "<name>My name</name><desc>My words</desc></game></gameList>", encoding="utf-8")
    items = [{"path": str(path), "title": "Chrono Trigger"}]
    scrape_media.run(items, lambda item: IDENTITY, style="legacy",
                     kinds=("cover",), fetch=lambda url: PNG, pause=0)
    assert mine.read_bytes() == JPG
    assert not (images / "Chrono Trigger (USA)-thumb.png").exists()
    game = ET.parse(path.parent / "gamelist.xml").getroot().find("game")
    assert game.findtext("name") == "My name"
    assert game.findtext("desc") == "My words"
    assert game.findtext("thumbnail") == "./images/Chrono Trigger (USA)-thumb.jpg"
    assert game.findtext("developer") == "Square"


def test_a_spent_quota_stops_the_run(tmp_path):
    paths = [rom(tmp_path, name=f"Game {n}.sfc") for n in range(3)]
    asked = []

    def identify(item):
        asked.append(item["path"])
        return {}

    items = [{"path": str(p)} for p in paths]
    state = scrape_media.run(items, identify, style="es-de", root=tmp_path / "media",
                             quota_spent=lambda: len(asked) >= 2, pause=0)
    assert state.state == "quota"
    assert len(asked) == 2 and state.done == 1


def test_a_run_pauses_between_lookups(tmp_path):
    paths = [rom(tmp_path, name=f"Game {n}.sfc") for n in range(3)]
    pauses = []
    scrape_media.run([{"path": str(p)} for p in paths], lambda item: {},
                     style="es-de", root=tmp_path / "media", pause=1.5,
                     sleep=pauses.append)
    assert pauses == [1.5, 1.5]


def test_a_hostile_gamelist_is_not_parsed(tmp_path):
    hostile = tmp_path / "gamelist.xml"
    hostile.write_text('<!DOCTYPE x [<!ENTITY a "b">]><gameList/>', encoding="utf-8")
    with pytest.raises(ValueError):
        scrape_media.merge_gamelist(hostile, [{"path": "./a.sfc", "name": "A"}])


def test_non_http_media_urls_are_refused():
    with pytest.raises(ValueError):
        scrape_media.fetch_image("file:///etc/passwd")


def test_screenscraper_supplies_developer_screenshot_and_marquee():
    info = screenscraper_game({
        "noms": [{"region": "wor", "text": "Chrono Trigger"}],
        "developpeur": {"text": "Square"},
        "medias": [{"type": "box-2D", "region": "us", "url": "https://x/box"},
                   {"type": "ss", "region": "wor", "url": "https://x/ss"},
                   {"type": "wheel", "region": "wor", "url": "https://x/wheel"}],
    })
    assert info.developer == "Square"
    assert info.cover_url == "https://x/box"
    assert info.screenshot_url == "https://x/ss"
    assert info.marquee_url == "https://x/wheel"


def test_folder_and_retrobat_libraries_offer_scraping():
    for kind in ("folder", "retrobat"):
        names = {f["name"] for f in LIBRARY_TYPES[kind]["fields"]}
        assert {"scrape_media", "scrape_screenshots", "scrape_marquees"} <= names
    assert "scrape_media" not in {f["name"] for f in LIBRARY_TYPES["romm"]["fields"]}


def test_style_is_off_unless_chosen():
    assert scrape_media.style_for({}) == ""
    assert scrape_media.style_for({"scrape_media": "es-de"}) == "es-de"
    assert scrape_media.style_for({"scrape_media": "bogus"}) == ""
    assert scrape_media.kinds_for({"scrape_marquees": True}) == ("cover", "marquee")


def test_exported_gamelist_carries_scraped_metadata():
    xml = frontends.to_gamelist([{"filename": "a.sfc", "title": "A",
                                  "releasedate": "19950311T000000",
                                  "developer": "Square", "genre": "RPG"}])
    game = ET.fromstring(xml).find("game")
    assert game.findtext("developer") == "Square"
    assert game.findtext("releasedate") == "19950311T000000"
    assert game.findtext("genre") == "RPG"


def _service(tmp_path, style="legacy"):
    from romarr.app import ROMarr
    from romarr.libraries import Game

    library = tmp_path / "roms"
    (library / "snes").mkdir(parents=True)
    (library / "snes" / "Chrono Trigger (USA).sfc").write_bytes(b"rom")
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json"),
                      "LIBRARY_PATH": str(library)})
    service.store.put_item("libraries", {"id": "shelf", "name": "Shelf", "type": "folder",
                                         "enable": True, "path": str(library),
                                         "is_default": True, "scrape_media": style})
    service.reload_libraries()
    service._library_cache = ([Game("1", "Chrono Trigger", platform_slug="snes",
                                    file_name="Chrono Trigger (USA).sfc", source="Shelf")],
                              0, "")
    return service, library


def test_service_previews_and_scrapes_a_folder_library(tmp_path, monkeypatch):
    import time

    service, library = _service(tmp_path)
    preview = service.scrape_library_preview("shelf")
    assert preview["style"] == "legacy"
    assert preview["missing"] == 1 and preview["items"][0]["missing"] == ["cover"]

    # Identified at import, by hash: the run reuses it and asks no provider.
    service.store.set_game_identity("snes", "Chrono Trigger (USA)", IDENTITY)
    monkeypatch.setattr(scrape_media, "fetch_image", lambda url: PNG)
    service.scrape_library_start("shelf")
    for _ in range(100):
        if service.scrape_library_status()["state"] != "running":
            break
        time.sleep(0.05)
    status = service.scrape_library_status()
    assert status["state"] == "done" and status["saved"] == 1
    assert (library / "snes" / "images" / "Chrono Trigger (USA)-thumb.png").is_file()
    assert service.scrape_library_preview("shelf")["missing"] == 0
    rows = service.frontend_rows("snes")
    assert rows[0]["developer"] == "Square"


def test_service_refuses_a_library_server(tmp_path):
    service, _ = _service(tmp_path)
    with pytest.raises(ValueError):
        service.scrape_library_preview("no-such-library")


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_written_gamelist_is_readable_by_a_frontend_user(tmp_path):
    """mkstemp makes 0600 files; a frontend running as another user (an
    Unraid share, a handheld over SMB) must still be able to read it."""
    path = tmp_path / "gamelist.xml"
    scrape_media.merge_gamelist(path, [{"path": "./a.sfc", "name": "A"}])
    assert path.stat().st_mode & 0o777 == 0o666 & ~scrape_media._process_umask()

    path.chmod(0o664)
    scrape_media.merge_gamelist(path, [{"path": "./b.sfc", "name": "B"}])
    assert path.stat().st_mode & 0o777 == 0o664

    # Rewrites must not broaden an operator's access policy.
    for index, mode in enumerate((0o600, 0o640)):
        path.chmod(mode)
        scrape_media.merge_gamelist(path, [{"path": f"./private-{index}.sfc", "name": "Private"}])
        assert path.stat().st_mode & 0o777 == mode


def test_the_umask_is_read_without_changing_it():
    before = scrape_media._process_umask()
    assert 0 <= before <= 0o777
    assert scrape_media._process_umask() == before


def test_explicit_scrape_enriches_cover_only_identity(tmp_path, monkeypatch):
    import threading
    from romarr.metadata import GameInfo

    service, _ = _service(tmp_path)
    original = dict(IDENTITY, screenshot_url="", marquee_url="")
    service.store.set_game_identity("snes", "Chrono Trigger (USA)", original)
    monkeypatch.setattr(scrape_media, "kinds_for", lambda cfg: ("cover", "screenshot", "marquee"))
    finished = threading.Event()
    fetched = []
    class Metadata:
        def can_identify(self):
            return True
        def identify(self, **kwargs):
            return GameInfo(title="Unverified title", cover_url="https://art.example/wrong.png",
                            screenshot_url="https://art.example/shot.png",
                            marquee_url="https://art.example/marquee.png")
    service.metadata = Metadata()
    def fake_run(items, identify, **kwargs):
        try:
            fetched.append(identify(items[0]))
        finally:
            kwargs["run_state"].state = "done"
            finished.set()
    monkeypatch.setattr(scrape_media, "run", fake_run)
    service.scrape_library_start("shelf")
    assert finished.wait(3)
    [identity] = fetched
    assert identity == dict(original, screenshot_url="https://art.example/shot.png",
                            marquee_url="https://art.example/marquee.png")

def test_scrape_enrichment_preserves_identity_saved_during_lookup(tmp_path):
    service, _ = _service(tmp_path)
    title, stem = "Chrono Trigger", "Chrono Trigger (USA)"
    previous = {"title": "Earlier identity", "cover_url": "https://art.example/old.png"}
    imported = {"title": "Verified identity", "cover_url": "https://art.example/verified.png",
                "marquee_url": "https://art.example/verified-marquee.png"}
    service.store.set_game_identity("snes", stem, previous)
    observed = service._stored_identity("snes", title, stem)
    assert observed == previous
    # The import saves after Scrape reads its snapshot, before Scrape commits.
    service.store.set_game_identity("snes", stem, imported)
    provider = dict(previous, screenshot_url="https://art.example/shot.png",
                    marquee_url="https://art.example/other-marquee.png")
    result = service.store.merge_scrape_identity(
        "snes", title, stem, provider, ["screenshot_url", "marquee_url"])
    assert result == dict(imported, screenshot_url="https://art.example/shot.png")
    assert service.store.game_meta("snes", stem)["identity"] == result
    assert not service.store.game_meta("snes", title).get("identity")


def test_cover_lookup_rechecks_scrape_after_provider_lock(tmp_path, monkeypatch):
    from romarr import folder_covers

    service, _ = _service(tmp_path)
    class Metadata:
        def identify_checked(self, **kwargs):
            pytest.fail("cover paid for a lookup while an explicit scrape was active")
    class AdmissionLock:
        def __enter__(self):
            service._scrape_run = scrape_media.Run()
        def __exit__(self, *_):
            pass
    service.metadata = Metadata()
    monkeypatch.setattr(service, "_PROVIDER_CALL_LOCK", AdmissionLock())
    assert service._cover_lookup({"platform": "snes", "name": "Game", "filename": "Game.sfc"}) == folder_covers.BUSY


def test_a_game_with_its_art_is_revisited_for_what_its_gamelist_lacks(tmp_path):
    """Sonic's art was saved before ROMarr knew its release date; the next
    run (art and all) left the gamelist entry dateless, because only games
    missing art were planned."""
    sonic = rom(tmp_path, name="Sonic.iso")
    undated = rom(tmp_path, name="Undated.iso")
    images = sonic.parent / "images"
    images.mkdir()
    for name in ("Sonic", "Undated"):
        (images / f"{name}-thumb.jpg").write_bytes(JPG)
    scrape_media.merge_gamelist(sonic.parent / "gamelist.xml", [
        {"path": "./Sonic.iso", "name": "Sonic the Hedgehog"},
        {"path": "./Undated.iso", "name": "Undated"}])
    identities = {"Sonic": {"title": "Sonic the Hedgehog", "released": "2006-11-14"},
                  "Undated": {"title": "Undated"}}
    rows = [{"path": str(sonic), "title": "Sonic"}, {"path": str(undated), "title": "Undated"}]
    known = lambda row: identities[row["title"]]

    items = scrape_media.plan(rows, "legacy", ("cover",), known=known)

    assert [(i["file"], i["missing"]) for i in items] == [("Sonic.iso", [])]
    fetched = []
    state = scrape_media.run(items, lambda item: identities[item["title"]], style="legacy",
                             kinds=("cover",), fetch=fetched.append, pause=0)
    assert state.state == "done" and fetched == []                  # the art is left alone
    game = ET.parse(sonic.parent / "gamelist.xml").getroot().find("game")
    assert game.findtext("releasedate") == "20061114T000000"
    # Now complete: nothing is planned again, and a field nobody knows never was.
    assert scrape_media.plan(rows, "legacy", ("cover",), known=known) == []
