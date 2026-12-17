"""Multi-disc games are one library listing, with their discs on the game page."""

import json
import shutil
import subprocess

import pytest

from romarr import ui
from romarr.app import ROMarr
from romarr.disc_sets import group_discs
from romarr.libraries import Game

ROOT = "/roms/xbox360"


def disc(n: int, *, name="Call of Duty Ghosts", folder=ROOT, library="lib", ext=".iso", **kw) -> Game:
    """One disc file of a folder-library game, as the scan publishes it."""
    file_name = f"{name} (Disc {n}){ext}"
    return Game(id=f"{folder}/{file_name}", name=f"{name} (Disc {n})", platform="xbox360",
                file_name=file_name, local_path=f"{folder}/{file_name}",
                library_id=library, extension=ext, **kw)


def service(tmp_path, games) -> ROMarr:
    """A ROMarr whose library cache holds `games`."""
    s = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(tmp_path)})
    s._publish_library(games, "", partial=False)
    return s


def test_discs_of_one_game_group_under_the_first_disc():
    two, one, other = disc(2), disc(1), Game(id="x", name="Portal 2", platform="xbox360")
    groups = group_discs([two, other, one])
    assert [(lead.name, [g.name for g in discs]) for lead, discs in groups] == [
        ("Call of Duty Ghosts (Disc 1)",
         ["Call of Duty Ghosts (Disc 1)", "Call of Duty Ghosts (Disc 2)"]),
        ("Portal 2", ["Portal 2"]),
    ]


def test_discs_stay_apart_when_they_are_not_one_set():
    """Another folder, library or format, or a repeated disc number, is not one set."""
    again = Game(id=f"{ROOT}/Call of Duty Ghosts [Disc 1].iso", name="Call of Duty Ghosts [Disc 1]",
                 platform="xbox360", file_name="Call of Duty Ghosts [Disc 1].iso",
                 local_path=f"{ROOT}/Call of Duty Ghosts [Disc 1].iso", library_id="lib", extension=".iso")
    cases = [
        [disc(1), disc(2, folder="/roms/other")],
        [disc(1), disc(2, library="second")],
        [disc(1), disc(2, ext=".zip")],
        # Two copies of disc 1 make the set ambiguous, so nothing is merged.
        [disc(1), again, disc(2)],
        [disc(1, name="Final Fantasy VII"), disc(2, name="Final Fantasy VIII")],
        # A lone disc is just a game.
        [disc(2)],
    ]
    for games in cases:
        assert all(len(discs) == 1 for _, discs in group_discs(games)), games


def test_library_view_lists_a_multi_disc_game_once(tmp_path):
    s = service(tmp_path, [disc(1, identified_title="Call of Duty: Ghosts"),
                           disc(2, identified_title="Call of Duty: Ghosts"),
                           Game(id="p", name="Portal 2", platform="xbox360")])
    out = s.library_view(platform="xbox360")
    assert out["total"] == 2
    ghosts = next(g for g in out["items"] if g["name"].startswith("Call of Duty"))
    assert ghosts["name"] == "Call of Duty Ghosts (Disc 1)"
    assert ghosts["set_title"] == "Call of Duty Ghosts"
    assert [(d["disc"], d["file_name"]) for d in ghosts["discs"]] == [
        (1, "Call of Duty Ghosts (Disc 1).iso"), (2, "Call of Duty Ghosts (Disc 2).iso")]
    portal = next(g for g in out["items"] if g["name"] == "Portal 2")
    assert "discs" not in portal


def test_game_page_lists_every_disc_and_marks_the_open_one(tmp_path):
    s = service(tmp_path, [disc(1), disc(2)])
    second = f"{ROOT}/Call of Duty Ghosts (Disc 2).iso"
    detail = s.game_detail("xbox360", second, library_id="lib")
    assert [(d["disc"], d["id"], d["current"]) for d in detail["discs"]] == [
        (1, f"{ROOT}/Call of Duty Ghosts (Disc 1).iso", False), (2, second, True)]
    assert detail["set_title"] == "Call of Duty Ghosts"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_game_page_disc_card_renders_each_disc_and_escapes_names():
    """The real `gameDiscsCard` and `gameLabel`, cut from the UI and run under Node."""
    start = ui.JS.index("// A library row's title:")
    end = ui.JS.index("function gameVersionsCard(d){")
    detail = {"platform": "xbox360", "source": "", "library_id": "lib", "discs": [
        {"disc": 1, "id": "/r/a (Disc 1).iso", "name": "a (Disc 1)", "file_name": "<a> (Disc 1).iso",
         "size_bytes": None, "current": True},
        {"disc": 2, "id": "/r/a (Disc 2).iso", "name": "a (Disc 2)", "file_name": "a (Disc 2).iso",
         "size_bytes": None, "current": False}]}
    harness = """\
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmtBytes = n => n + ' B';
const gameHref = (p, id, t, s, l) => '#game/' + p + '/' + encodeURIComponent(id) + '/' + l;
""" + ui.JS[start:end] + """
console.log(JSON.stringify({card: gameDiscsCard(""" + json.dumps(detail) + """), one: gameDiscsCard({discs: []}),
  label: gameLabel({name: 'a (Disc 1)', set_title: 'a'}),
  named: gameLabel({name: 'n', set_title: 'a', identified_title: 'A'})}));
"""
    done = subprocess.run(["node", "-"], input=harness, encoding="utf-8", capture_output=True,
                          timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert "Disc 1" in out["card"] and "Disc 2" in out["card"]
    assert "&lt;a&gt; (Disc 1).iso" in out["card"] and "<a> (Disc" not in out["card"]
    assert out["card"].count("Showing") == 1
    assert "#game/xbox360/%2Fr%2Fa%20(Disc%202).iso/lib" in out["card"]
    assert out["one"] == ""
    assert (out["label"], out["named"]) == ("a", "A")


def test_library_view_counts_the_disc_files_it_folds_in(tmp_path):
    out = service(tmp_path, [disc(1), disc(2), disc(3)]).library_view(platform="xbox360")
    assert (out["total"], out["grouped_discs"], out["grand_total"]) == (1, 2, 3)


def test_a_later_disc_the_user_annotated_keeps_its_own_tile(tmp_path):
    """Status, notes or tags written on disc 2 must not vanish behind disc 1."""
    noted = service(tmp_path / "noted", [disc(1), disc(2)])
    noted.store.set_game_meta("xbox360", "Call of Duty Ghosts (Disc 2)", notes="multiplayer disc")
    out = noted.library_view(platform="xbox360")
    assert [g["name"] for g in out["items"]] == ["Call of Duty Ghosts (Disc 1)", "Call of Duty Ghosts (Disc 2)"]
    assert out["grouped_discs"] == 0 and all("discs" not in g for g in out["items"])

    tagged = service(tmp_path / "tagged", [disc(1), disc(2)])
    second = next(g for g in tagged._library_cache[0] if g.name.endswith("(Disc 2)"))
    tagged.store.update_item_tags([tagged.game_tag_id(second)], add=["online"])
    assert tagged.library_view(platform="xbox360")["total"] == 2

    # The first disc's own notes are the listing's, so the set still folds.
    first = service(tmp_path / "first", [disc(1), disc(2)])
    first.store.set_game_meta("xbox360", "Call of Duty Ghosts (Disc 1)", status="playing")
    assert first.library_view(platform="xbox360")["total"] == 1


def test_titles_that_differ_by_punctuation_are_different_games():
    plus = disc(1, name="A + B")
    plain = disc(2, name="A B")
    assert all(len(discs) == 1 for _, discs in group_discs([plus, plain]))
    # Case and spacing alone do not make another game.
    assert [len(d) for _, d in group_discs([disc(1, name="Watch Dogs"), disc(2, name="watch  dogs")])] == [2]


def test_rows_without_a_local_path_never_group():
    """A library server's rows (RomM, JellyEmu) do not say which folder they are in."""
    remote = [Game(id=str(n), name=f"Game (Disc {n})", platform="psx", library_id="romm",
                   extension=".chd") for n in (1, 2)]
    assert all(len(discs) == 1 for _, discs in group_discs(remote))
