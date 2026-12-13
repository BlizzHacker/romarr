"""Regression tests for #646 (Audit speed/CHD/progress), #647 (Manual Import cache/filter/single-file), and #648 (verified platform/PS2 SYSTEM.CNF/CHD)."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

from romarr import chd_header, dat, platforms, sniff, upgrade


def _make_chd_v5(path: Path, *, tag: bytes = b"DVD ", raw_sha1_bytes: bytes = b"\x00" * 20) -> None:
    meta_offset = 128
    header = bytearray(128)
    header[0:8] = chd_header.CHD_MAGIC
    struct.pack_into(">I", header, 8, 124)       # header length
    struct.pack_into(">I", header, 12, 5)        # CHD v5
    struct.pack_into(">Q", header, 48, meta_offset)
    header[64:84] = raw_sha1_bytes
    meta = bytearray(16)
    meta[0:4] = tag
    struct.pack_into(">Q", meta, 8, 0)           # next offset = 0
    path.write_bytes(bytes(header) + bytes(meta))


def _make_ps_iso(path: Path, cnf_text: bytes) -> None:
    # Build minimal 2048-byte-sector ISO9660 with PVD at sector 16, root dir at sector 18, SYSTEM.CNF at sector 19
    buf = bytearray(20 * 2048)
    pvd = 16 * 2048
    buf[pvd] = 1
    buf[pvd + 1:pvd + 6] = b"CD001"
    buf[pvd + 8:pvd + 19] = b"PLAYSTATION"
    # Root directory record at PVD + 156: LBA=18, length=2048
    struct.pack_into("<I", buf, pvd + 158, 18)
    struct.pack_into("<I", buf, pvd + 166, 2048)
    # Root directory entry for SYSTEM.CNF;1 at sector 18 -> file LBA=19
    rdir = 18 * 2048
    name = b"SYSTEM.CNF;1"
    rec_len = 33 + len(name) + (len(name) % 2 == 0)
    buf[rdir] = rec_len
    struct.pack_into("<I", buf, rdir + 2, 19)
    struct.pack_into("<I", buf, rdir + 10, len(cnf_text))
    buf[rdir + 32] = len(name)
    buf[rdir + 33:rdir + 33 + len(name)] = name
    buf[19 * 2048:19 * 2048 + len(cnf_text)] = cnf_text
    path.write_bytes(bytes(buf))


def test_chd_v5_raw_sha1_and_media_sniff(tmp_path):
    digest = hashlib.sha1(b"ps2-dvd-image").digest()
    dvd_chd = tmp_path / "Game.chd"
    _make_chd_v5(dvd_chd, tag=b"DVD ", raw_sha1_bytes=digest)
    assert chd_header.chd_media(dvd_chd) == chd_header.DVD
    assert chd_header.chd_raw_sha1(dvd_chd) == digest.hex()
    assert sniff.identify_file(dvd_chd).platform == "ps2"

    gd_chd = tmp_path / "Sonic.chd"
    _make_chd_v5(gd_chd, tag=b"CHGT", raw_sha1_bytes=b"\x00" * 20)
    assert chd_header.chd_media(gd_chd) == chd_header.GDROM
    assert chd_header.chd_raw_sha1(gd_chd) == ""
    assert sniff.identify_file(gd_chd).platform == "dc"


def test_playstation_iso_sniff_distinguishes_ps2_and_ps1(tmp_path):
    ps2_iso = tmp_path / "game_ps2.iso"
    _make_ps_iso(ps2_iso, b"BOOT2 = cdrom0:\\SLUS_200.01;1\r\nVER = 1.00\r\n")
    assert sniff.identify_file(ps2_iso).platform == "ps2"

    ps1_iso = tmp_path / "game_ps1.iso"
    _make_ps_iso(ps1_iso, b"BOOT = cdrom:\\SLUS_000.01;1\r\n")
    assert sniff.identify_file(ps1_iso).platform == "psx"


def test_manual_import_single_file_glob_filter_hash_cache_and_chd_verify(tmp_path, monkeypatch):
    # Single file & glob filter
    rom1 = tmp_path / "Zelda (USA).sfc"
    rom2 = tmp_path / "Metroid (USA).sfc"
    rom1.write_bytes(b"zelda-rom-bytes")
    rom2.write_bytes(b"metroid-rom-bytes")

    single = upgrade.scan(str(rom1), platforms.PLATFORMS)
    assert not single.error
    assert [c.filename for c in single.candidates] == ["Zelda (USA).sfc"]

    filtered = upgrade.scan(str(tmp_path), platforms.PLATFORMS, name_filter="*zelda*")
    assert [c.filename for c in filtered.candidates] == ["Zelda (USA).sfc"]

    # Hash cache avoids re-hashing unchanged files on second scan
    dat_dir = tmp_path / "dats"
    dat_dir.mkdir()
    z_sha1 = hashlib.sha1(b"zelda-rom-bytes").hexdigest()
    (dat_dir / "SNES.dat").write_text(
        f'<?xml version="1.0"?><datafile><header><name>SNES</name></header>'
        f'<game name="Zelda (USA)"><rom name="Zelda (USA).sfc" size="15" sha1="{z_sha1}"/></game></datafile>',
        encoding="utf-8",
    )
    dvd_sha = hashlib.sha1(b"redump-ps2-disc").digest()
    (dat_dir / "Sony - PlayStation 2.dat").write_text(
        f'<?xml version="1.0"?><datafile><header><name>Sony - PlayStation 2</name></header>'
        f'<game name="Shadow (USA)"><rom name="Shadow (USA).iso" size="100" sha1="{dvd_sha.hex()}"/></game></datafile>',
        encoding="utf-8",
    )
    dats = dat.DatIndex()
    for p in (dat_dir / "SNES.dat", dat_dir / "Sony - PlayStation 2.dat"):
        dats.add(dat.parse_dat(p.read_text(encoding="utf-8")))
    cache: dict = {}
    calls = 0
    orig = dat.file_hash_variants

    def counting_hash(p):
        nonlocal calls
        calls += 1
        return orig(p)

    monkeypatch.setattr(dat, "file_hash_variants", counting_hash)
    r1 = upgrade.scan(str(rom1), platforms.PLATFORMS, dats, hash_cache=cache)
    assert r1.candidates[0].verdict == dat.VERIFIED
    assert calls == 1
    r2 = upgrade.scan(str(rom1), platforms.PLATFORMS, dats, hash_cache=cache)
    assert r2.candidates[0].verdict == dat.VERIFIED
    assert calls == 1  # served from hash_cache!

    # DVD CHD verified via rawsha1 header without hashing file
    chd_path = tmp_path / "Shadow (USA).chd"
    _make_chd_v5(chd_path, tag=b"DVD ", raw_sha1_bytes=dvd_sha)
    rc = upgrade.scan(str(chd_path), platforms.PLATFORMS, dats, dat_platform=lambda _: "ps2")
    assert rc.candidates[0].verdict == dat.VERIFIED
    assert rc.candidates[0].platform == "ps2"
