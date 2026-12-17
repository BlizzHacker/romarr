"""The library audit: fxfire's question, answered with hashes."""

import time

import pytest

from romarr.app import ROMarr
from romarr.dat import Dat, parse_dat


DAT_XML = """<?xml version="1.0"?>
<datafile><header><name>Test</name></header>
  <game name="Good Game (USA)">
    <rom name="Good Game (USA).smc" size="8"
         crc="9c programmatically-wrong" sha1="{sha_good}" md5="{md5_good}"/>
  </game>
</datafile>"""


def _svc(tmp_path):
    return ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"),
                       "LIBRARY_PATH": str(tmp_path / "lib")})


def _wait_done(svc, seconds=10):
    for _ in range(seconds * 10):
        if svc._audit_state.get("status") != "running":
            return svc._audit_state
        time.sleep(0.1)
    raise AssertionError("audit never finished")


def test_failed_hash_save_releases_the_audit_gate(tmp_path):
    """A failed final save must leave a terminal status and permit later maintenance."""
    from romarr.dat import DatIndex

    service = _svc(tmp_path)
    other = _svc(tmp_path / "other")
    service.dats = DatIndex()
    old_sha = "a" * 40
    service.hashes.add(old_sha, "Previously indexed", "snes", True, "snes/old.smc")
    service.hashes.save(strict=True)
    saved = service.hashes.path.read_bytes()
    (service.library / "snes").mkdir(parents=True)

    index_temp_path = service.hashes.path.with_suffix(service.hashes.path.suffix + ".tmp")
    index_temp_path.parent.mkdir(parents=True, exist_ok=True)
    index_temp_path.mkdir()
    try:
        service.audit_library("snes")
        service._audit_thread.join(timeout=5)
        assert not service._audit_thread.is_alive()
        assert service._audit_state["status"] == "failed"
        assert other._audit_state == {}
        assert service.hashes.by_sha1(old_sha).name == "Previously indexed"
        assert service.hashes.path.read_bytes() == saved
        assert service._audit_state["finished"]
        assert not service._audit_blocks_rename("snes")
        assert service.restore_duplicate("missing", "missing")["error"] != (
            "wait for the current library audit to finish")
    finally:
        index_temp_path.rmdir()
    service.audit_library("snes")
    service._audit_thread.join(timeout=5)
    assert service._audit_state["status"] == "done"
    assert service.hashes.by_sha1(old_sha) is None


def test_the_audit_distinguishes_size_collisions_and_duplicates(tmp_path):
    import hashlib
    import zlib

    good = b"GOODGAME"
    dat_xml = f"""<?xml version="1.0"?>
<datafile><header><name>t</name></header>
  <game name="Good Game (USA)">
    <rom name="Good Game (USA).smc" size="{len(good)}"
         crc="{zlib.crc32(good) & 0xFFFFFFFF:08x}"
         md5="{hashlib.md5(good).hexdigest()}"
         sha1="{hashlib.sha1(good).hexdigest()}"/>
  </game>
</datafile>"""
    svc = _svc(tmp_path)
    from romarr.dat import DatIndex
    index = DatIndex()
    index.add(parse_dat(dat_xml))
    svc.dats = index

    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    (shelf / "Good Game (USA).smc").write_bytes(good)
    # Same size as the known ROM, with no matching checksum.
    (shelf / "Bad Copy (USA).smc").write_bytes(b"BADBYTES")
    # Byte-identical duplicate under another name.
    (shelf / "Good Game (copy).smc").write_bytes(good)
    # Something the DAT has never heard of, at a different size.
    (shelf / "Homebrew Thing.smc").write_bytes(b"H" * 20)

    out = svc.audit_library("snes")
    assert "error" not in out
    state = _wait_done(svc)
    assert state["scanned"] == 4
    assert state["verified"] == 2          # the good file and its twin
    assert state["bad"] == 0
    assert state["unknown"] == 2
    assert not state["bad_files"]
    assert len(state["duplicates"]) == 1
    assert "Good Game" in state["duplicates"][0]["file"]


def test_unrelated_files_are_excluded_from_library_audit(tmp_path):
    import hashlib
    import zlib

    good = b"GOODGAME"
    dat_xml = f"""<?xml version="1.0"?>
<datafile><header><name>t</name></header>
  <game name="Good Game (USA)">
    <rom name="Good Game (USA).smc" size="{len(good)}"
         crc="{zlib.crc32(good) & 0xFFFFFFFF:08x}"
         md5="{hashlib.md5(good).hexdigest()}"
         sha1="{hashlib.sha1(good).hexdigest()}"/>
  </game>
</datafile>"""
    svc = _svc(tmp_path)
    from romarr.dat import DatIndex
    index = DatIndex()
    index.add(parse_dat(dat_xml))
    svc.dats = index

    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    (shelf / "Good Game (USA).smc").write_bytes(good)

    # An unrelated file with exact same size as the good ROM.
    # Without extension filtering, this would be hashed and flagged as BAD_DUMP (#120)!
    (shelf / "game_notes.txt").write_bytes(b"NOTE1234")
    (shelf / "cover.jpg").write_bytes(b"JPEGDATA")
    (shelf / "info.nfo").write_bytes(b"NFODATA0")

    try:
        (shelf / "symlink_to_good.smc").symlink_to(shelf / "Good Game (USA).smc")
    except (OSError, NotImplementedError):
        pass

    out = svc.audit_library("snes")
    assert "error" not in out
    state = _wait_done(svc)
    assert state["scanned"] == 1
    assert state["verified"] == 1
    assert state["bad"] == 0
    assert state["unknown"] == 0
    assert len(state["duplicates"]) == 0
    assert len(state["bad_files"]) == 0


def test_the_audit_refuses_to_run_blind(tmp_path):
    svc = _svc(tmp_path)
    svc.dats = None
    out = svc.audit_library("snes")
    assert "DAT" in out["error"]
    assert "unknown platform" in svc.audit_library("atari 9000").get(
        "error", "") or svc.audit_library("atari 9000")["error"]


def test_quarantine_and_restore_are_available_from_the_audit_result(tmp_path):
    import hashlib
    import zlib
    from romarr.dat import DatIndex

    body = b"RESTORABLE"
    xml = ('<datafile><header><name>Audit Test</name></header><game name="Game (USA)">'
           '<rom name="Game.zip" size="' + str(len(body)) + '" crc="'
           + f"{zlib.crc32(body) & 0xFFFFFFFF:08x}" + '" md5="'
           + hashlib.md5(body).hexdigest() + '" sha1="'
           + hashlib.sha1(body).hexdigest() + '"/></game></datafile>')
    svc = _svc(tmp_path)
    index = DatIndex()
    index.add(parse_dat(xml))
    svc.dats = index
    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    (shelf / "Game (USA).zip").write_bytes(body)
    (shelf / "Copy.zip").write_bytes(body)

    svc.audit_library("snes")
    state = _wait_done(svc)
    assert len(state["duplicates"]) == 1
    duplicate, = state["duplicates"]
    svc.hashes.add(duplicate["sha1"], "Game", "snes", True, duplicate["file"])
    moved = svc.quarantine_duplicates("snes", [{"file": duplicate["file"]}])
    assert moved["ok"]
    assert svc.hashes.by_sha1(duplicate["sha1"]).path == duplicate["same_as"]
    assert len(svc.duplicate_quarantine_state()["manifests"]) == 1
    moved_path = shelf / moved["entries"][0]["original"]
    assert not moved_path.exists()

    restored = svc.restore_duplicate(moved["manifest_id"],
                                    moved["entries"][0]["id"])
    assert restored["ok"]
    assert moved_path.read_bytes() == body


def test_audit_preview_keeps_all_duplicates_beyond_the_old_display_cap(
        tmp_path):
    svc = _svc(tmp_path)
    from romarr.dat import DatIndex
    svc.dats = DatIndex()
    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    body = b"same bytes"
    (shelf / "keeper.smc").write_bytes(body)
    for n in range(205):
        (shelf / f"copy-{n}.smc").write_bytes(body)

    svc.audit_library("snes")
    state = _wait_done(svc)
    assert state["scanned"] == 206
    assert len(state["duplicates"]) == 205


def test_audit_exact_duplicates_include_copier_header_bytes(tmp_path):
    from romarr.dat import DatIndex, hash_file

    svc = _svc(tmp_path)
    svc.dats = DatIndex()
    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    body = b"R" * 32768
    first = shelf / "first.smc"
    second = shelf / "second.smc"
    first.write_bytes(b"A" * 512 + body)
    second.write_bytes(b"B" * 512 + body)
    assert hash_file(first)["sha1"] == hash_file(second)["sha1"]
    svc.audit_library("snes")
    state = _wait_done(svc)
    assert state["scanned"] == 2
    assert state["duplicates"] == []


def test_audit_and_quarantine_work_with_custom_platform_folders(tmp_path):
    """Issue #154: audit, duplicate quarantine, and restore honor platform_folders."""
    import hashlib
    import zlib
    from romarr.dat import DatIndex

    body = b"CUSTOMFOLDER"
    xml = ('<datafile><header><name>Custom Folder Audit</name></header>'
           '<game name="Game (USA)">'
           '<rom name="Game.smc" size="' + str(len(body)) + '" crc="'
           + f"{zlib.crc32(body) & 0xFFFFFFFF:08x}" + '" md5="'
           + hashlib.md5(body).hexdigest() + '" sha1="'
           + hashlib.sha1(body).hexdigest() + '"/></game></datafile>')
    svc = _svc(tmp_path)
    svc.store.update_settings({"platform_folders": {"snes": "Nintendo - Super Nintendo"}})
    index = DatIndex()
    index.add(parse_dat(xml))
    svc.dats = index

    shelf = tmp_path / "lib" / "Nintendo - Super Nintendo"
    shelf.mkdir(parents=True)
    (shelf / "Game (USA).smc").write_bytes(body)
    (shelf / "Copy.smc").write_bytes(body)

    svc.audit_library("snes")
    state = _wait_done(svc)
    assert state["scanned"] == 2
    assert len(state["duplicates"]) == 1
    moved = svc.quarantine_duplicates("snes", [{"file": state["duplicates"][0]["file"]}])
    assert moved["ok"], moved
    assert not (shelf / moved["entries"][0]["original"]).exists()
    restored = svc.restore_duplicate(moved["manifest_id"], moved["entries"][0]["id"])
    assert restored["ok"]
    assert (shelf / moved["entries"][0]["original"]).read_bytes() == body


def test_audit_keeps_library_root_snapshot_if_library_changes_mid_audit(tmp_path, monkeypatch):
    """Finish counting the original shelf without publishing it into a new scope."""
    import hashlib
    import zlib
    import romarr.dat as dat_mod
    from romarr.dat import DatIndex

    body = b"SNAPSHOTTEST"
    xml = ('<datafile><header><name>Snapshot Audit</name></header>'
           '<game name="Good (USA)">'
           '<rom name="Good.smc" size="' + str(len(body)) + '" crc="'
           + f"{zlib.crc32(body) & 0xFFFFFFFF:08x}" + '" md5="'
           + hashlib.md5(body).hexdigest() + '" sha1="'
           + hashlib.sha1(body).hexdigest() + '"/></game></datafile>')
    svc = _svc(tmp_path)
    index = DatIndex()
    index.add(parse_dat(xml))
    svc.dats = index
    old_sha = "9" * 40
    svc.hashes.add(old_sha, "Last complete", "snes", True, "snes/previous.smc")
    svc.hashes.save(strict=True)
    saved = svc.hashes.path.read_bytes()

    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    (shelf / "Good.smc").write_bytes(body)
    (shelf / "Dup.smc").write_bytes(body)
    (shelf / "Bad.smc").write_bytes(b"WRONGBYTES12")

    real_hash_file = dat_mod.hash_file
    relocated = tmp_path / "other-lib"
    relocated.mkdir(parents=True)

    def mutate_library_on_hash(path, **kwargs):
        """Swap svc.library to a sibling directory while audit is running."""
        svc.library = relocated
        return real_hash_file(path, **kwargs)

    monkeypatch.setattr(dat_mod, "hash_file", mutate_library_on_hash)
    out = svc.audit_library("snes")
    assert "error" not in out
    state = _wait_done(svc)
    assert state["status"] == "partial"
    assert "changed" in state["error"]
    assert state["scanned"] == 3
    assert state["verified"] == 2
    assert state["bad"] == 0
    assert state["unknown"] == 1
    assert len(state["duplicates"]) == 1
    assert svc.hashes.by_sha1(old_sha).name == "Last complete"
    assert svc.hashes.path.read_bytes() == saved
    assert svc.duplicate_quarantine_state()["preview"]["groups"] == []


def _zip_dat_index(entries):
    import hashlib
    import zlib
    from romarr.dat import DatIndex, parse_dat
    rows = []
    for name, body in entries:
        rows.append(
            f'<game name="{name}"><rom name="{name}" size="{len(body)}" '
            f'crc="{zlib.crc32(body) & 0xFFFFFFFF:08x}" '
            f'md5="{hashlib.md5(body).hexdigest()}" '
            f'sha1="{hashlib.sha1(body).hexdigest()}"/></game>')
    index = DatIndex()
    index.add(parse_dat('<datafile><header><name>zip test</name></header>'
                        + ''.join(rows) + '</datafile>'))
    return index


def _run_zip_audit(tmp_path, members, dat_entries, filename="game.zip", platform_slug="snes"):
    import zipfile
    svc = _svc(tmp_path)
    svc.dats = _zip_dat_index(dat_entries)
    shelf = tmp_path / "lib" / platform_slug
    shelf.mkdir(parents=True)
    with zipfile.ZipFile(shelf / filename, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    out = svc.audit_library(platform_slug)
    assert "error" not in out
    return _wait_done(svc)


def test_zip_audit_hashes_rom_member_with_member_suffix(tmp_path):
    body = b"A" * 16 + b"ROM-CONTENT"
    state = _run_zip_audit(tmp_path, [("Game.nes", body)],
                           [("Game.nes", body[16:])], platform_slug="nes")
    assert (state["scanned"], state["verified"], state["bad"], state["unknown"]) == (1, 1, 0, 0)
    # The old behavior hashed the ZIP container and did not match the ROM DAT.
    import zipfile
    archive_path = tmp_path / "lib" / "nes" / "game.zip"
    from romarr.dat import hash_file
    assert _zip_dat_index([("Game.nes", body[16:])]).lookup(**hash_file(archive_path)).status == "unknown"


def test_zip_audit_does_not_call_mixed_rom_bundle_verified(tmp_path):
    good, unknown = b"GOOD-ONE", b"UNLISTED-LONGER"
    state = _run_zip_audit(tmp_path, [("One.smc", good), ("Two.smc", unknown)],
                           [("One.smc", good)])
    assert (state["verified"], state["bad"], state["unknown"]) == (0, 0, 1)


def test_zip_audit_requires_disc_tracks_named_by_cue(tmp_path):
    cue = b'FILE "missing.bin" BINARY\nTRACK 01 MODE2/2352\nINDEX 01 00:00:00\n'
    state = _run_zip_audit(tmp_path, [("Game.cue", cue)], [("Game.cue", cue)])
    assert state["verified"] == state["bad"] == 0
    assert state["unknown"] == 1


def test_zip_audit_unsafe_member_is_unknown_even_when_its_size_matches_dat(tmp_path):
    body = b"ROM-DATA"
    state = _run_zip_audit(tmp_path, [("../Game.smc", body)],
                           [("Game.smc", body)])
    assert state["verified"] == state["bad"] == 0
    assert state["unknown"] == 1


def test_zip_audit_crc_failure_is_unknown(tmp_path):
    import struct
    import zipfile
    from romarr.audit_archive import audit_zip
    from romarr.dat import DatIndex
    from romarr.platforms import resolve

    path = tmp_path / "broken.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("Game.smc", b"ROM-DATA-CONTENT")
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo("Game.smc")
        offset = info.header_offset
        with path.open("r+b") as handle:
            handle.seek(offset + 26)
            name_len, extra_len = struct.unpack("<HH", handle.read(4))
            handle.seek(offset + 30 + name_len + extra_len)
            byte = handle.read(1)
            handle.seek(-1, 1)
            handle.write(bytes([byte[0] ^ 1]))
    verdict = audit_zip(path, resolve("snes"), DatIndex())
    assert verdict.status == "unknown"


def test_zip_container_size_never_causes_bad_dump_verdict(tmp_path):
    import zipfile
    from romarr.audit_archive import audit_zip
    from romarr.dat import DatIndex
    from romarr.platforms import resolve

    path = tmp_path / "unknown.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Unknown.smc", b"UNLISTED-ROM")
    # The ZIP's compressed size is a known DAT ROM size; its member is not.
    known = b"K" * path.stat().st_size
    dats = _zip_dat_index([("Known.smc", known)])
    assert dats.lookup(**__import__("romarr.dat", fromlist=["hash_file"]).hash_file(path)).status == "unknown"
    assert audit_zip(path, resolve("snes"), dats).status == "unknown"


def test_archive_rom_platform_audits_container_not_members(tmp_path):
    import zipfile
    svc = _svc(tmp_path)
    shelf = tmp_path / "lib/arcade"; shelf.mkdir(parents=True)
    path = shelf / "set.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("chip.bin", b"chip fixture")
    svc.dats = _zip_dat_index([("set.zip", path.read_bytes())])
    svc.audit_library("arcade")
    assert _wait_done(svc)["verified"] == 1


def test_zip_directory_budget_checked_before_member_index(tmp_path, monkeypatch):
    import struct
    from romarr import audit_archive
    path = tmp_path / "huge.zip"
    path.write_bytes(struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 10001, 10001, 0, 0, 0))
    calls = []
    def forbidden(*args):
        calls.append(args)
        raise AssertionError("ZipFile constructed before metadata budget check")
    monkeypatch.setattr(audit_archive.zipfile, "ZipFile", forbidden)
    assert audit_archive.audit_zip(path, None, None).status == "unknown"
    assert calls == []


def test_zip_repeated_name_cannot_hide_unverified_member(tmp_path):
    import pytest
    with pytest.warns(UserWarning, match="Duplicate name"):
        state = _run_zip_audit(tmp_path, [("Game.smc", b"bad"), ("Game.smc", b"good")], [("Game.smc", b"good")])
    assert state["unknown"] == 1 and state["verified"] == 0


def test_zip_large_sheet_stays_unknown_with_bounded_read(tmp_path, monkeypatch):
    from romarr import audit_archive
    monkeypatch.setattr(audit_archive, "MAX_SHEET_BYTES", 32)
    cue = b'FILE "track.bin" BINARY\n' + b" " * 100
    state = _run_zip_audit(tmp_path, [("Game.cue", cue), ("track.bin", b"track")], [("Game.cue", cue), ("track.bin", b"track")], platform_slug="psx")
    assert state["unknown"] == 1


def test_zip_sheet_reference_requires_exact_relative_member(tmp_path):
    cue = b'FILE "missing/track.bin" BINARY\nTRACK 01 MODE2/2352\nINDEX 01 00:00:00\n'
    state = _run_zip_audit(tmp_path, [("Game.cue", cue), ("track.bin", b"track")], [("Game.cue", cue), ("track.bin", b"track")], platform_slug="psx")
    assert state["unknown"] == 1 and state["verified"] == 0


def test_complete_disc_set_accepts_both_archive_separator_styles(tmp_path):
    for index, prefix in enumerate(("disc/", "disc" + chr(92))):
        cue = b'FILE "track.bin" BINARY\nTRACK 01 MODE2/2352\nINDEX 01 00:00:00\n'
        state = _run_zip_audit(tmp_path / str(index), [(prefix+"Game.cue", cue), (prefix+"track.bin", b"track")], [("Game.cue", cue), ("track.bin", b"track")], platform_slug="psx")
        assert state["verified"] == 1 and state["unknown"] == 0


def test_nes_audit_accepts_headered_dat_for_raw_and_zip_files(tmp_path):
    from zipfile import ZipFile

    from romarr.dat import DatIndex, Game, Rom, hash_bytes

    svc = _svc(tmp_path)
    folder = tmp_path / "lib" / "nes"
    folder.mkdir(parents=True)
    data = b"NES\x1a\x01" + bytes(11) + bytes(16 * 1024)
    title = "Test Cartridge (USA)"
    member = title + ".nes"
    dat = Dat("NES (Headered)", games={
        title: Game(title, (Rom(member, **hash_bytes(data)),)),
    })
    svc.dats = DatIndex()
    svc.dats.add(dat)
    (folder / member).write_bytes(data)
    with ZipFile(folder / "A cartridge.zip", "w") as archive:
        archive.writestr(member, data)

    svc.audit_library("nes")
    result = _wait_done(svc)
    assert result["scanned"] == result["verified"] == 2
    indexed = svc.hashes.by_sha1(hash_bytes(data)["sha1"])
    assert indexed.path == "nes/" + member and indexed.verified
    assert svc.hashes.by_sha1(hash_bytes(data[16:])["sha1"]) is None


def test_audit_and_plan_use_7z_contents_and_rename_keeps_the_archive(tmp_path):
    import subprocess

    import pytest

    from romarr import library
    from romarr.collections import PRESENT_VERIFIED
    from romarr.dat import DatIndex, Game, Rom, hash_bytes

    tool = library.bsdtar_path()
    if not tool:
        pytest.skip("libarchive bsdtar is required for the 7z round trip")
    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_KIND": "folder",
                  "LIBRARY_PATH": str(tmp_path / "lib")})
    folder = tmp_path / "lib" / "nes"
    folder.mkdir(parents=True)
    title = "Test Cartridge (USA)"
    member = "Test Cartridge [1] " + "Long Title " * 12 + ".nes"
    data = b"NES\x1a\x01" + bytes(11) + bytes(16 * 1024)
    (tmp_path / member).write_bytes(data)
    dat = Dat("NES (Headered)", games={
        title: Game(title, (Rom(title + ".nes", **hash_bytes(data)),)),
    })
    svc.dats = DatIndex()
    svc.dats.add(dat)
    path = folder / "Renamed [1].7z"
    subprocess.run([tool, "-cf", str(path), "--format", "7zip", member],
                   cwd=tmp_path, check=True, capture_output=True, timeout=10)
    original = path.read_bytes()
    (folder / "Corrupt.7z").write_bytes(original[:10])

    assert svc._present_titles("nes", dat) == {}
    svc.audit_library("nes")
    result = _wait_done(svc)
    assert (result["scanned"], result["verified"], result["unknown"], result["archive_skipped"]) == (2, 1, 1, 1)
    assert svc.collection_plan(dat.name, "nes")["titles"][0]["status"] == PRESENT_VERIFIED
    alternate = "Another DAT title (USA)"
    ambiguous = Dat("Duplicate SHA-1", games={
        title: dat.games[title],
        alternate: Game(alternate, (Rom(alternate + ".nes", **hash_bytes(data)),)),
    })
    assert svc._present_titles("nes", ambiguous) == {}
    hashes = hash_bytes(data)
    crc_title = "CRC-only title (USA)"
    mixed_games = {
        title: Game(title, (Rom(title + ".nes", sha1=hashes["sha1"]),)),
        crc_title: Game(crc_title, (Rom(crc_title + ".nes", size=hashes["size"], crc=hashes["crc"]),)),
    }
    assert svc._present_titles("nes", Dat("Mixed hashes", games=mixed_games)) == {title: PRESENT_VERIFIED}
    mixed_games[alternate] = Game(alternate, (Rom(alternate + ".nes", sha1=hashes["sha1"]),))
    assert svc._present_titles("nes", Dat("Ambiguous SHA-1", games=mixed_games)) == {}
    for keys in (("size", "crc"), ("size", "md5")):
        alternative_dat = Dat("Legacy hash format", games={
            title: Game(title, (Rom(title + ".nes", **{key: hashes[key] for key in keys}),)),
        })
        assert svc._present_titles("nes", alternative_dat) == {title: PRESENT_VERIFIED}
    contradicted = Dat("Checksum mismatch", games={
        title: Game(title, (Rom(title + ".nes", **{**hashes, "sha1": "0" * 40}),)),
    })
    assert svc._present_titles("nes", contradicted) == {}
    assert set(folder.iterdir()) == {path, folder / "Corrupt.7z"}

    svc.preview_library_renames("nes")
    svc._library_rename_thread.join(10)
    preview = svc._library_rename_state
    assert preview["eligible"] == 1
    renamed = svc.apply_library_renames(
        "nes", ["nes/" + path.name],
        preview_id=svc.library_rename_state()["preview"]["preview_id"])
    assert renamed["ok"]
    assert (folder / (title + ".7z")).read_bytes() == original

    # An edited or replaced archive must not keep its old cached identity.
    path.write_bytes(b"new contents")
    (folder / (title + ".7z")).unlink()
    assert svc._present_titles("nes", dat) == {}


def test_7z_without_bsdtar_is_unknown_with_a_rename_explanation(tmp_path, monkeypatch):
    from romarr import library
    from romarr.dat import DatIndex, Game, Rom, hash_bytes

    monkeypatch.setattr(library, "bsdtar_path", lambda: None)
    svc = _svc(tmp_path)
    folder = tmp_path / "lib" / "nes"
    folder.mkdir(parents=True)
    (folder / "Example.7z").write_bytes(b"7z\xbc\xaf\x27\x1c")
    dat = Dat("NES", games={"Test": Game("Test", (Rom("Test.nes", **hash_bytes(b"data")),))})
    svc.dats = DatIndex()
    svc.dats.add(dat)

    svc.audit_library("nes")
    result = _wait_done(svc)
    assert result["unknown"] == result["archive_skipped"] == 1
    svc.preview_library_renames("nes")
    svc._library_rename_thread.join(10)
    row, = svc._library_rename_state["entries"]
    assert not row["eligible"] and "bsdtar" in row["reason"]


def _disc_dat(entries):
    """Create one DAT game that requires all supplied member bytes."""
    from romarr.dat import DatIndex, Game, Rom, hash_bytes

    index = DatIndex()
    roms = tuple(Rom(name, **hash_bytes(data)) for name, data in entries)
    index.add(Dat("Test disc DAT", games={"Test Disc": Game("Test Disc", roms)}))
    return index


def _disc_members():
    """The descriptor is intentionally absent from the tracks-only DAT."""
    cue = b'FILE "Track 01.bin" BINARY\nFILE "Track 02.bin" BINARY\n'
    tracks = [("Track 01.bin", b"FIRST-TRACK"), ("Track 02.bin", b"SECOND-TRACK")]
    return [("Test.cue", cue), *tracks], tracks


def test_zip64_disc_audit_accepts_tracks_only_dat(tmp_path, monkeypatch):
    import zipfile

    from romarr.audit_archive import audit_zip
    from romarr.platforms import resolve

    members, tracks = _disc_members()
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 50)
    archive = tmp_path / "Disc.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for name, data in members:
            output.writestr(name, data)
    assert b"PK\x06\x06" in archive.read_bytes()
    assert audit_zip(archive, resolve("psx"), _disc_dat(tracks)).status == "verified"


def test_disc_audit_requires_all_dat_members_even_without_a_sheet(tmp_path):
    import zipfile

    from romarr.audit_archive import audit_zip
    from romarr.platforms import resolve

    _, tracks = _disc_members()
    path = tmp_path / "Partial.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(*tracks[0])
    assert audit_zip(path, resolve("psx"), _disc_dat(tracks)).status == "unknown"


def test_7z_audit_streams_a_multidisc_playlist_and_checks_missing_tracks(tmp_path):
    import subprocess

    import pytest

    from romarr import library

    tool = library.bsdtar_path()
    if not tool:
        pytest.skip("libarchive bsdtar is required for the 7z fixture")
    svc = _svc(tmp_path)
    shelf = tmp_path / "lib" / "psx"
    shelf.mkdir(parents=True)
    members, tracks = _disc_members()
    members = [("Disc 1/" + name, data) for name, data in members]
    disc2 = [("Disc 2/Test.cue", b'FILE "Track 03.bin" BINARY\n'), ("Disc 2/Track 03.bin", b"THIRD TRACK")]
    members.extend(disc2)
    members.append(("Multi-disc.m3u", b"Disc 1/Test.cue\nDisc 2/Test.cue\n"))
    index = _disc_dat(tracks + [("Track 03.bin", disc2[1][1])])
    svc.dats = index
    for name, data in members:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for name, exclude in (("Complete.7z", ""), ("Missing.7z", "Disc 1/Track 02.bin")):
        filenames = [member for member, _ in members if member != exclude]
        subprocess.run([tool, "-cf", str(shelf / name), "--format", "7zip", *filenames],
                       cwd=tmp_path, check=True, capture_output=True, timeout=10)

    svc.audit_library("psx")
    state = _wait_done(svc)
    assert (state["scanned"], state["verified"], state["unknown"]) == (2, 1, 1)
    assert sorted(p.name for p in shelf.iterdir()) == ["Complete.7z", "Missing.7z"]


def test_deflate64_zipx_audit_uses_7zip_without_unpacking(tmp_path):
    import subprocess
    import zipfile

    import pytest

    from romarr import library

    tool = library.seven_zip_path()
    if not tool:
        pytest.skip("7-Zip is required for the Deflate64 fixture")
    svc = _svc(tmp_path)
    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    name = "Homebrew [A].sfc"
    data = b"synthetic cartridge" * 4096
    (tmp_path / name).write_bytes(data)
    archive = shelf / "Library.zipx"
    subprocess.run([tool, "a", "-tzip", "-mm=Deflate64", str(archive), name],
                   cwd=tmp_path, check=True, capture_output=True, timeout=10)
    with zipfile.ZipFile(archive) as source:
        assert source.infolist()[0].compress_type == 9
    svc.dats = _zip_dat_index([(name, data)])
    svc.audit_library("snes")
    assert _wait_done(svc)["verified"] == 1
    assert list(shelf.iterdir()) == [archive]


def test_7z_dreamcast_gdi_requires_tracks_listed_in_the_dat(tmp_path):
    import subprocess

    import pytest

    from romarr import library
    from romarr.audit_archive import audit_external
    from romarr.platforms import resolve

    tool = library.bsdtar_path()
    if not tool:
        pytest.skip("libarchive bsdtar is required for the 7z fixture")
    tracks = [
        ("track01.bin", b"Dreamcast data track"),
        ("track02.raw", b"Dreamcast audio"),
    ]
    members = [("Game.gdi", b"2\n1 0 4 2352 track01.bin 0\n2 450 0 2352 track02.raw 0\n"), *tracks]
    for name, data in members:
        (tmp_path / name).write_bytes(data)
    path = tmp_path / "Dreamcast.7z"
    subprocess.run([tool, "-cf", str(path), "--format", "7zip", *(name for name, _ in members)],
                   cwd=tmp_path, check=True, capture_output=True, timeout=10)
    assert audit_external(path, resolve("dc"), _disc_dat(tracks))[0].status == "verified"
    assert audit_external(path, resolve("dc"), _disc_dat(tracks[:1]))[0].status == "unknown"


def test_arcade_audit_matches_complete_chip_dat_and_rejects_partial_sets(tmp_path):
    from zipfile import ZipFile

    svc = _svc(tmp_path)
    shelf = tmp_path / "lib" / "arcade"
    shelf.mkdir(parents=True)
    chips = [("fixture.u1", b"synthetic chip one"), ("fixture.u2", b"independent chip two")]
    svc.dats = _disc_dat(chips)
    for filename, members in (("Complete.zip", chips), ("Missing.zip", chips[:1])):
        with ZipFile(shelf / filename, "w") as archive:
            for name, body in members:
                archive.writestr(name, body)
    svc.audit_library("arcade")
    state = _wait_done(svc)
    assert (state["scanned"], state["verified"], state["unknown"]) == (2, 1, 1)
    assert sorted(p.name for p in shelf.iterdir()) == ["Complete.zip", "Missing.zip"]



def test_disc_audit_prefers_the_complete_revision_when_tracks_are_shared(tmp_path):
    from zipfile import ZipFile

    from romarr.audit_archive import audit_zip
    from romarr.dat import DatIndex, Game, Rom, hash_bytes
    from romarr.platforms import resolve

    members, tracks = _disc_members()
    shared, exact = (Rom(name, **hash_bytes(data)) for name, data in tracks)
    different = Rom(exact.name, **hash_bytes(b"A different edition track"))
    start = "A different revision"
    match = "The complete test disc"
    dats = DatIndex()
    dats.add(Dat("Disc catalogue", games={
        start: Game(start, (shared, different)),
        match: Game(match, (shared, exact)),
    }))
    path = tmp_path / "Disc.zip"
    with ZipFile(path, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    result = audit_zip(path, resolve("psx"), dats)
    assert (result.status, result.game) == ("verified", match)


def test_audit_platforms_only_lists_supported_files_in_audit_folders(tmp_path):
    """List only folders with published files that the audit can read."""
    svc = _svc(tmp_path)
    svc.store.update_settings({"platform_folders": {"snes": "Custom Nintendo"}})
    for folder, filename in [
        ("Custom Nintendo/subfolder", "Cart.SMC"),
        ("gba", "Cart.gba"),
        ("psx", "README.txt"),
        ("nes/.romarr-import-pending", "Cart.nes"),
    ]:
        path = svc.library / folder / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sample")
    assert [item["slug"] for item in svc.audit_platforms()] == ["gba", "snes"]
    (svc.library / "gba" / "Cart.gba").unlink()
    assert [item["slug"] for item in svc.audit_platforms()] == ["snes"]


def test_audit_picker_keeps_other_platforms_when_a_folder_read_fails(tmp_path, monkeypatch):
    """An unavailable audit folder must not hide accessible platforms."""
    svc = _svc(tmp_path)
    original = svc._audit_files
    for folder, filename in (("gba", "Cart.gba"), ("snes", "Cart.smc")):
        path = svc.library / folder / filename
        path.parent.mkdir(parents=True)
        path.write_bytes(b"sample")
    failures = []

    def files(root, platform):
        """Inject an unreadable first platform while allowing later reads."""
        if platform.slug == "gba":
            failures.append(root)
            raise OSError("unavailable folder")
        return original(root, platform)

    monkeypatch.setattr(svc, "_audit_files", files)
    assert [item["slug"] for item in svc.audit_platforms()] == ["snes"]
    assert failures == [svc.library / "gba"]


def test_audit_picker_returns_running_while_discovery_is_blocked(tmp_path, monkeypatch):
    """Discovery runs once in the background while requests remain responsive."""
    import threading

    svc = _svc(tmp_path)
    calls = []
    release = threading.Event()

    def scan(root, folders):
        """Hold discovery until both callers have observed the running state."""
        calls.append(root)
        assert release.wait(timeout=5)
        return [{"slug": "gba", "name": "Game Boy Advance"}]

    monkeypatch.setattr(svc, "_scan_audit_platforms", scan)
    try:
        assert svc.audit_platform_snapshot() == {"status": "running", "platforms": []}
        assert svc.audit_platform_snapshot() == {"status": "running", "platforms": []}
    finally:
        release.set()
        svc._audit_platform_thread.join(timeout=5)
    assert svc.audit_platform_snapshot() == {
        "status": "done", "platforms": [{"slug": "gba", "name": "Game Boy Advance"}]}
    assert calls == [svc.library]


def test_bad_dump_quarantine_checks_audit_category_and_raw_hash(tmp_path):
    """Require the reviewed bytes and restore their unverified index entry."""
    import hashlib

    from romarr.dat import DatIndex

    rom_name = "Nested/Bad Copy.smc"
    original = b"BADBYTES"
    index = DatIndex()
    index.add(parse_dat(DAT_XML.format(
        sha_good=hashlib.sha1(b"GOODGAME").hexdigest(),
        md5_good=hashlib.md5(original).hexdigest(),
    )))
    svc = _svc(tmp_path)
    svc.dats = index
    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    bad_file = shelf / rom_name
    bad_file.parent.mkdir()
    bad_file.write_bytes(original)

    assert "error" not in svc.audit_library("snes")
    state = _wait_done(svc)
    row, = state["bad_files"]
    assert row["sha1"] == hashlib.sha1(original).hexdigest()
    selection = [{"file": row["file"]}]
    after_new_audit = svc.quarantine_audit_files(
        "snes", selection, "bad-dump", audit_started="older audit")
    assert after_new_audit == {"error": "the audit results changed; review the current results"}
    assert bad_file.read_bytes() == original
    missing_id = svc.quarantine_audit_files("snes", selection, "bad-dump")
    assert missing_id == {"error": "the audit results changed; review the current results"}
    old_library = svc.library
    svc.library = tmp_path / "different-library"
    other_file = svc.library / "snes" / rom_name
    other_file.parent.mkdir(parents=True)
    other_file.write_bytes(original)
    changed = svc.quarantine_audit_files(
        "snes", selection, "bad-dump", audit_id=state["audit_id"])
    assert changed == {"error": "the audited library changed; run a new audit"}
    assert other_file.read_bytes() == original
    svc.library = old_library
    assert "error" in svc.quarantine_duplicates("snes", selection)
    assert "displayed audit" in svc.quarantine_audit_files(
        "snes", [{"file": row["file"], "sha1": "0" * 40}], "bad-dump",
        audit_id=state["audit_id"])["error"]

    bad_file.write_bytes(b"NEWDUMPS")
    assert "error" in svc.quarantine_audit_files(
        "snes", selection, "bad-dump", audit_id=state["audit_id"])
    assert bad_file.read_bytes() == b"NEWDUMPS"
    bad_file.write_bytes(original)

    svc.hashes.add(row["sha1"], "Bad Copy", "snes", path=row["file"])
    moved = svc.quarantine_audit_files(
        "snes", [{"file": row["file"], "sha1": row["sha1"]}], "bad-dump",
        audit_id=state["audit_id"], audit_started=state["started"],
    )
    entry, = moved["entries"]
    assert svc.hashes.by_sha1(row["sha1"]) is None
    assert svc.hashes.for_game("Bad Copy", "snes") is None
    assert not bad_file.exists()
    assert not state["bad_files"]

    class StaleLibrary:
        """Return a server listing fetched before quarantine completed."""

        def hashes(self, **_options):
            """Offer the quarantined dump from the outdated listing."""
            return ([{"name": "Bad Copy", "platform": "snes", "verified": False,
                      "sha1": row["sha1"], "path": row["file"]}], 1)

    svc.library_server = StaleLibrary()
    assert svc.index_hashes_from_library()["added"] == 0
    assert svc.hashes.by_sha1(row["sha1"]) is None
    svc.audit_library("snes")
    svc._audit_thread.join(timeout=5)
    assert svc._audit_state["status"] == "done"
    restored = svc.restore_duplicate(moved["manifest_id"], entry["id"])
    assert svc._audit_state["status"] == "stale"
    assert restored == {"ok": True, "file": rom_name}
    assert bad_file.read_bytes() == original
    restored_entry = svc.hashes.by_sha1(row["sha1"])
    assert restored_entry.path == row["file"]
    assert not restored_entry.verified


@pytest.mark.parametrize("journal_fails", [False, True])
def test_interrupted_quarantine_reconciles_only_the_files_already_moved(
        tmp_path, monkeypatch, journal_fails):
    """Preserve the receipt for the files moved before interruption."""
    import os

    from romarr import quarantine as quarantine_module

    from romarr.dat import DatIndex

    svc = _svc(tmp_path)
    svc.dats = DatIndex()
    shelf = tmp_path / "lib" / "snes"
    shelf.mkdir(parents=True)
    for filename in ("Game.smc", "Copy One.smc", "Copy Two.smc"):
        (shelf / filename).write_bytes(b"identical bytes")

    assert "error" not in svc.audit_library("snes")
    state = _wait_done(svc)
    first, second = state["duplicates"]
    library = tmp_path / "lib"
    replace = os.replace

    def fail_second_move(source, destination):
        """Interrupt the move once the first file is in quarantine."""
        if source == library / second["file"]:
            raise OSError("Second move stopped")
        return replace(source, destination)

    if journal_fails:
        persist = quarantine_module._atomic_json

        def fail_journal_after_move(path, data):
            """Fail persistence after the first successful move."""
            if any(entry["status"] == "quarantined" for entry in data["entries"]):
                raise OSError("Journal write stopped")
            return persist(path, data)

        monkeypatch.setattr(quarantine_module, "_atomic_json", fail_journal_after_move)
    else:
        monkeypatch.setattr(os, "replace", fail_second_move)
    result = svc.quarantine_duplicates("snes", [{"file": row["file"]} for row in (first, second)])
    assert result["error"] == ("Journal write stopped" if journal_fails else "Second move stopped")
    assert [entry["status"] for entry in result["entries"]] == ["quarantined"]
    assert not (library / first["file"]).exists()
    assert (library / second["file"]).exists()
    assert state["duplicates"] == [second]
    manifest, = svc.duplicate_quarantine_state()["manifests"]
    assert manifest["status"] == ("moving" if journal_fails else "interrupted")
    assert len(manifest["entries"]) == 1
    if journal_fails:
        monkeypatch.setattr(quarantine_module, "_atomic_json", persist)
    assert svc.restore_duplicate(manifest["manifest_id"], result["entries"][0]["id"])["ok"]
