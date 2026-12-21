"""#744: a leading set-list number before the title must not reject the release."""
from romarr.selection import title_matches


def test_numbered_release_matches():
    assert title_matches("1456 - Pokemon Black Version (Germany).nds", "Pokemon Black Version")
    assert title_matches("0042 - Super Example Quest (Europe)", "Super Example Quest")


def test_number_needs_the_dash_separator():
    assert not title_matches("1456 Pokemon Black Version (Germany).nds", "Pokemon Black Version")


def test_number_in_the_title_itself_still_matches():
    assert title_matches("1942 (USA)", "1942")
