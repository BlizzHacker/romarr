import pytest

from romarr.lists import ListEntry, fetch_entries, parse_list


def games(text):
    return [e.game for e in parse_list(text)]


def test_one_title_per_line():
    assert games("Super Metroid\nChrono Trigger\n") == \
        ["Super Metroid", "Chrono Trigger"]


def test_comments_and_blank_lines_are_skipped():
    text = "# the classics\n\nSuper Metroid  # SNES's finest\n\n"
    assert games(text) == ["Super Metroid"]


def test_ranking_numbers_are_stripped():
    """Top-100 articles arrive numbered; nobody should clean 100 lines by
    hand to use one."""
    text = "1. Super Metroid\n42) Chrono Trigger\n#3 Earthbound\n10 - F-Zero"
    assert games(text) == ["Super Metroid", "Chrono Trigger", "Earthbound",
                           "F-Zero"]


def test_a_tab_names_the_line_platform():
    entries = parse_list("Super Metroid\tsnes\nSonic 2\tgenesis")
    assert entries[0] == ListEntry("Super Metroid", "snes")
    assert entries[1] == ListEntry("Sonic 2", "genesis")


def test_a_dash_subtitle_is_not_mistaken_for_a_platform():
    # " - " both separates platforms and joins subtitles. A right side that
    # does not look like a platform name stays part of the title.
    entries = parse_list("Ecco - The Tides of Time\nZelda - snes")
    assert entries[0].game == "Ecco - The Tides of Time"
    assert entries[0].platform == ""
    assert entries[1] == ListEntry("Zelda", "snes")


def test_duplicates_within_a_list_collapse():
    assert games("Super Metroid\n2. Super Metroid\nsuper metroid") == \
        ["Super Metroid"]


def test_paste_lists_read_their_stored_content():
    entries = fetch_entries({"type": "paste", "content": "Super Metroid"})
    assert entries == [ListEntry("Super Metroid")]


def test_url_lists_fetch_and_a_failure_raises():
    """An expired URL must not look like an empty list -- empty looks like
    success."""

    class FakeResponse:
        text = "1. Doom\n2. Quake"

        def raise_for_status(self):
            pass

    class FakeSession:
        def get(self, url, timeout):
            assert url == "https://example.org/list.txt"
            return FakeResponse()

    entries = fetch_entries({"type": "url", "url": "https://example.org/list.txt"},
                            session=FakeSession())
    assert [e.game for e in entries] == ["Doom", "Quake"]

    class AngrySession:
        def get(self, url, timeout):
            raise OSError("expired")

    with pytest.raises(OSError):
        fetch_entries({"type": "url", "url": "https://example.org/x"},
                      session=AngrySession())


def test_a_urlless_url_list_is_empty_not_an_error():
    assert fetch_entries({"type": "url", "url": ""}) == []


def test_an_unknown_type_is_refused():
    with pytest.raises(ValueError):
        fetch_entries({"type": "trakt"})


def test_csv_wishlist_and_library_exports_parse_cleanly():
    csv_text = (
        "Title,Platform,Steam_AppID\n"
        '"Hades®",PC,1145360\n'
        '"Legend of Zelda, The - A Link to the Past",snes,\n'
        '"Hades",PC,1145360\n'
    )
    entries = parse_list(csv_text)
    assert len(entries) == 2
    assert entries[0] == ListEntry(game="Hades", platform="PC", store_id="1145360")
    assert entries[1] == ListEntry(game="Legend of Zelda, The - A Link to the Past", platform="snes", store_id="")

    # Quoted multi-line notes containing '#' must not strip closing quotes and swallow subsequent rows.
    multiline_csv = 'Title,Notes\nDoom,"first line\n#backlog"\nQuake,keep\n'
    assert [e.game for e in parse_list(multiline_csv)] == ["Doom", "Quake"]

    # CR-only line endings parse cleanly without csv.Error.
    cr_csv = "Title,Platform\rDoom,PC\rQuake,PC\r"
    assert [e.game for e in parse_list(cr_csv)] == ["Doom", "Quake"]


def test_comma_in_plain_title_is_not_treated_as_csv():
    entries = parse_list("Legend of Zelda, The\nChrono Trigger\n")
    assert [e.game for e in entries] == ["Legend of Zelda, The", "Chrono Trigger"]
    # Even when the first comma segment matches a title-column alias like "Game",
    # without a recognized second export header column it stays plain text.
    entries2 = parse_list("Game, Net & Match!\nQuake\n")
    assert [e.game for e in entries2] == ["Game, Net & Match!", "Quake"]


def test_gog_wishlist_is_excluded_from_owned_provider_and_preserves_legacy_sync():
    from romarr.app import ROMarr
    from romarr.lists import owned_provider

    assert owned_provider({"type": "gog", "gog_username": "alice"}) == "gog"
    assert owned_provider({"type": "gog", "gog_username": "alice", "gog_source": "owned"}) == "gog"
    assert owned_provider({"type": "gog", "gog_username": "alice", "gog_source": "wishlist"}) == ""

    # Editing a legacy GOG list's name (where stored had no gog_source and form submits "owned")
    # must preserve owned_snapshot / last_sync.
    stored = {"type": "gog", "gog_username": "alice", "owned_snapshot": [{"name": "Doom"}], "last_sync": "2026-12-01"}
    edited = {"type": "gog", "gog_username": "alice", "gog_source": "owned", "name": "My GOG"}
    ROMarr._restore_list_sync_fields(edited, stored)
    assert edited.get("owned_snapshot") == [{"name": "Doom"}]

    # Switching from owned to wishlist invalidates owned_snapshot.
    switched = {"type": "gog", "gog_username": "alice", "gog_source": "wishlist", "name": "My GOG"}
    ROMarr._restore_list_sync_fields(switched, stored)
    assert "owned_snapshot" not in switched


def test_gog_public_wishlist_by_username_and_numeric_id():
    seen_urls = []

    class FakeResponse:
        def __init__(self, *, text="", payload=None, status_code=200):
            self.text = text
            self._payload = payload or {}
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self):
            return self._payload

    class FakeSession:
        def get(self, url, timeout=30, allow_redirects=True):
            seen_urls.append(url)
            if url == "https://www.gog.com/u/alice/wishlist":
                return FakeResponse(text='<script>window.gogData={"profileUserId":"48628349971017"};</script>')
            if "public_wishlist/48628349971017/search" in url:
                return FakeResponse(payload={
                    "totalPages": 1,
                    "products": [
                        {"id": 1207658924, "title": "Heroes of Might and Magic® 3"},
                        {"id": 1435828767, "title": "Baldur's Gate 3"},
                    ],
                })
            return FakeResponse(status_code=404)

    entries = fetch_entries(
        {"type": "gog", "gog_username": "https://www.gog.com/u/alice/wishlist", "gog_source": "wishlist"},
        session=FakeSession(),
    )
    assert [e.game for e in entries] == ["Heroes of Might and Magic 3", "Baldur's Gate 3"]
    assert entries[0].store_id == "gog:1207658924"
    assert any("public_wishlist/48628349971017/search" in u for u in seen_urls)

    # Numeric user ID skips HTML page lookup
    seen_urls.clear()
    direct = fetch_entries(
        {"type": "gog", "gog_username": "48628349971017", "gog_source": "wishlist"},
        session=FakeSession(),
    )
    assert len(direct) == 2
    assert len(seen_urls) == 1

    # Untrusted URL host is refused (SSRF defense)
    with pytest.raises(ValueError):
        fetch_entries(
            {"type": "gog", "gog_username": "https://evil.example/u/alice/wishlist", "gog_source": "wishlist"},
            session=FakeSession(),
        )
