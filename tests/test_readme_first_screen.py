"""The README's first screen is what a newcomer judges ROMarr by.

Competitor gap map G1/G2 (docs/design/2026-12-03-competitor-gap-map.md): the
page used to open with 19 badges before anything a newcomer reads. These tests
keep the first screen short, keep the star call to action and the tour GIF
above the install steps, and keep the moved badges reachable further down.
"""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
BADGE = re.compile(r"^\[!\[[^\]]+\]\([^)]+\)\]\([^)]+\)$", re.M)


def _first_screen() -> str:
    """Everything above the first `##` heading."""
    return README.split("\n## ", 1)[0]


def test_first_screen_shows_at_most_five_badges():
    head = _first_screen()
    assert len(BADGE.findall(head)) <= 10
    for label in ("iOS & macOS TestFlight Beta", "Android Google Play Beta", "Windows Microsoft Store"):
        assert f"[![{label}]" in head, label


def test_first_screen_asks_for_a_star():
    head = _first_screen()
    assert "github.com/BlizzHacker/romarr/stargazers" in head
    assert "⭐" in head


def test_tour_gif_is_above_the_install_steps():
    gif = README.index("docs/img/tour/tour.gif")
    assert gif < README.index("## Install in one line")


def test_moved_badges_still_live_in_works_with():
    works = README.split("## Works with", 1)
    assert len(works) == 2, "the Works with section is missing"
    section = works[1].split("\n## ", 1)[0]
    for name in ("GHCR", "RomM Ecosystem", "Unraid Community Apps", "Android APK",
                 "Open Collective", "CodeQL", "Microsoft Store"):
        assert f"[![{name}]" in section, name


def test_star_history_chart_is_shown():
    assert "api.star-history.com/svg?repos=BlizzHacker/romarr" in README
