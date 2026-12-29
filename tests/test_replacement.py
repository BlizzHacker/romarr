"""A verified replacement retires exactly the file it supersedes, and nothing else."""

import os
from pathlib import Path

import pytest

from romarr.replacement import Retired, replacement_target, retire


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "library"
    (root / "snes").mkdir(parents=True)
    old = root / "snes" / "Alien 3 (USA) (Rev 1).zip"
    old.write_bytes(b"rev 1")
    new = root / "snes" / "Alien 3 (USA).sfc"
    new.write_bytes(b"supported")
    outside = tmp_path / "elsewhere.zip"
    outside.write_bytes(b"not in the library")
    return root, old, new, outside


def test_a_file_inside_a_library_root_can_be_replaced(library):
    root, old, _, _ = library
    assert replacement_target(str(old), [root]) == old.resolve()


@pytest.mark.parametrize("case", ["outside", "directory", "missing", "relative", "dotdot", "root", "symlink"])
def test_only_a_real_file_inside_a_root_can_be_replaced(library, case):
    root, old, _, outside = library
    link = root / "snes" / "link.zip"
    link.symlink_to(outside)
    value = {
        "outside": str(outside),
        "directory": str(root / "snes"),
        "missing": str(root / "snes" / "gone.zip"),
        "relative": "snes/Alien 3 (USA) (Rev 1).zip",
        "dotdot": str(root / "snes" / ".." / ".." / "elsewhere.zip"),
        "root": str(root),
        "symlink": str(link),
    }[case]
    with pytest.raises(ValueError):
        replacement_target(value, [root])


def test_retire_deletes_the_old_file_and_keeps_the_new_one(library):
    root, old, new, _ = library
    result = retire(old, [new], [root])
    assert isinstance(result, Retired) and result.ok is True and result.path == str(old)
    assert not old.exists() and new.read_bytes() == b"supported"


def test_retire_never_deletes_a_file_it_just_imported(library):
    root, old, new, _ = library
    result = retire(new, [new], [root])
    assert result.ok is False and new.exists(), "the replacement is the old path"
    same = root / "snes" / "." / new.name
    assert retire(same, [new], [root]).ok is False and new.exists(), "same file through another spelling"


def test_retire_refuses_a_file_swapped_for_a_symlink(library):
    root, old, new, outside = library
    old.unlink()
    old.symlink_to(outside)
    result = retire(old, [new], [root])
    assert result.ok is False
    assert outside.read_bytes() == b"not in the library" and old.is_symlink(), "neither the link nor its target is touched"


@pytest.mark.skipif(not {os.open, os.unlink} <= os.supports_dir_fd, reason="needs dir_fd support")
def test_retire_refuses_a_parent_swapped_for_a_symlink_after_the_check(library, tmp_path, monkeypatch):
    """The platform folder becomes a link out of the library between validation and deletion."""
    from romarr import replacement
    root, old, new, _ = library
    away = tmp_path / "away"
    away.mkdir()
    victim = away / old.name
    victim.write_bytes(b"outside the library")
    real = replacement._same_file

    def swap(one, other):
        if (root / "snes").is_dir() and not (root / "snes").is_symlink():
            (root / "snes").rename(root / "snes.moved")
            (root / "snes").symlink_to(away, target_is_directory=True)
        return real(one, other)

    monkeypatch.setattr(replacement, "_same_file", swap)
    result = retire(old, [new], [root])
    assert result.ok is False, result
    assert victim.read_bytes() == b"outside the library", "nothing outside the root is deleted"


def test_retire_refuses_the_imported_file_swapped_in_after_the_check(library, monkeypatch):
    """The old name becomes a hardlink to the new file between the first check and the delete."""
    from romarr import replacement
    root, old, new, _ = library
    real = replacement._same_file

    def swap(one, other):
        answer = real(one, other)
        if not os.path.samefile(old, new):
            old.unlink()
            os.link(new, old)
        return answer

    monkeypatch.setattr(replacement, "_same_file", swap)
    result = retire(old, [new], [root])
    assert result.ok is False, result
    assert old.exists() and new.read_bytes() == b"supported"


def test_retire_reports_a_library_root_that_moved(tmp_path, monkeypatch):
    """A root given as a symlink is re-pointed after validation: a failure, never an exception."""
    from romarr import replacement
    first, second = tmp_path / "first", tmp_path / "second"
    for folder in (first, second):
        (folder / "snes").mkdir(parents=True)
    old, new = first / "snes" / "Old.sfc", first / "snes" / "New.sfc"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    link = tmp_path / "library"
    link.symlink_to(first, target_is_directory=True)
    real = replacement._same_file

    def repoint(one, other):
        if link.resolve() == first:
            link.unlink()
            link.symlink_to(second, target_is_directory=True)
        return real(one, other)

    monkeypatch.setattr(replacement, "_same_file", repoint)
    result = retire(link / "snes" / "Old.sfc", [new], [link])
    assert result.ok is False and "root" in result.detail, result
    assert old.read_bytes() == b"old"


@pytest.mark.skipif(not hasattr(os, "O_PATH") or os.geteuid() == 0, reason="needs O_PATH and a non-root user")
def test_retire_needs_only_search_permission_above_the_file(library):
    """A library root that can be entered but not listed still lets the replaced file go."""
    root, old, new, _ = library
    root.chmod(0o311)
    try:
        assert retire(old, [new], [root]).ok is True
    finally:
        root.chmod(0o755)
    assert not old.exists() and new.exists()


def test_retire_refuses_paths_outside_the_roots_and_directories(library):
    root, _, new, outside = library
    assert retire(outside, [new], [root]).ok is False and outside.exists()
    assert retire(root / "snes", [new], [root]).ok is False and (root / "snes").is_dir()


def test_retire_is_safe_to_repeat(library):
    root, old, new, _ = library
    assert retire(old, [new], [root]).ok is True
    again = retire(old, [new], [root])
    assert again.ok is False and isinstance(again.detail, str) and again.detail
    assert new.exists()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_retire_reports_a_delete_it_could_not_do(library):
    root, old, new, _ = library
    folder = old.parent
    folder.chmod(0o555)
    try:
        result = retire(old, [new], [root])
    finally:
        folder.chmod(0o755)
    assert result.ok is False and old.exists() and result.detail


from types import SimpleNamespace

from romarr.replacement import prefer_releases, release_key


@pytest.mark.parametrize("name", ["Alien 3 (USA) (Rev 1).zip", "Alien 3 (USA) (Rev 1).sfc",
                                  "Alien.3.USA.Rev.1", "alien 3 (usa) (rev 1).sfc.zip", "Alien 3 [USA] [Rev 1]"])
def test_release_key_ignores_suffix_case_and_punctuation(name):
    assert release_key(name) == "alien 3 usa rev 1"


def test_release_key_keeps_words_that_only_look_like_a_suffix():
    assert release_key("Alien.3.USA") == "alien 3 usa", "USA is not a file suffix"
    assert release_key("Game.v1.1") == "game v1 1"


def _rel(*titles):
    return [SimpleNamespace(title=t) for t in titles]


def test_the_file_being_replaced_is_never_a_candidate():
    rows = _rel("Alien 3 (USA) (Rev 1).zip", "Alien 3 (Europe).zip", "Alien.3.USA.Rev.1")
    named, kept = prefer_releases(rows, replaced="/romm/library/roms/snes/Alien 3 (USA) (Rev 1).zip", names=[])
    assert [r.title for r in kept] == ["Alien 3 (Europe).zip"], "both spellings of Rev 1 are dropped"
    assert named == []


def test_releases_named_like_a_wanted_release_come_first():
    rows = _rel("Alien 3 (USA) (Rev 1).zip", "Alien 3 (Europe).zip", "Alien 3 (USA).zip", "Alien.3.USA")
    named, kept = prefer_releases(rows, replaced="/x/Alien 3 (USA) (Rev 1).zip", names=["Alien 3 (USA)", ""])
    assert [r.title for r in named] == ["Alien 3 (USA).zip", "Alien.3.USA"], "order is kept"
    assert [r.title for r in kept] == ["Alien 3 (Europe).zip", "Alien 3 (USA).zip", "Alien.3.USA"]


def test_a_custom_title_reader_and_no_replaced_file():
    rows = [{"name": "Star Fox (USA).zip"}, {"name": "Star Fox (USA) (Rev 2).zip"}]
    named, kept = prefer_releases(rows, replaced="", names=["Star Fox (USA).sfc"], title=lambda r: r["name"])
    assert kept == rows and named == [rows[0]]


def test_release_titles_drop_tags_and_suffixes():
    from romarr.replacement import release_titles
    assert release_titles([
        "Dragon Quest VI - Maboroshi no Daichi (Japan).sfc",
        "Dragon Quest VI - Maboroshi no Daichi (Japan) (En) (NoPrgress) (0.90.2).sfc",
        "Alien 3 [b].zip", "", "(Japan).sfc",
    ]) == ["Dragon Quest VI - Maboroshi no Daichi", "Alien 3"]


@pytest.mark.parametrize("a,b,same", [
    ("Final Fantasy Tactics Advance (E) (M5)", "Final Fantasy Tactics Advance (Europe) (En,Fr,De,Es,It).gba", True),
    ("Alien 3 (U) [!]", "Alien 3 (USA)", True),
    ("Banjo-Kazooie - Grunty's Revenge (UE) [!]", "Banjo Kazooie - Grunty's Revenge (USA, Europe)", True),
    ("Puyo Pop (Europe) (En,Ja)", "Puyo Pop (E)", True),
    ("Pokemon (W)", "Pokemon (World)", True),
    ("Parodius Da! (J)", "Parodius Da! (Japan).zip", True),
    ("Final Fantasy VI Advance (E) (M6)", "Final Fantasy VI Advance (Europe) (En,Fr,De,Es,It)", True),
    ("Final Fantasy VI Advance (E) (M6) [sound_restoration_v2_1_eu]", "Final Fantasy VI Advance (Europe) (En,Fr,De,Es,It)", False),
    ("Alien 3 (U) [b1]", "Alien 3 (USA)", False),
    ("Alien 3 (USA) (Rev 1)", "Alien 3 (USA)", False),
    ("Alien 3 (E)", "Alien 3 (USA)", False),
    ("Alien 3 (Europe) (En,Fr)", "Alien 3 (Europe) (En,Fr,De)", False),
    ("Klonoa - Empire of Dreams (E) [T+Ger]", "Klonoa - Empire of Dreams (Europe)", False),
    ("", "", False),
])
def test_same_release_reads_no_intro_and_goodtools_names(a, b, same):
    from romarr.replacement import same_release
    assert same_release(a, b) is same and same_release(b, a) is same


def test_a_goodtools_name_for_the_wanted_release_is_tried_first():
    rows = ["Final Fantasy Tactics Advance (USA, Australia)", "Final Fantasy Tactics Advance (E) (M5)"]
    named, kept = prefer_releases(rows, replaced="/x/Final Fantasy Tactics Advance (USA).zip",
                                  names=["Final Fantasy Tactics Advance (Europe) (En,Fr,De,Es,It).gba"],
                                  title=lambda r: r)
    assert named == ["Final Fantasy Tactics Advance (E) (M5)"] and kept == rows


def test_the_same_file_rule_stays_exact():
    rows = ["Alien 3 (Europe) (En,Fr,De)"]
    named, kept = prefer_releases(rows, replaced="/x/Alien 3 (Europe) (En,Fr).zip", names=[], title=lambda r: r)
    assert kept == rows, "another dump of the same region is not the file being replaced"
