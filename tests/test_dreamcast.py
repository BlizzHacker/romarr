"""RetroAchievements' Dreamcast hash, read from a GD-ROM CHD.

The discs here are built as `chdman createcd` writes a GD-ROM from a GDI:
`CHGD` track metadata, tracks 1 and 2 filling the low-density area so that
track 3 starts at sector 45000, and every track padded in the CHD to a
multiple of four frames but not on the disc. Hunks that would be all zeros
are left unwritten, so a disc whose data starts at sector 45000 stays small.
RAHasher 1.8.4 (rcheevos) gives these discs the same hashes the tests expect,
and ROMarr's reader agrees with it on all 87 Dreamcast CHDs of a
real library.
"""

import hashlib
import struct

import pytest

from romarr import chd_reader as chd
from romarr import retroachievements as ra
from test_retroachievements import _record

HIGH_DENSITY = 45000
#: Sector bytes before the 2048 user bytes, by track type.
_USER = {"MODE1_RAW": 16, "MODE1": 0}


def _ip_bin(boot=b"1ST_READ.BIN", hardware=b"SEGA SEGAKATANA "):
    meta = bytearray(b" " * 256)
    meta[:16] = hardware
    meta[16:32] = b"SEGA ENTERPRISES"
    meta[128:144] = b"ROMARR TEST DISC"
    meta[96:96 + 16] = boot.ljust(16)
    return bytes(meta)


def _gdrom(tracks):
    """A version 5 GD-ROM CHD with no compression.

    `tracks` is [(type, frames, {disc sector: 2048 user bytes})]. Returns the
    file's bytes and each track's first disc sector.
    """
    hunk_frames = 8
    hunk_bytes = hunk_frames * chd.FRAME
    starts, lbas, start, lba = [], [], 0, 0
    for _, frames, _ in tracks:
        starts.append(start)
        lbas.append(lba)
        start += frames + (-frames % 4)
        lba += frames
    hunks = -(-start // hunk_frames)
    frames_at: dict[int, bytes] = {}
    for (kind, frames, data), first, chd_first in zip(tracks, lbas, starts):
        for sector, user in data.items():
            assert first <= sector < first + frames, (kind, sector)
            assert len(user) == 2048
            frame = bytearray(chd.SECTOR)
            frame[_USER[kind]:_USER[kind] + 2048] = user
            frames_at[chd_first + sector - first] = bytes(frame)
    entries = []
    for number, (kind, frames, _) in enumerate(tracks, 1):
        pad = 0
        text = (f"TRACK:{number} TYPE:{kind} SUBTYPE:NONE FRAMES:{frames} PAD:{pad} PREGAP:0 "
                "PGTYPE:MODE1 PGSUB:NONE POSTGAP:0\0").encode()
        entries.append(text)
    meta_at = 124 + 4 * hunks
    metadata = bytearray()
    for i, text in enumerate(entries):
        at = meta_at + len(metadata)
        following = at + 16 + len(text) if i + 1 < len(entries) else 0
        metadata += b"CHGD" + b"\x01" + len(text).to_bytes(3, "big") + following.to_bytes(8, "big") + text
    written = sorted({frame // hunk_frames for frame in frames_at})
    first = -(-(meta_at + len(metadata)) // hunk_bytes)
    slot = {hunk: first + n for n, hunk in enumerate(written)}
    header = (b"MComprHD" + struct.pack(">II", 124, 5) + bytes(16)
              + struct.pack(">QQQII", hunks * hunk_bytes, 124, meta_at, hunk_bytes, chd.FRAME) + bytes(60))
    table = b"".join(slot.get(n, 0).to_bytes(4, "big") for n in range(hunks))
    body = bytearray(header + table + metadata)
    body += bytes(first * hunk_bytes - len(body))
    for hunk in written:
        for frame in range(hunk * hunk_frames, (hunk + 1) * hunk_frames):
            body += frames_at.get(frame, bytes(chd.SECTOR)) + bytes(chd.SUBCODE)
    return bytes(body), lbas


def _disc(tmp_path, *, exe=b"E" * 5000, boot=b"1ST_READ.BIN", in_last_track=True,
          hardware=b"SEGA SEGAKATANA ", last_type="MODE1", name="game.chd"):
    """Shenmue's layout in miniature, with the boot file in the last track or in track 3.

    Track 3 has 23 frames and track 4 has 3, so the last track starts two
    frames later in the CHD than on the disc: reading it by CHD position
    would hash the wrong bytes.
    """
    track3 = HIGH_DENSITY
    last = HIGH_DENSITY + 23 + 3
    where = last + 5 if in_last_track else track3 + 20
    ip = _ip_bin(boot, hardware)
    pvd = bytearray(2048)
    pvd[:7] = b"\x01CD001\x01"
    pvd[128:132] = b"\x00\x08\x08\x00"
    root = _record(b"\x00", track3 + 18, 2048, True)
    pvd[156:156 + len(root)] = root
    entries = root + _record(b"\x01", track3 + 18, 2048, True) + _record(b"1ST_READ.BIN;1", where, len(exe))
    directory = bytes(entries).ljust(2048, b"\0")
    blocks = [exe[i:i + 2048].ljust(2048, b"\0") for i in range(0, len(exe), 2048)]
    files = {where + i: block for i, block in enumerate(blocks)}
    high = {track3: ip.ljust(2048, b"\0"), track3 + 16: bytes(pvd), track3 + 18: directory}
    if not in_last_track:
        high.update(files)
        files = {}
    image, lbas = _gdrom([("MODE1_RAW", 300, {}), ("AUDIO", 44700, {}),
                          ("MODE1_RAW", 23, high), ("AUDIO", 3, {}), (last_type, 40, files)])
    assert lbas[2] == track3 and lbas[4] == last
    path = tmp_path / name
    path.write_bytes(image)
    return path, hashlib.md5(ip + exe).hexdigest()


def test_a_gd_rom_hashes_its_ip_bin_and_the_boot_file_in_the_last_track(tmp_path):
    path, expected = _disc(tmp_path)
    assert ra.rom_hash(path, "dc", tmp_path) == expected


def test_the_boot_file_may_be_in_track_3(tmp_path):
    path, expected = _disc(tmp_path, in_last_track=False)
    assert ra.rom_hash(path, "dc", tmp_path) == expected


def test_a_raw_last_track_reads_the_same_bytes(tmp_path):
    path, expected = _disc(tmp_path, last_type="MODE1_RAW")
    assert ra.rom_hash(path, "dc", tmp_path) == expected


def test_a_boot_file_shorter_than_a_sector_is_hashed_to_its_length(tmp_path):
    """Only the file's own bytes, not the rest of its sector, as RAHasher hashes it."""
    path, expected = _disc(tmp_path, exe=b"short")
    assert ra.rom_hash(path, "dc", tmp_path) == expected == "be47ac6d9666ca4876477a53b9ee0f27"


def test_the_fixture_disc_hashes_as_rahasher_does(tmp_path):
    for kwargs in ({}, {"in_last_track": False}, {"last_type": "MODE1_RAW"}):
        path, expected = _disc(tmp_path, **kwargs)
        assert ra.rom_hash(path, "dc", tmp_path) == expected == "96f5220f22ded7eccc34a7b0f4532841"


def test_the_boot_name_ends_at_the_first_space(tmp_path):
    path, _ = _disc(tmp_path, boot=b"MISSING.BIN")
    assert ra.rom_hash(path, "dc", tmp_path) is None, "a boot file the volume does not have"


@pytest.mark.parametrize("change", [{"hardware": b"SEGA SEGASATURN "}, {"boot": b""}])
def test_without_a_dreamcast_ip_bin_there_is_no_hash(tmp_path, change):
    path, _ = _disc(tmp_path, **change)
    assert ra.rom_hash(path, "dc", tmp_path) is None


def test_a_cd_chd_is_not_a_dreamcast_disc(tmp_path):
    from test_chd_reader import _uncompressed
    from test_retroachievements import _iso
    blocks, _ = _iso()
    path = tmp_path / "game.chd"
    path.write_bytes(_uncompressed([bytes(24) + bytes(b) + bytes(280) for b in blocks]))
    assert ra.rom_hash(path, "dc", tmp_path) is None


def test_a_chd_without_gd_rom_track_metadata_is_not_a_dreamcast_disc(tmp_path):
    """The same disc with CD track metadata (CHT2) instead of GD-ROM's (CHGD) has no hash."""
    path, _ = _disc(tmp_path)
    assert ra.rom_hash(path, "dc", tmp_path) is not None
    path.write_bytes(path.read_bytes().replace(b"CHGD", b"CHT2"))
    with path.open("rb") as stream:
        assert not chd.ChdCd(stream).gdrom
    assert ra.rom_hash(path, "dc", tmp_path) is None


def test_the_tracks_know_where_they_are_on_the_disc(tmp_path):
    path, _ = _disc(tmp_path)
    with path.open("rb") as stream:
        disc = chd.ChdCd(stream)
        assert disc.gdrom
        assert [t["lba"] for t in disc.tracks] == [0, 300, 45000, 45023, 45026]
        assert [t["start"] for t in disc.tracks] == [0, 300, 45000, 45024, 45028]
        sectors = chd.SectorStream(disc)
        sectors.seek(45000 * 2048)
        assert sectors.read(16) == b"SEGA SEGAKATANA "
        sectors.seek(1000 * 2048)  # track 2 is audio
        with pytest.raises(ValueError):
            sectors.read(2048)


def test_only_a_chd_is_hashed_for_dreamcast(tmp_path):
    image = tmp_path / "game.gdi"
    image.write_text("3\n1 0 4 2352 track01.bin 0\n")
    assert ra.rom_hash(image, "dc", tmp_path) is None


# -- the pipeline -------------------------------------------------------------------

def test_dreamcast_is_a_checked_disc_platform():
    assert "dc" in ra.DISCS and "dc" in ra.CHECKED and "dc" not in ra.CARTRIDGES
    assert ra.SYSTEMS["dc"] == 40
    assert ra.hashes_loose("dc", "Shenmue (USA) (Disc 1).chd")
    for name in ("Game.cue", "Game.gdi", "Game.cdi", "Game.bin", "Game.m3u"):
        assert not ra.hashes_loose("dc", name), name


def _repair(tmp_path):
    from romarr.app import ROMarr
    lib = tmp_path / "roms"
    (lib / "dc").mkdir(parents=True)
    svc = ROMarr(env={"ROMARR_DATA": str(tmp_path / "s.json"), "LIBRARY_PATH": str(lib),
                      "ROMARR_API_KEY": "k"}, defer_dats=True)
    svc.store.put_item("libraries", {"type": "folder", "name": "Local", "path": str(lib),
                                     "is_default": True, "enable": True})
    svc.reload_libraries()
    svc.store.update_settings({"rename_on_import": False, "reconcile_after_import": False})
    svc._rescan_library = lambda *a, **k: None
    old = lib / "dc" / "Ikaruga (USA).chd"
    old.write_bytes(b"MComprHD" + b"\0" * 4096)  # any other disc
    return svc, lib, old


class _Client:
    name = romarr_name = display_name = "fake"
    protocol = "torrent"
    romarr_id = config_id = "fake-1"
    enabled = configured = True

    def __init__(self, path):
        self._rows = [{"hash": "abc", "name": "Ikaruga", "content_path": str(path)}]

    def completed(self):
        return list(self._rows)


def _sweep(svc, drop):
    from romarr.app import QueueItem
    item = QueueItem(game="Ikaruga", platform="dc", release="Ikaruga", indexer="x",
                     seeders=1, state="grabbed", download_id="abc", download_client="fake-1")
    svc.queue = [item]
    svc.clients = [_Client(drop)]
    return item, svc._import_finished()


def test_a_verified_dreamcast_chd_replaces_the_old_one(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    drop, digest = _disc(download, name="Ikaruga (Japan).chd")
    code, out = svc.request_replacement("Ikaruga", "dc", str(old), [digest])
    assert code == 200, out
    item, results = _sweep(svc, drop)
    assert item.state == "imported", results
    assert not old.exists() and (lib / "dc" / "Ikaruga (Japan).chd").is_file()


def test_a_dreamcast_chd_of_another_disc_is_refused(tmp_path):
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    drop, digest = _disc(download, name="Ikaruga (Japan).chd", exe=b"another game" * 500)
    assert svc.request_replacement("Ikaruga", "dc", str(old), ["f" * 32])[0] == 200
    item, results = _sweep(svc, drop)
    assert (item.state, item.release_fault) == ("import-failed", True), results
    assert digest in results[0]["reason"] and old.exists()


def test_a_dreamcast_cue_bin_set_cannot_be_checked_so_it_is_refused(tmp_path):
    """Until ROMarr reads a GD-ROM's cue sheet or GDI, such a download is never filed unchecked."""
    svc, lib, old = _repair(tmp_path)
    download = tmp_path / "dl"
    download.mkdir()
    (download / "Ikaruga (Japan).gdi").write_text('3\n1 0 4 2352 "Ikaruga (Japan) (Track 1).bin" 0\n')
    (download / "Ikaruga (Japan) (Track 1).bin").write_bytes(bytes(2352 * 4))
    assert svc.request_replacement("Ikaruga", "dc", str(old), ["f" * 32])[0] == 200
    item, results = _sweep(svc, download)
    assert item.state == "import-failed", results
    assert "cannot compute a hash" in results[0]["reason"] and old.exists()
    assert not [p for p in (lib / "dc").rglob("*") if p.is_file() and p != old]
