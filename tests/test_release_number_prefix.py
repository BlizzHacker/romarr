"""#744: a leading set-list number before the title must not reject the release."""
from romarr.selection import title_matches


def test_numbered_release_matches():
    assert title_matches("1456 - Pokemon Black Version (Germany).nds", "Pokemon Black Version")
    assert title_matches("0042 - Super Example Quest (Europe)", "Super Example Quest")


def test_number_needs_the_dash_separator():
    assert not title_matches("1456 Pokemon Black Version (Germany).nds", "Pokemon Black Version")


def test_number_in_the_title_itself_still_matches():
    assert title_matches("1942 (USA)", "1942")


def test_number_does_not_shift_roman_numeral_rewrite():
    assert title_matches("0042 - V-Rally 99 (USA).n64", "V-Rally 99")
    assert not title_matches("0042 - V-Rally 99 (USA).n64", "5-Rally 99")


def test_year_titled_game_keeps_raw_reading():
    assert title_matches("1942 - The Battle of Midway (USA)", "1942: The Battle of Midway")


def test_number_prefix_does_not_hide_a_different_sequel():
    assert not title_matches("1456 - Pokemon Black Version 2 (Germany).nds", "Pokemon Black Version")


def test_frozen_numbered_nds_exact_ranking():
    """Numbered and unnumbered real-style titles rank together; wrong games stay out."""
    from romarr.platforms import by_slug
    from romarr.profiles import ReleaseProfile
    from romarr.selection import best_release, score
    from romarr.store import DEFAULT_SETTINGS
    from tests.test_issue_153_scoring import KB, MB, _usenet

    nds = by_slug("nds")
    profile = ReleaseProfile.from_settings(DEFAULT_SETTINGS, nds)
    usa = _usenet("Pokemon Black Version (USA).nds", 256 * MB)
    numbered_usa = _usenet("5585 - Pokemon Black Version (USA).nds", 256 * MB + KB)
    numbered_germany = _usenet("5591 - Pokemon - Schwarze Edition (Germany).nds", 256 * MB)
    wrong_sequel = _usenet("6149 - Pokemon Black Version 2 (USA).nds", 512 * MB)
    wrong_compilation = _usenet("Pokemon Black Version + Pokemon White Version (USA).nds", 512 * MB)
    pool = [wrong_compilation, numbered_germany, wrong_sequel, numbered_usa, usa]
    ranked = sorted(
        [(score(r, "Pokemon Black Version", nds, profile=profile), r) for r in pool],
        key=lambda pair: (-pair[0], pair[1].size),
    )
    accepted = [r for s, r in ranked if s > 0]
    assert accepted == [usa, numbered_usa]
    assert all(s < 0 for s, r in ranked if r in (numbered_germany, wrong_sequel, wrong_compilation))
    assert best_release(pool, "Pokemon Black Version", nds, profile=profile) is usa
