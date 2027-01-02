"""Multi-disc sets: reading a library folder, grouping releases, filing and retiring a set."""

import os
import shutil
from pathlib import Path

import pytest

from romarr import disc_set_repair as sets
from romarr import retroachievements as ra
from test_chd_reader import _uncompressed
from test_retroachievements import _iso


def disc_chd(path: Path, mark: str) -> str:
    """A PlayStation CHD the reader accepts, whose executable reads `mark`; returns its hash."""
    blocks, _ = _iso()
    blocks[23][:] = (mark.encode() * 2048)[:2048]
    path.write_bytes(_uncompressed([bytes(24) + bytes(b) + bytes(280) for b in blocks]))
    digest = ra.rom_hash(path, "psx", path.parent)
    assert digest is not None
    return digest


def owned_set(folder: Path, title: str, discs: int, *, playlist=True, extra=()) -> list[str]:
    """A library folder holding a set, its playlist and any extra files; returns the disc hashes."""
    folder.mkdir(parents=True)
    hashes, names = [], []
    for n in range(1, discs + 1):
        name = f"{title} (Disc {n}).chd"
        hashes.append(disc_chd(folder / name, f"{title}{n}"))
        names.append(name)
    if playlist:
        (folder / f"{title}.m3u").write_text("".join(f"{n}\n" for n in names))
    for name in extra:
        (folder / name).write_text("left by another frontend\n")
    return hashes


# ------------------------------------------------------------ the names --

def test_a_disc_number_is_read_from_a_name_and_left_out_of_its_title():
    assert sets.disc_of("Shenmue (Europe) (En,Fr,De,Es) (Disc 2).chd") == ("Shenmue (Europe) (En,Fr,De,Es)", 2)
    assert sets.disc_of("Final Fantasy VII (USA) (Disc 1) (Rev 1)") == ("Final Fantasy VII (USA) (Rev 1)", 1)
    for name in ("Shenmue Passport (Europe)", "Game (Disc 1) (Disc 2)", "(Disc 1)", "Game (Disc 0)"):
        assert sets.disc_of(name) is None, name


def _rows(*names):
    return [{"name": n, "hash": f"{i:032x}", "labels": [], "patch_url": "", "english": True}
            for i, n in enumerate(names, 1)]


def test_releases_group_into_complete_numbered_sets_only():
    rows = _rows("Shenmue (Europe) (En,Fr,De,Es) (Disc 1)", "Shenmue (Europe) (En,Fr,De,Es) (Disc 2)",
                 "Shenmue (Europe) (En,Fr,De,Es) (Disc 3)", "Shenmue Passport (Europe)",
                 "Shenmue (Japan) (Disc 1)", "Shenmue (Japan) (Disc 3)")
    found = sets.release_sets(rows)
    assert [s["name"] for s in found] == ["Shenmue (Europe) (En,Fr,De,Es)"], "a gap is no set; a bonus disc is apart"
    assert [d["disc"] for d in found[0]["discs"]] == [1, 2, 3]
    assert found[0]["hash"] == found[0]["discs"][0]["hash"] == rows[0]["hash"]
    assert found[0]["english"] is True and found[0]["labels"] == []


def test_a_disc_with_two_hashes_or_a_patch_leaves_its_set_out():
    two = _rows("Game (USA) (Disc 1)", "Game (USA) (Disc 2)", "Game (USA) (Disc 2)")
    assert sets.release_sets(two) == []
    patched = _rows("Game (USA) (Disc 1)", "Game (USA) (Disc 2)")
    patched[1]["patch_url"] = "https://example.invalid/p.zip"
    assert sets.release_sets(patched) == []
    assert sets.release_sets(_rows("Game (USA) (Disc 1)")) == [], "one disc is not a set"


# ----------------------------------------------------------- the folder --

def test_a_folder_is_read_through_its_playlist_in_order(tmp_path):
    folder = tmp_path / "Shenmue (USA)"
    owned_set(folder, "Shenmue (USA)", 3, extra=["Shenmue (USA).m3u.onion.bak"])
    found = sets.set_discs(folder, {".chd"})
    assert [p.name for p in found] == [f"Shenmue (USA) (Disc {n}).chd" for n in (1, 2, 3)]
    (folder / "Shenmue (USA).m3u").write_text("./Shenmue (USA) (Disc 2).chd\nShenmue (USA) (Disc 1).chd\n")
    assert [p.name for p in sets.set_discs(folder, {".chd"})] == [
        "Shenmue (USA) (Disc 2).chd", "Shenmue (USA) (Disc 1).chd"], "the playlist's order"


@pytest.mark.parametrize("playlist, why", [
    ("../elsewhere.chd\nGame (Disc 2).chd\n", "not beside it"),
    ("Game (Disc 1).chd\nGame (Disc 9).chd\n", "not in the folder"),
    ("Game (Disc 1).chd\n", "fewer than two"),
    ("Game (Disc 1).chd\nGame (Disc 1).chd\n", "twice"),
])
def test_a_playlist_that_does_not_name_its_discs_is_no_set(tmp_path, playlist, why):
    folder = tmp_path / "Game"
    owned_set(folder, "Game", 2, playlist=False)
    (folder / "Game.m3u").write_text(playlist)
    with pytest.raises(ValueError, match=why):
        sets.set_discs(folder, {".chd"})


def test_without_a_playlist_a_complete_run_of_numbered_discs_is_a_set(tmp_path):
    folder = tmp_path / "Game"
    owned_set(folder, "Game", 2, playlist=False)
    assert len(sets.set_discs(folder, {".chd"})) == 2
    (folder / "Game (Disc 2).chd").rename(folder / "Game (Disc 3).chd")
    with pytest.raises(ValueError, match="numbered discs"):
        sets.set_discs(folder, {".chd"})


def test_only_a_game_folder_inside_a_platform_folder_can_be_replaced(tmp_path):
    root = tmp_path / "roms"
    game = root / "psx" / "Game"
    game.mkdir(parents=True)
    assert sets.folder_target(str(game), [root]) == game.resolve()
    for path, why in ((root / "psx", "platform folder"), (tmp_path, "not inside"),
                      (root / "psx" / "Missing", "does not exist"), ("psx/Game", "absolute")):
        with pytest.raises(ValueError, match=why):
            sets.folder_target(str(path), [root])
    link = root / "psx" / "Link"
    link.symlink_to(game)
    with pytest.raises(ValueError, match="real folder"):
        sets.folder_target(str(link), [root])


# ----------------------------------------------------------- filing --

def _held(tmp_path, title, count):
    hold = tmp_path / "held"
    hold.mkdir()
    out = []
    for n in range(1, count + 1):
        path = hold / f"{title} (Disc {n}).chd"
        out.append((path, disc_chd(path, f"new{n}")))
    return out


def _hash(path):
    return ra.rom_hash(path, "psx", path.parent)


def test_a_verified_set_is_filed_as_one_folder_with_its_playlist(tmp_path):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    held = _held(tmp_path, "Shenmue (Europe) (En,Fr,De,Es)", 3)
    folder = sets.file_set(held, parent, "Shenmue (Europe) (En,Fr,De,Es)", _hash)
    assert folder == parent / "Shenmue (Europe) (En,Fr,De,Es)"
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [p.name for p, _ in held] + ["Shenmue (Europe) (En,Fr,De,Es).m3u"])
    assert [_hash(p) for p in sets.set_discs(folder, {".chd"})] == [h for _, h in held]
    assert [p.name for p in parent.iterdir()] == [folder.name], "no staging is left"
    assert all(p.is_file() for p, _ in held), "the held discs are the caller's to remove"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_a_filed_set_is_readable_like_the_librarys_other_files(tmp_path):
    """Pinned or not, discs and playlist follow the umask, not a private 0600."""
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    held = _held(tmp_path, "Shenmue (Europe)", 2)
    old = os.umask(0o022)
    try:
        folder = sets.file_set(held, parent, "Shenmue (Europe)", _hash)
    finally:
        os.umask(old)
    assert {p.name: oct(p.stat().st_mode & 0o777) for p in folder.iterdir()} == {
        p.name: "0o644" for p in folder.iterdir()}


def test_a_disc_that_changed_since_it_was_held_files_nothing(tmp_path):
    parent = tmp_path / "psx"
    parent.mkdir()
    held = _held(tmp_path, "Game", 2)
    held[1] = (held[1][0], "f" * 32)
    with pytest.raises(ValueError, match="nothing was filed"):
        sets.file_set(held, parent, "Game", _hash)
    assert list(parent.iterdir()) == []


def test_a_set_is_never_filed_over_a_folder_that_exists(tmp_path):
    parent = tmp_path / "psx"
    (parent / "Game").mkdir(parents=True)
    with pytest.raises(FileExistsError):
        sets.file_set(_held(tmp_path, "Game", 2), parent, "Game", _hash)
    assert [p.name for p in parent.iterdir()] == ["Game"]


# ---------------------------------------------------------- retiring --

def test_the_old_folder_goes_with_everything_in_it(tmp_path):
    root = tmp_path / "roms"
    old = root / "psx" / "Parasite Eve (USA)"
    owned_set(old, "Parasite Eve (USA)", 2, extra=["Parasite Eve (USA).m3u.onion.bak"])
    done = sets.retire_folder(old, [root])
    assert done.ok and "4 file(s)" in done.detail, done
    assert not old.exists() and (root / "psx").is_dir()


def test_a_folder_holding_a_subfolder_a_link_or_a_new_file_is_kept(tmp_path):
    root = tmp_path / "roms"
    old = root / "psx" / "Game"
    owned_set(old, "Game", 2)
    (old / "Imgs").mkdir()
    assert not sets.retire_folder(old, [root]).ok and len(list(old.iterdir())) == 4
    os.rmdir(old / "Imgs")
    (old / "link.chd").symlink_to(old / "Game (Disc 1).chd")
    done = sets.retire_folder(old, [root])
    assert not done.ok and "not a plain file" in done.detail
    (old / "link.chd").unlink()
    done = sets.retire_folder(old, [root], keep=[old / "Game (Disc 2).chd"])
    assert not done.ok and "just filed" in done.detail
    assert len(list(old.iterdir())) == 3, "nothing was deleted"


# ------------------------------------------------------- swapped folders --

PINNED_ONLY = pytest.mark.skipif(not sets.PINNED, reason="folders are pinned by descriptor on POSIX only")


@PINNED_ONLY
def test_a_platform_folder_swapped_for_a_link_while_retiring_deletes_nothing_outside(tmp_path, monkeypatch):
    """Someone who can write the library renames `psx` and links it elsewhere after the checks."""
    root = tmp_path / "roms"
    old = root / "psx" / "Game"
    owned_set(old, "Game", 2)
    outside = tmp_path / "outside" / "Game"
    owned_set(outside, "Game", 2)
    checked = sets.folder_target

    def swap_after_the_check(current, roots):
        target = checked(current, roots)
        (root / "psx").rename(root / "psx-moved")
        (root / "psx").symlink_to(tmp_path / "outside", target_is_directory=True)
        return target

    monkeypatch.setattr(sets, "folder_target", swap_after_the_check)
    done = sets.retire_folder(old, [root])
    assert not done.ok, done
    assert len(list(outside.iterdir())) == 3, "the linked folder's files are kept"
    assert len(list((root / "psx-moved" / "Game").iterdir())) == 3


@PINNED_ONLY
def test_a_staging_folder_swapped_for_a_link_while_filing_writes_nothing_outside(tmp_path):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o750)
    held = _held(tmp_path, "Game", 2)
    seen = []

    def check_then_swap(path):
        seen.append(path)
        if len(seen) == len(held):  # the last disc is checked; the playlist comes next
            staging = path.parent
            staging.rename(tmp_path / "moved-staging")
            staging.symlink_to(outside, target_is_directory=True)
            return _hash(tmp_path / "moved-staging" / path.name)
        return _hash(path)

    with pytest.raises(ValueError, match="changed while the set was filed"):
        sets.file_set(held, parent, "Game", check_then_swap)
    assert list(outside.iterdir()) == [], "no playlist or disc was written through the link"
    assert not (parent / "Game").exists()
    assert outside.stat().st_mode & 0o777 == 0o750, "its mode was not changed through the link"


@PINNED_ONLY
def test_a_platform_folder_linked_elsewhere_since_the_request_retires_nothing(tmp_path):
    """The request stored the folder resolved; a link above it since leads elsewhere, and is refused."""
    root = tmp_path / "roms"
    old = root / "psx" / "Game"
    owned_set(old, "Game", 2)
    unrelated = root / "other" / "Game"
    owned_set(unrelated, "Game", 2)
    (root / "psx").rename(root / "psx-moved")
    (root / "psx").symlink_to(root / "other", target_is_directory=True)
    done = sets.retire_folder(old, [root])
    assert not done.ok and "not the folder that was chosen" in done.detail, done
    assert len(list(unrelated.iterdir())) == 3, "the folder the link leads to is kept"


@PINNED_ONLY
def test_a_folder_moved_onto_the_staging_name_is_not_removed(tmp_path):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    held = _held(tmp_path, "Game", 2)
    seen, unrelated = [], []

    def check_then_replace(path):
        seen.append(path)
        if len(seen) == len(held):
            staging = path.parent
            staging.rename(tmp_path / "moved-staging")
            staging.mkdir()
            (staging / "keep.txt").write_text("not ROMarr's\n")
            unrelated.append(staging / "keep.txt")
            return _hash(tmp_path / "moved-staging" / path.name)
        return _hash(path)

    with pytest.raises(ValueError, match="changed while the set was filed"):
        sets.file_set(held, parent, "Game", check_then_replace)
    assert unrelated[0].read_text() == "not ROMarr's\n", "the folder now at the staging name is left"
    assert not (parent / "Game").exists()



@PINNED_ONLY
def test_a_folder_moved_onto_the_staging_name_before_it_was_opened_is_left(tmp_path, monkeypatch):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    held = _held(tmp_path, "Game", 2)
    opening, kept = os.open, []

    def swapped_before_open(path, flags, *args, dir_fd=None, **kwargs):
        if dir_fd is not None and str(path).startswith(".romarr-import-") and not kept:
            staging = parent / str(path)
            staging.rename(tmp_path / "moved")
            opened = FileNotFoundError(2, "No such file or directory")
            staging.mkdir()
            (staging / "keep.txt").write_text("not ROMarr's\n")
            kept.append(staging / "keep.txt")
            raise opened
        return opening(path, flags, *args, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(sets.os, "open", swapped_before_open)
    with pytest.raises(FileNotFoundError):
        sets.file_set(held, parent, "Game", _hash)
    monkeypatch.undo()
    assert kept[0].read_text() == "not ROMarr's\n"


def test_a_filed_set_with_a_frontends_backup_beside_it_is_still_the_set(tmp_path):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    held = _held(tmp_path, "Game", 2)
    folder = sets.file_set(held, parent, "Game", _hash)
    (folder / "Game.m3u.onion.bak").write_text("left by OnionOS\n")
    assert sets.holds_set(folder, "Game", [h for _, h in held], _hash)
    shutil.copy(held[0][0], folder / "Game (Disc 3).chd")
    assert not sets.holds_set(folder, "Game", [h for _, h in held], _hash), "another image is not the set"


def test_a_long_title_in_a_wide_script_is_named_within_the_file_systems_limit(tmp_path):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    title = "\u30b7\u30a7\u30f3\u30e0\u30fc" * 18  # 90 characters, 270 UTF-8 bytes
    held = _held(tmp_path, "Game", 2)
    folder = sets.file_set(held, parent, title, _hash)
    assert len(folder.name.encode()) <= sets.NAME_BYTES and folder.is_dir()
    assert len(sets.waiting_name(title).encode()) <= sets.NAME_BYTES
    assert sets.waiting_name(title) != sets.folder_name(title)


@PINNED_ONLY
def test_a_folder_put_at_the_staging_name_is_refused_and_left_as_it_is(tmp_path, monkeypatch):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    held = _held(tmp_path, "Game", 2)
    opening, kept = os.open, []

    def replaced_before_open(path, flags, *args, dir_fd=None, **kwargs):
        if dir_fd is not None and str(path).startswith(".romarr-import-") and not kept:
            staging = parent / str(path)
            staging.rename(tmp_path / "moved")
            staging.mkdir()
            (staging / "keep.txt").write_text("not ROMarr's\\n")
            kept.append(staging / "keep.txt")
        return opening(path, flags, *args, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(sets.os, "open", replaced_before_open)
    with pytest.raises(ValueError, match="changed before the set was filed"):
        sets.file_set(held, parent, "Game", _hash)
    monkeypatch.undo()
    assert kept[0].read_text() == "not ROMarr's\\n"


@PINNED_ONLY
def test_a_folder_above_the_platform_folder_linked_elsewhere_files_nothing_outside(tmp_path):
    root = tmp_path / "roms"
    parent = root / "vendor" / "psx"
    parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "psx").mkdir(parents=True)
    held = _held(tmp_path, "Game", 2)
    (root / "vendor").rename(root / "vendor-moved")
    (root / "vendor").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        sets.file_set(held, parent, "Game", _hash, root=root)
    assert list((outside / "psx").iterdir()) == [], "nothing was written through the link"


@PINNED_ONLY
def test_a_file_moved_onto_a_checked_name_is_not_deleted(tmp_path, monkeypatch):
    """Retiring rechecks each file just before it is removed; a newly filed one moved there stays."""
    root = tmp_path / "roms"
    old = root / "psx" / "Game"
    owned_set(old, "Game", 2)
    new = root / "psx" / "Game (Europe)"
    owned_set(new, "Game (Europe)", 1)
    filed = new / "Game (Europe) (Disc 1).chd"
    kept_bytes = filed.read_bytes()
    stating, seen = os.stat, {}

    def moved_after_the_check(path, *args, dir_fd=None, **kwargs):
        name = str(path)
        if dir_fd is not None and name == "Game (Disc 1).chd":
            seen[name] = seen.get(name, 0) + 1
            if seen[name] == 2:  # the recheck: someone moves a filed disc onto the name first
                os.rename(filed, old / name)
        return stating(path, *args, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(sets.os, "stat", moved_after_the_check)
    done = sets.retire_folder(old, [root], keep=[filed])
    monkeypatch.undo()
    assert not done.ok and "changed while the folder was retired" in done.detail, done
    assert (old / "Game (Disc 1).chd").read_bytes() == kept_bytes, "the filed disc was not deleted"


def test_a_folder_retired_with_expected_discs_of_other_sizes_is_kept(tmp_path):
    root = tmp_path / "roms"
    old = root / "psx" / "Game"
    owned_set(old, "Game", 2)
    expect = {p.name: p.stat().st_size + 1 for p in sets.set_discs(old, {".chd"})}
    done = sets.retire_folder(old, [root], expect=expect)
    assert not done.ok and "not the folder that was chosen" in done.detail, done
    assert len(list(old.iterdir())) == 3


def test_a_numbered_cue_bin_folder_without_a_playlist_is_a_set(tmp_path):
    folder = tmp_path / "Game"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"Game (Disc {n}).cue").write_text(
            f'FILE "Game (Disc {n}) (Track 1).bin" BINARY\nFILE "Game (Disc {n}) (Track 2).bin" BINARY\n')
        (folder / f"Game (Disc {n}) (Track 1).bin").write_bytes(b"\0" * 2352)
        (folder / f"Game (Disc {n}) (Track 2).bin").write_bytes(b"\0" * 2352)
    assert [p.name for p in sets.set_discs(folder, {".cue", ".bin"})] == ["Game (Disc 1).cue", "Game (Disc 2).cue"]
    stray = folder / "Other Game (Disc 1).bin"
    stray.write_bytes(b"\0" * 2352)
    with pytest.raises(ValueError):
        sets.set_discs(folder, {".cue", ".bin"})  # a .bin no cue names is another image
    stray.unlink()
    (folder / "Game (Disc 2) (Alt).cue").write_text("")
    with pytest.raises(ValueError):
        sets.set_discs(folder, {".cue", ".bin"})


def test_disc_names_a_playlist_would_misread_are_written_so_they_read_back(tmp_path):
    parent = tmp_path / "roms" / "psx"
    parent.mkdir(parents=True)
    hold = tmp_path / "held"
    hold.mkdir()
    held = []
    for n, name in ((1, "#Game (Disc 1).chd"), (2, " Game (Disc 2).chd")):
        held.append((hold / name, disc_chd(hold / name, f"odd{n}")))
    folder = sets.file_set(held, parent, "Game", _hash)
    assert [p.name for p in sets.set_discs(folder, {".chd"})] == [p.name for p, _ in held]
    assert sets.holds_set(folder, "Game", [h for _, h in held], _hash)



def test_the_chosen_folder_is_known_by_its_cues_tracks_and_times_too(tmp_path):
    folder = tmp_path / "Game"
    folder.mkdir()
    cue = folder / "Game (Disc 1).cue"
    cue.write_text('FILE "Game (Disc 1).bin" BINARY\n')
    track = folder / "Game (Disc 1).bin"
    track.write_bytes(b"\0" * 2352)
    chosen = sets.chosen_files([cue])
    assert sorted(chosen) == sorted([cue.name, track.name]) and sets.unlike(folder, chosen) == ""
    track.write_bytes(b"\1" * 2352)  # the same size, patched
    os.utime(track, ns=(1, 1))
    assert sets.unlike(folder, chosen) == f"{track.name} changed"


def test_a_cue_naming_its_track_with_a_dot_slash_is_read_as_beside_it(tmp_path):
    folder = tmp_path / "Game"
    folder.mkdir()
    for n in (1, 2):
        (folder / f"Game (Disc {n}).cue").write_text(f'FILE "./Game (Disc {n}).bin" BINARY\n')
        (folder / f"Game (Disc {n}).bin").write_bytes(b"\0" * 2352)
    discs = sets.set_discs(folder, {".cue", ".bin"})
    assert [p.name for p in discs] == ["Game (Disc 1).cue", "Game (Disc 2).cue"]
    assert sorted(sets.chosen_files(discs)) == sorted(p.name for p in folder.iterdir())
    assert sets.cue_tracks(folder / "Game (Disc 1).cue") == ["Game (Disc 1).bin"]
    (folder / "x.cue").write_text('FILE "./../outside.bin" BINARY\nFILE "./sub/x.bin" BINARY\n')
    assert sets.cue_tracks(folder / "x.cue") == [], "still never a path out of the folder"


def test_a_chosen_folder_is_never_recorded_in_part(tmp_path):
    folder = tmp_path / "Game"
    folder.mkdir()
    cue = folder / "Game (Disc 1).cue"
    cue.write_text('FILE "Game (Disc 1).bin" BINARY\n')
    with pytest.raises(OSError):
        sets.chosen_files([folder / "Game (Disc 2).chd"])  # a disc that cannot be looked at
    chosen = sets.chosen_files([cue])
    assert chosen["Game (Disc 1).bin"] is None, "a named track that is not there is noted absent"
    assert sets.unlike(folder, chosen) == ""
    (folder / "Game (Disc 1).bin").write_bytes(b"\0" * 2352)
    assert sets.unlike(folder, chosen) == "Game (Disc 1).bin appeared"
