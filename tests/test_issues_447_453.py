"""Regression tests for issues #447 through #453."""

from __future__ import annotations

import hashlib
import zlib
from pathlib import Path

from romarr.app import ROMarr
from romarr.dat import VERIFIED, DatIndex, file_hash_variants, parse_dat, lookup_hash_variants
from romarr.hub import build_igir_command
from romarr.library import import_rom
from romarr.library_doctor import scan_library_health
from romarr.platforms import PLATFORMS, resolve
from romarr.upgrade import scan


def _make_dat(tmp_dir: Path, name: str, rom_name: str, payload: bytes) -> DatIndex:
    crc = f"{zlib.crc32(payload) & 0xFFFFFFFF:08x}"
    md5 = hashlib.md5(payload, usedforsecurity=False).hexdigest()
    sha1 = hashlib.sha1(payload, usedforsecurity=False).hexdigest()
    game = Path(rom_name).stem
    xml = (
        '<?xml version="1.0"?>'
        f'<datafile><header><name>{name}</name></header>'
        f'<game name="{game}"><rom name="{rom_name}" size="{len(payload)}" '
        f'crc="{crc}" md5="{md5}" sha1="{sha1}"/></game></datafile>'
    )
    idx = DatIndex()
    idx.add(parse_dat(xml))
    return idx


# --- #447: Headered DATs verify on import & audit for .nes, .lnx, .a78 ---

def test_447_headered_dats_verify_nes_lnx_a78_on_import_and_scan(tmp_path):
    cases = [
        ("Battle Chess (USA).nes", 16, "nes", "Nintendo - Nintendo Entertainment System (Headered)"),
        ("Basketbrawl (USA).lnx", 64, "lynx", "Atari - Lynx (LNX)"),
        ("Meltdown (USA).a78", 128, "atari7800", "Atari - 7800 (A78)"),
    ]
    for fname, hdr_len, slug, dat_name in cases:
        payload = (b"\x4e\x45\x53\x1a" + b"\x00" * (hdr_len - 4)) + (b"\xAB" * 2048)
        src_dir = tmp_path / f"src_{slug}"
        src_dir.mkdir()
        rom = src_dir / fname
        rom.write_bytes(payload)

        # Headered DAT contains ONLY the whole-file digest (including header)
        dats = _make_dat(src_dir, dat_name, fname, payload)

        # 1. file_hash_variants returns both headerless and whole-file digests
        variants = file_hash_variants(rom)
        assert len(variants) == 2
        match, _ = lookup_hash_variants(dats, variants)
        assert match.status == VERIFIED, f"variants lookup failed for {fname}"

        # 2. Manual Import scan verifies against the Headered DAT
        scan_res = scan(src_dir, PLATFORMS, dats)
        assert len(scan_res.candidates) == 1
        assert scan_res.candidates[0].verdict == VERIFIED

        # 3. Library import verifies against the Headered DAT
        lib_root = tmp_path / f"lib_{slug}"
        lib_root.mkdir()
        outcomes = import_rom(rom, resolve(slug), lib_root, dats=dats, layout="flat")
        assert len(outcomes) == 1 and outcomes[0].ok
        assert outcomes[0].verification is not None
        assert outcomes[0].verification.status == VERIFIED


# --- #448: Manual Import proposes the platform from the DAT that verified it ---

def test_448_manual_import_uses_verified_dat_platform(tmp_path):
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    gg_bytes = b"GG-ROM-PAYLOAD-BYTES" * 16
    gg_file = mixed / "Cool Spot (Europe).sms"
    gg_file.write_bytes(gg_bytes)

    dats = _make_dat(tmp_path, "Sega - Game Gear", "Cool Spot (Europe).gg", gg_bytes)
    res = scan(
        mixed,
        PLATFORMS,
        dats,
        dat_platform=lambda name: "gamegear" if "game gear" in name.lower() else None,
    )
    assert len(res.candidates) == 1
    assert res.candidates[0].verdict == VERIFIED
    assert res.candidates[0].platform == "gamegear"


# --- #449: Unknown platform slug returns an error instead of falling back ---

def test_449_manual_import_unknown_platform_returns_error(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "state.json")})
    rom = tmp_path / "1942.zip"
    rom.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    result = service.adopt(str(rom), platform_slug="supervision")
    assert result["ok"] is False
    assert "unknown platform" in result["reason"].lower()
    assert "supervision" in result["reason"]


# --- #450: Importing an arcade .chd preserves the MAME set folder ---

def test_450_arcade_chd_preserves_mame_set_folder(tmp_path):
    src_set = tmp_path / "mess" / "area51"
    src_set.mkdir(parents=True)
    zip_file = src_set / "area51.zip"
    chd1 = src_set / "area51.chd"
    chd2 = src_set / "area51t.chd"
    zip_file.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    chd1.write_bytes(b"MComprHD" + b"\x00" * 128)
    chd2.write_bytes(b"MComprHD" + b"\x01" * 128)

    lib_root = tmp_path / "clean"
    lib_root.mkdir()
    arcade = resolve("arcade")

    # Single-file CHD adoption beside area51.zip
    out = import_rom(chd1, arcade, lib_root, layout="flat")
    assert len(out) == 1 and out[0].ok
    assert out[0].destination == lib_root / "arcade" / "area51" / "area51.chd"
    assert out[0].destination.exists()

    # Second CHD in the same set also lands in arcade/area51/
    out2 = import_rom(chd2, arcade, lib_root, layout="flat")
    assert len(out2) == 1 and out2[0].ok
    assert out2[0].destination == lib_root / "arcade" / "area51" / "area51t.chd"


# --- #451: Audit includes MANUAL_EXTENSIONS (.bin for atari7800, .sms for gamegear) ---

def test_451_audit_scans_manual_extensions(tmp_path):
    lib_root = tmp_path / "roms"
    a78_dir = lib_root / "atari7800"
    a78_dir.mkdir(parents=True)
    (a78_dir / "Meltdown (USA).bin").write_bytes(b"\x01" * 4096)

    gg_dir = lib_root / "gamegear"
    gg_dir.mkdir(parents=True)
    (gg_dir / "Cool Spot (Europe).sms").write_bytes(b"\x02" * 4096)

    service = ROMarr({
        "ROMARR_DATA": str(tmp_path / "state.json"),
        "LIBRARY_KIND": "folder",
        "LIBRARY_PATH": str(lib_root),
    })

    service.dats = DatIndex()
    for slug in ("atari7800", "gamegear"):
        started = service.audit_library(slug)
        assert started.get("status") in ("running", "done"), started
        if service._audit_thread is not None:
            service._audit_thread.join(timeout=5)
        st = service._audit_state
        assert st.get("status") == "done", st
        assert st.get("scanned") == 1, f"{slug}: {st}"


# --- #452: Library Doctor skips Switch update/DLC, arcade CHDs, and ScummVM folders ---

def test_452_library_doctor_ignores_switch_extras_arcade_chds_and_scummvm(tmp_path):
    # Switch base + update/ + dlc/
    sw_base = tmp_path / "switch" / "Pokemon Scarlet [0100A3D008C5C000][v0]"
    (sw_base / "update").mkdir(parents=True)
    (sw_base / "dlc").mkdir(parents=True)
    (sw_base / "Pokemon Scarlet [0100A3D008C5C000][v0].nsp").write_bytes(b"B" * 2000)
    (sw_base / "update" / "Pokemon Scarlet [0100A3D008C5C800][v65536].nsp").write_bytes(b"U" * 1000)
    (sw_base / "dlc" / "Pokemon Scarlet [0100A3D008C5D001][v0].nsp").write_bytes(b"D" * 500)

    # Arcade set zip + CHD in set folder
    (tmp_path / "arcade" / "kinst").mkdir(parents=True)
    (tmp_path / "arcade" / "kinst.zip").write_bytes(b"Z" * 1500)
    (tmp_path / "arcade" / "kinst" / "kinst.chd").write_bytes(b"C" * 3000)

    # ScummVM game data files inside one game directory
    (tmp_path / "scummvm" / "futurewars").mkdir(parents=True)
    (tmp_path / "scummvm" / "futurewars" / "DELPHINE.EXE").write_bytes(b"X" * 500)
    (tmp_path / "scummvm" / "futurewars" / "DELPHINE.LNG").write_bytes(b"Y" * 500)

    report = scan_library_health(tmp_path)
    assert report["ok"] is True
    assert report["duplicate_groups"] == []
    assert report["summary"]["duplicate_reclaimable_bytes"] == 0


# --- #453: Igir omits --prefer-* flags when single_1g1r is False ---

def test_453_igir_omits_prefer_flags_when_1g1r_is_off():
    cmd_off = build_igir_command({
        "commands": ["test", "report"],
        "single_1g1r": False,
        "dat_dirs": ["/data/dats"],
        "input_dirs": ["/data/in"],
        "output_dir": "/data/out/{romm}",
    })
    assert "--single" not in cmd_off
    assert "--prefer-verified" not in cmd_off
    assert "--prefer-good" not in cmd_off
    assert "--prefer-region" not in cmd_off
    assert "--prefer-language" not in cmd_off

    cmd_on = build_igir_command({
        "commands": ["test", "report"],
        "single_1g1r": True,
        "dat_dirs": ["/data/dats"],
        "input_dirs": ["/data/in"],
        "output_dir": "/data/out/{romm}",
    })
    assert "--single" in cmd_on
    assert "--prefer-verified" in cmd_on
    assert "--prefer-good" in cmd_on
    assert "--prefer-region" in cmd_on
    assert "--prefer-language" in cmd_on
