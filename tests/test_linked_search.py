"""Searching titles in libraries you can already reach."""

from __future__ import annotations

import pytest

from romarr.linked_search import THRESHOLD, score, search, tokens


@pytest.mark.parametrize("query,title", [
    ("final fantasy 7", "Final Fantasy VII (USA)"),
    ("Final Fantasy VII", "final fantasy 7 [!]"),
    ("pokemon red", "Pokémon Red Version (USA, Europe)"),
    ("zelda", "The Legend of Zelda"),
    ("super mario bros", "Super Mario Bros. 3"),
    ("phantasy star iv", "Phantasy Star IV - The End of the Millennium (USA)"),
    ("metroid prim", "Metroid Prime (USA)"),
    ("sonic & knuckles", "Sonic and Knuckles (World)"),
    ("castlevania symphony of the nite", "Castlevania - Symphony of the Night (USA)"),
])
def test_how_people_type_a_title_still_finds_it(query, title):
    assert score(query, title) >= THRESHOLD


@pytest.mark.parametrize("query,title", [
    ("super mario bros 3", "Super Mario Bros. 2 (USA)"),
    ("final fantasy 8", "Final Fantasy VII (USA)"),
    ("street fighter ii", "Street Fighter III (Japan)"),
    ("doom", "Quake"),
    ("", "Anything"),
])
def test_a_different_game_or_sequel_is_not_a_match(query, title):
    assert score(query, title) < THRESHOLD


def test_the_exact_title_ranks_above_a_longer_one():
    rows = [{"title": "Metroid Prime 2 - Echoes"}, {"title": "Metroid Prime (USA)"},
            {"title": "Metroid Prime Hunters"}]
    found = [row["title"] for _, row in search(rows, "metroid prime")]
    assert found[0] == "Metroid Prime (USA)"
    assert "Metroid Prime 2 - Echoes" in found


def test_a_letter_that_looks_like_a_numeral_stays_a_letter():
    assert tokens("Mega Man X") == ["mega", "man", "x"]


def test_search_keeps_to_the_platform_asked_for():
    rows = [{"title": "Tetris", "platform": "gb"}, {"title": "Tetris", "platform": "nes"}]
    found = search(rows, "tetris", platform="nes", platform_of=lambda r: r["platform"])
    assert [row["platform"] for _, row in found] == ["nes"]
