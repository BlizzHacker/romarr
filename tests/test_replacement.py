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
