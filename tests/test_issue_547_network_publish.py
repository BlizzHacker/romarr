"""#547 follow-up: on NFS, SMB and FUSE mounts (an Unraid user share) a
hard link plus unlink of the staged file leaves `.fuse_hidden*`/`.nfs*`
names and can change the file id NFS clients hold, so every client of the
share gets "Stale file handle". Those mounts publish by rename instead."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from romarr import library
from romarr.library import import_rom
from romarr.platforms import resolve


@pytest.mark.skipif(os.name == "nt", reason="POSIX publish path")
@pytest.mark.parametrize("collision", [False, True])
def test_network_filesystems_publish_by_rename_without_linking(tmp_path, monkeypatch, collision):
    staged = tmp_path / "staged"
    staged.write_bytes(b"complete")
    dest = tmp_path / "final"
    if collision:
        dest.write_bytes(b"previous")
    monkeypatch.setattr(library, "network_filesystem", lambda path: True)

    def no_links(*a, **kw):
        raise AssertionError("a hard link must not be used on a network filesystem")

    monkeypatch.setattr(library.os, "link", no_links)
    if collision:
        with pytest.raises(FileExistsError):
            library.publish_staged(staged, dest, False)
        assert dest.read_bytes() == b"previous"
        assert staged.exists()
    else:
        library.publish_staged(staged, dest, False)
        assert dest.read_bytes() == b"complete"
        assert not staged.exists()  # moved, nothing left to unlink


@pytest.mark.skipif(os.name == "nt", reason="POSIX publish path")
def test_a_failed_rename_releases_the_claimed_name(tmp_path, monkeypatch):
    staged = tmp_path / "staged"
    staged.write_bytes(b"complete")
    dest = tmp_path / "final"
    monkeypatch.setattr(library, "network_filesystem", lambda path: True)

    def refuse(*a, **kw):
        raise OSError(5, "injected I/O error")

    monkeypatch.setattr(library.os, "replace", refuse)
    with pytest.raises(OSError):
        library.publish_staged(staged, dest, False)
    assert not dest.exists()
    assert staged.read_bytes() == b"complete"


@pytest.mark.skipif(os.name == "nt", reason="Linux /proc/self/mountinfo paths")
def test_mountinfo_detects_nfs_and_fuse_user_shares(tmp_path, monkeypatch):
    info = (
        "22 1 8:1 / / rw - ext4 /dev/sda1 rw\n"
        "40 22 0:50 / /roms rw - nfs4 tower:/mnt/user/roms rw\n"
        "41 22 0:51 / /mnt/user rw - fuse.shfs shfs rw\n"
        "42 22 0:52 / /mnt/my\\040games rw - cifs //nas/games rw\n"
    )
    real_read = Path.read_text

    def fake_read(self, *a, **kw):
        if str(self) == "/proc/self/mountinfo":
            return info
        return real_read(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", fake_read)
    monkeypatch.setattr(library.os.path, "realpath", lambda p: str(p))
    assert library.network_filesystem(Path("/roms/gba"))
    assert library.network_filesystem(Path("/mnt/user/share/gba"))
    assert library.network_filesystem(Path("/mnt/my games/snes"))
    assert not library.network_filesystem(Path("/romsets/gba"))
    assert not library.network_filesystem(Path("/data/gba"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX publish path")
def test_an_import_onto_a_network_share_never_hard_links(tmp_path, monkeypatch):
    source = tmp_path / "game.gba"
    source.write_bytes(b"rom" * 4096)
    monkeypatch.setattr(library, "network_filesystem", lambda path: True)

    def no_links(*a, **kw):
        raise AssertionError("a hard link must not be used on a network filesystem")

    monkeypatch.setattr(library.os, "link", no_links)
    outcome = import_rom(source, resolve("gba"), tmp_path / "lib")[0]
    assert outcome.ok, outcome.reason
    assert outcome.destination.read_bytes() == b"rom" * 4096
    assert not list(outcome.destination.parent.glob(".romarr-import-*"))
