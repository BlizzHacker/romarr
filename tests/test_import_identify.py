"""Issue #247: a verified import is identified by its hashes, in the background."""
from __future__ import annotations

from types import SimpleNamespace

from romarr.app import ROMarr
from romarr.metadata import GameInfo, Metadata


class NowPool:
    """Runs submitted work immediately, so the test sees the outcome."""

    def submit(self, fn):
        fn()


class FakeMetadata:
    def __init__(self, info=None, boom=False, can=True):
        self.info, self.boom, self.can, self.calls = info, boom, can, []

    def can_identify(self):
        return self.can

    def identify(self, *, verification=None, filename="", platform=""):
        self.calls.append((verification, platform))
        if self.boom:
            raise RuntimeError("provider down")
        return self.info


def svc(tmp_path):
    s = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json")})
    s._identify_pool = NowPool()
    return s


def verified(status="verified"):
    rom = SimpleNamespace(name="Super Metroid (USA).sfc", crc="d63ed5f8",
                          md5="21f3e98df4780ee1c667b84e57d88675",
                          sha1="da957f0d63d14cb441d215462904c4fa8519c613")
    return SimpleNamespace(status=status, game="Super Metroid (Japan, USA)", rom=rom)


def test_a_verified_import_is_identified_and_kept(tmp_path):
    s = svc(tmp_path)
    s.metadata = FakeMetadata(GameInfo(title="Super Metroid", summary="Samus", source="screenscraper",
                                       matched_by="dat", cover_url="https://x/c.png"))
    s._identify_after_import(verified(), "snes", "Super Metroid (USA)")
    assert s.metadata.calls and s.metadata.calls[0][1] == "snes"
    assert s.metadata.calls[0][0].rom.sha1.startswith("da957f0d")   # the hashes reach the provider
    identity = s.store.game_meta("snes", "Super Metroid (USA)")["identity"]
    assert identity["title"] == "Super Metroid" and identity["source"] == "screenscraper"
    assert identity["identified_at"]


def test_unverified_or_unidentifiable_imports_ask_nobody(tmp_path):
    s = svc(tmp_path)
    s.metadata = FakeMetadata(GameInfo(title="x"))
    s._identify_after_import(verified("unknown"), "snes", "Game")
    s._identify_after_import(verified(), "snes", "")
    assert s.metadata.calls == []
    s.metadata = FakeMetadata(GameInfo(title="x"), can=False)
    s._identify_after_import(verified(), "snes", "Game")
    assert s.metadata.calls == []


def test_a_failing_provider_never_breaks_the_import(tmp_path):
    s = svc(tmp_path)
    s.metadata = FakeMetadata(boom=True)
    s._identify_after_import(verified(), "snes", "Game")          # must not raise
    assert "identity" not in s.store.game_meta("snes", "Game")
    s.metadata = FakeMetadata(GameInfo())                         # not found: nothing stored
    s._identify_after_import(verified(), "snes", "Game")
    assert s.store.game_meta("snes", "Game") == {}


def test_rating_a_game_keeps_its_identity(tmp_path):
    s = svc(tmp_path)
    s.store.set_game_identity("snes", "Game", {"title": "Game", "rating": 9.1})
    s.store.set_game_meta("snes", "Game", rating=7)
    row = s.store.game_meta("snes", "Game")
    assert row["rating"] == 7 and row["identity"]["rating"] == 9.1
    s.store.set_game_meta("snes", "Game", rating=0)
    assert s.store.game_meta("snes", "Game")["identity"]["title"] == "Game"


def test_can_identify_ignores_artwork_only_providers():
    m = Metadata.__new__(Metadata)
    m._enabled = lambda: [({}, {"artwork": True})]
    assert m.can_identify() is False
    m._enabled = lambda: [({}, {"artwork": True}), ({}, {})]
    assert m.can_identify() is True


# --- a requested import is named from the request, not the release ----------

class TitleMetadata:
    """A provider that knows some titles and answers nothing else."""

    def __init__(self, known):
        self.known, self.asked = known, []

    def can_identify(self):
        return True

    def identify(self, *, verification=None, filename="", platform=""):
        self.asked.append(filename)
        title = self.known.get(filename)
        return GameInfo(title=title, cover_url=f"https://img.test/{title}.jpg") if title else GameInfo()


def test_an_unverified_request_is_looked_up_by_its_requested_title(tmp_path, monkeypatch):
    """Xbox 360 GoD folders never verify: name them from what was asked for,
    which `Metadata.identify` retries without the edition tag a catalogue
    leaves off. The folder's own name is never searched."""
    from romarr.metadata import PROVIDERS

    asked = []

    def lookup(cfg, term):
        asked.append(term)
        return GameInfo(title=term, source="Fake") if term == "Resident Evil 0" else GameInfo()

    monkeypatch.setitem(PROVIDERS, "fake", {"label": "Fake", "lookup": lookup,
                                            "fields": (), "help": ""})
    s = svc(tmp_path)
    s.metadata = Metadata([{"type": "fake"}])
    folder = tmp_path / "xbox360" / "Resident Evil Zero HD Remaster"
    folder.mkdir(parents=True)

    s._identify_after_import(verified("unknown"), "xbox360", "Resident Evil 0 HD Remaster",
                             folder, requested="Resident Evil 0 HD Remaster")

    assert asked == ["Resident Evil 0 HD Remaster", "Resident Evil 0"]
    for name in ("Resident Evil 0 HD Remaster", "Resident Evil Zero HD Remaster"):
        assert s.store.game_meta("xbox360", name)["identity"]["title"] == "Resident Evil 0"


class DatedMetadata:
    """A provider that finds every title with one platform's release date."""

    def __init__(self, title, released="2010-08-04"):
        self.title, self.released, self.asked = title, released, []

    def can_identify(self):
        return True

    def identify(self, *, verification=None, filename="", platform=""):
        self.asked.append(filename)
        return GameInfo(title=self.title, released=self.released, genres=["Action"],
                        cover_url="https://img.test/other.jpg", source="IGDB")


CASTLEVANIA = {"title": "Castlevania: Harmony of Despair", "source": "IGDB",
               "cover_url": "https://images.igdb.com/igdb/image/upload/t_cover_big/co1.jpg",
               "released": "2011-01-01", "genres": ["Platform"], "rating": 3.9}


def test_a_catalogue_pick_looks_up_only_its_platform_date(tmp_path):
    """A catalogue's date is the game's first release anywhere (CodeRabbit on
    #706) and its artwork is the browser's, so neither is kept; one lookup
    supplies both, and nothing the catalogue already said is replaced."""
    s = svc(tmp_path)
    s.metadata = DatedMetadata("Castlevania: Harmony of Despair")
    s.add_wanted("Castlevania: Harmony of Despair", "xbox360", monitored=False,
                 identity=CASTLEVANIA)
    assert "released" not in s.store.game_meta(
        "xbox360", "Castlevania: Harmony of Despair")["identity"]
    folder = tmp_path / "xbox360" / "Castlevania HD"
    folder.mkdir(parents=True)

    s._identify_after_import(verified("unknown"), "xbox360", "Castlevania: Harmony of Despair",
                             folder, requested="Castlevania: Harmony of Despair")

    assert s.metadata.asked == ["Castlevania: Harmony of Despair.dir"]
    listed = s.store.game_meta("xbox360", "Castlevania HD")["identity"]
    assert listed["released"] == "2010-08-04"
    assert listed["genres"] == ["Platform"] and listed["matched_by"] == "catalog"
    # Artwork is the server's own lookup's, never the browser's (#706 review).
    assert listed["cover_url"] == "https://img.test/other.jpg"


def test_a_lookup_that_finds_another_game_adds_nothing(tmp_path):
    s = svc(tmp_path)
    s.metadata = DatedMetadata("Castlevania: Lords of Shadow")
    s.add_wanted("Castlevania: Harmony of Despair", "xbox360", monitored=False,
                 identity=CASTLEVANIA)
    folder = tmp_path / "xbox360" / "Castlevania HD"
    folder.mkdir(parents=True)
    s._identify_after_import(verified("unknown"), "xbox360", "Castlevania: Harmony of Despair",
                             folder, requested="Castlevania: Harmony of Despair")
    listed = s.store.game_meta("xbox360", "Castlevania HD")["identity"]
    assert listed["title"] == "Castlevania: Harmony of Despair"
    assert "released" not in listed and listed["genres"] == ["Platform"]
    assert "cover_url" not in listed


def test_a_dotted_request_is_searched_whole(tmp_path, monkeypatch):
    """`Watch.Dogs` must not be searched as `Watch` with a `.Dogs` extension."""
    from romarr.metadata import PROVIDERS

    asked = []
    monkeypatch.setitem(PROVIDERS, "fake", {
        "label": "Fake", "fields": (), "help": "",
        "lookup": lambda cfg, term: asked.append(term) or GameInfo(title=term, source="Fake")})
    s = svc(tmp_path)
    s.metadata = Metadata([{"type": "fake"}])
    s._identify_after_import(verified("unknown"), "xbox360", "Watch.Dogs",
                             tmp_path / "Watch.Dogs", requested="Watch.Dogs")
    assert asked == ["Watch Dogs"]


def test_a_collection_is_not_named_after_its_request():
    from romarr.app import _requested_for

    single = SimpleNamespace(game="God of War", import_intent={"mode": "single"})
    collection = SimpleNamespace(game="God of War", import_intent={"mode": "collection"})
    assert _requested_for(single) == "God of War"  # discs of one game
    assert _requested_for(collection) == ""        # even if only one game imports
    assert _requested_for(SimpleNamespace(game="X", import_intent={})) == "X"
    assert _requested_for(None) == ""


def test_a_manual_unverified_import_is_still_left_alone(tmp_path):
    s = svc(tmp_path)
    s.metadata = TitleMetadata({"Game": "Game"})
    s._identify_after_import(verified("unknown"), "snes", "Game")
    assert s.metadata.asked == []


def test_a_catalogue_identity_is_cleaned_before_it_is_kept(tmp_path):
    s = svc(tmp_path)
    s.add_wanted("Halo 3", "xbox360", monitored=False, identity={
        "title": "Halo 3", "cover_url": "https://x.test/a.jpg') ; background:url('https://evil",
        "released": "soon", "genres": ["Shooter", 5, "x" * 500], "rating": True,
        "summary": "s" * 9000, "password": "hunter2"})
    kept = s.store.game_meta("xbox360", "Halo 3")["identity"]
    assert "cover_url" not in kept and "released" not in kept and "rating" not in kept
    assert "password" not in kept
    assert kept["genres"] == ["Shooter", "x" * 60] and len(kept["summary"]) == 4000
    s.add_wanted("Halo 4", "xbox360", monitored=False, identity={"summary": "no title"})
    assert s.store.game_meta("xbox360", "Halo 4") == {}


def test_only_a_trailing_edition_tag_is_dropped():
    from romarr.metadata import without_edition

    assert without_edition("Resident Evil 0 HD Remaster") == "Resident Evil 0"
    assert without_edition("Fallout 3 - Game of the Year Edition") == "Fallout 3"
    assert without_edition("Batman: Arkham City GOTY") == "Batman: Arkham City"
    # Part of the name, not an edition; and nothing to drop.
    assert without_edition("Castlevania HD") == ""
    assert without_edition("Remastered") == ""
    assert without_edition("Halo 3") == ""


# --- the library shelf gets year and genres from stored identities ---------

class _EndRefresh(Exception):
    pass


def _refresh(service):
    """Run one real background refresh cycle and return the published shelf."""
    published = []

    def publish(shelf, error, *, partial):
        published.append(list(shelf))
        service._library_cache = (list(shelf), 1, error)

    def wait(seconds):
        raise _EndRefresh()

    service._publish_library = publish
    service._wait = wait
    try:
        service._refresh_counts()
    except _EndRefresh:
        pass
    return published[-1]


def test_folder_games_get_year_and_genres_from_their_identity(tmp_path):
    library = tmp_path / "roms"
    (library / "xbox360" / "Castlevania HD").mkdir(parents=True)
    header = bytearray(0x348)
    header[:4] = b"LIVE"
    header[0x344:0x348] = (0x000D0000).to_bytes(4, "big")  # Xbox Live Arcade
    (library / "xbox360" / "Castlevania HD" / ("6" * 40)).write_bytes(header)
    (library / "snes").mkdir()
    (library / "snes" / "Chrono Trigger (USA).sfc").write_bytes(b"rom")
    from romarr.libraries import FolderConfig, FolderLibrary

    s = svc(tmp_path)
    s.game_libraries = [({"name": "Shelf"}, FolderLibrary(FolderConfig(root=str(library))))]
    s._library_cache = (None, 0, "")
    s._library_scan = {}
    s.store.set_game_identity("xbox360", "Castlevania HD", {
        "title": "Castlevania: Harmony of Despair", "released": "2010-08-04",
        "genres": ["Platform", "Adventure"]})

    shelf = {g.name: g for g in _refresh(s)}

    cv = shelf["Castlevania HD"]
    assert (cv.year, cv.released, cv.genres) == (2010, "2010-08-04", ("Platform", "Adventure"))
    assert cv.folder.endswith("Castlevania HD")          # the folder is not renamed
    ct = shelf["Chrono Trigger (USA)"]
    assert (ct.year, ct.genres) == (0, ())


def test_a_file_named_game_keeps_its_annotation_key_after_identification(tmp_path):
    """The provider fills date and genre without rewriting the shelf name."""
    from romarr.libraries import Game

    s = svc(tmp_path)
    s.store.set_game_identity("xbox360", "complex-rabbids.invasion", {
        "title": "Rabbids Invasion", "released": "2014-11-04", "genres": ["Simulator"]})
    raw = Game("1", "complex-rabbids.invasion", platform_slug="xbox360",
               file_name="complex-rabbids.invasion.iso", local_path="/x/complex-rabbids.invasion.iso")

    [got] = s._with_identities([raw])

    assert (got.name, got.year, got.genres) == ("complex-rabbids.invasion", 2014, ("Simulator",))
    assert got.identified_title == "Rabbids Invasion"
    assert got.file_name == "complex-rabbids.invasion.iso"
    # Idempotent: the next refresh starts from the file name again.
    assert s._with_identities([raw]) == [got]


def test_a_library_servers_own_name_is_kept(tmp_path):
    from romarr.libraries import Game

    s = svc(tmp_path)
    s.store.set_game_identity("snes", "Chrono Trigger", {"title": "Chrono Trigger (Wrong)"})
    romm = Game("1", "Chrono Trigger", platform_slug="snes", file_name="ct_usa.sfc")
    assert s._with_identities([romm])[0].name == "Chrono Trigger"


def test_a_library_servers_own_metadata_is_never_replaced(tmp_path):
    from romarr.libraries import Game

    s = svc(tmp_path)
    s.store.set_game_identity("snes", "Chrono Trigger", {
        "title": "Chrono Trigger", "released": "1999-01-01", "genres": ["Wrong"]})
    own = Game("1", "Chrono Trigger", platform_slug="snes", year=1995, genres=("RPG",))
    half = Game("2", "Chrono Trigger", platform_slug="snes", year=1995)
    cloud = Game("3", "Chrono Trigger", platform_slug="snes", origin="cloud",
                 provenance="archive")

    got = s._with_identities([own, half, cloud])

    assert got[0] == own and got[2] == cloud
    assert (got[1].year, got[1].genres) == (1995, ("Wrong",))


def test_late_annotation_remains_available_under_the_enriched_shelf_name(tmp_path):
    from romarr.libraries import Game

    s = svc(tmp_path)
    old, canonical = "halo3", "Halo 3"
    s.store.set_game_identity("xbox360", old, {"title": canonical, "released": "2007-09-25"})
    s.store.set_game_meta("xbox360", canonical, notes="Independent canonical record")
    raw = Game("1", old, platform_slug="xbox360", file_name="halo3.iso")

    # Simulate a note written after enrichment computed the next shelf.
    [next_row] = s._with_identities([raw])
    s.store.set_game_meta("xbox360", old, notes="Saved while scanning")

    assert next_row.released == "2007-09-25"
    assert next_row.name == old and next_row.identified_title == canonical
    assert s.store.game_meta("xbox360", next_row.name)["notes"] == "Saved while scanning"
    assert s.store.game_meta("xbox360", canonical)["notes"] == "Independent canonical record"
    assert s._stored_identity("xbox360", old)["title"] == canonical


def test_identification_marks_next_complete_scan_without_republishing_cached_shelf(tmp_path):
    from romarr.libraries import Game

    s = svc(tmp_path)
    s.metadata = DatedMetadata("Halo 3", "2007-09-25")
    raw = Game("1", "download", platform_slug="xbox360",
               folder=str(tmp_path / "Halo 3"), file_name="default.xex")
    s._publish_library([raw], "", partial=False)
    before = s._library_cache
    s._library_force = False
    s._identify_after_import(verified("unknown"), "xbox360", "Halo 3",
                             tmp_path / "Halo 3", requested="Halo 3")
    assert s._library_force
    assert s._library_cache is before
    assert s._with_identities([raw])[0].released == "2007-09-25"


def test_discover_identity_rating_uses_ten_point_scale():
    from romarr.app import _catalog_identity
    assert _catalog_identity({"title": "Example", "rating": 4})["rating"] == 8


def test_catalogue_fills_missing_identity_fields_without_replacing_verified_fields(tmp_path):
    from romarr.store import Store
    store = Store(tmp_path / "catalogue-state.json")
    verified = {"title": "Example", "released": "2000-01-01", "cover_url": "https://art.example/a.png",
                "rating": 9, "matched_by": "hash"}
    store.set_game_identity("snes", "Example", verified)
    store.set_game_identity("snes", "Example", {"title": "Catalogue", "rating": 8,
                                                "genres": ["Puzzle"], "matched_by": "catalog"},
                            fill_only=True)
    assert store.game_meta("snes", "Example")["identity"] == dict(verified, genres=["Puzzle"])


def test_folder_game_never_uses_generic_launch_stem_for_identity(tmp_path):
    from romarr.libraries import Game
    s = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    s.store.set_game_identity("xbox360", "default", {"title": "Other game"})
    game = Game("sample", "Example", "xbox360", file_name="default.xex", folder=str(tmp_path / "Example"))
    assert s._with_identities([game]) == [game]
    s.close()


def test_identity_fill_keeps_annotated_shelf_name_and_canonical_metadata(tmp_path):
    from romarr.libraries import Game
    s = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    old, title = "example-old-name", "Example Canonical"
    s.store.set_game_meta("snes", old, status="shelved", rating=7, notes="Keep my note")
    s.store.set_game_meta("snes", title, rating=9)
    s.store.set_game_identity("snes", old, {"title": title, "released": "2000-01-01",
                                            "genres": ["Puzzle"]})
    game = Game("example", old, "snes", file_name=f"{old}.sfc")
    [enriched] = s._with_identities([game])
    assert enriched.name == old
    assert enriched.released == "2000-01-01"
    assert enriched.genres == ("Puzzle",)
    assert s.store.game_meta("snes", enriched.name)["notes"] == "Keep my note"
    assert s.store.game_meta("snes", title)["rating"] == 9
    s.close()


def test_a_refresh_applies_identities_saved_while_it_ran(tmp_path):
    """The completed scan enriches its rows, without changing annotation keys."""
    from romarr.libraries import Game

    s = svc(tmp_path)
    s._library_cache = (None, 0, "")
    raw = Game("1", "fifa14", platform_slug="xbox360", file_name="fifa14.iso",
               local_path="/x/fifa14.iso")
    s.store.set_game_identity("xbox360", "fifa14", {"title": "FIFA 14", "released": "2013-09-24"})
    s._publish_if_current(getattr(s, "_library_generation", 0), s._with_identities([raw]), "",
                          partial=False)
    [row] = s._library_cache[0]
    assert (row.name, row.identified_title, row.year) == ("fifa14", "FIFA 14", 2013)


def test_request_identity_does_not_keep_fields_under_other_provider_credit(tmp_path):
    title = "Example"
    s = svc(tmp_path)
    s.metadata = FakeMetadata(GameInfo(title=title, summary="MobyGames summary",
                                      released="2005-01-01", source="MobyGames",
                                      source_url="https://www.mobygames.com/game/1/example/"))
    s.add_wanted(title, "snes", monitored=False,
                 identity={"title": title, "rating": 4, "source": "RAWG"})
    destination = tmp_path / "Example (USA).sfc"
    s._identify_after_import(verified("unknown"), "snes", title, destination,
                             requested=title)
    identity = s.store.game_meta("snes", "Example (USA)")["identity"]
    assert identity["source"] == "RAWG"
    assert not any(identity.get(field) for field in ("summary", "released", "source_url"))


def test_discover_and_wanted_use_identified_title_only_for_owned_check(tmp_path, monkeypatch):
    from romarr.libraries import Game

    s = svc(tmp_path)
    title = "Rabbids Invasion"
    g = Game("one", "complex-rabbids.invasion", platform_slug="xbox360", identified_title=title)
    cloud = Game("two", "remote-only", platform_slug="xbox360", origin="cloud",
                 identified_title="Remote Game")
    s._library_cache = ([g, cloud], 1, "")
    monkeypatch.setattr("romarr.app.metadata_browse_platform", lambda *a, **kw: {
        "items": [{"title": title}, {"title": "Remote Game"}]
    })

    [owned, remote] = s.discover_platform("xbox360")["items"]
    assert owned["owned"] and not remote["owned"]
    assert s.add_wanted(title, "xbox360")["state"] == "library"
    assert not s.store.wanted
    assert s._game_state(g.name, "xbox360") == "library"
    assert s._game_state(title, "xbox360") == ""
