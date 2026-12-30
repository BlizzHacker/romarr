"""Tests for Library Doctor file integrity and playability auditing."""

from __future__ import annotations

import struct

from romarr.library_doctor import scan_configured_libraries, scan_library_health


def _valid_nsp(num_files: int = 2, str_len: int = 32, extra: int = 128) -> bytes:
    header = b"PFS0" + struct.pack("<III", num_files, str_len, 0)
    entries = b"\x00" * (num_files * 24)
    strings = b"a.nca\x00" + b"\x00" * max(0, str_len - 6)
    return header + entries + strings + (b"\x01" * extra)


def _valid_xci() -> bytes:
    return (b"\x00" * 0x100) + b"HEAD" + (b"\x00" * 256)


def test_library_doctor_detects_corrupt_headers_and_html_stubs(tmp_path):
    """Corrupt NSP/XCI/CHD/7z/ZIP headers and HTML error pages are flagged."""
    sw = tmp_path / "switch"
    sw.mkdir()
    (sw / "Good Game.nsp").write_bytes(_valid_nsp())
    (sw / "Good Cart.xci").write_bytes(_valid_xci())
    (sw / "Broken.nsp").write_bytes(b"NOT_PFS0" + b"\x00" * 64)
    (sw / "Truncated.nsp").write_bytes(b"PFS0" + struct.pack("<III", 10, 4096, 0))
    (sw / "HtmlError.nsp").write_bytes(b"<!DOCTYPE html><html><body>404 Not Found</body></html>")
    (sw / "BadCart.xci").write_bytes(b"\x00" * 512)

    psx = tmp_path / "psx"
    psx.mkdir()
    (psx / "Valid Disc.chd").write_bytes(b"MComprHD" + b"\x00" * 64)
    (psx / "Corrupt Disc.chd").write_bytes(b"BADMAGIC" + b"\x00" * 64)
    (psx / "Corrupt Pack.7z").write_bytes(b"GARBAGE!" + b"\x00" * 64)

    report = scan_library_health(tmp_path)
    assert report["ok"] is True
    assert report["summary"]["corrupt_files"] == 6
    assert report["summary"]["playable_files"] == 3
    assert report["summary"]["needs_conversion_files"] == 0

    by_name = {row["path"].split("/")[-1].split("\\")[-1]: row["reason"] for row in report["corrupt_files"]}
    assert "Invalid NSP header" in by_name["Broken.nsp"]
    assert "Truncated NSP" in by_name["Truncated.nsp"]
    assert "HTML/error response" in by_name["HtmlError.nsp"]
    assert "Invalid XCI header" in by_name["BadCart.xci"]
    assert "Invalid CHD header" in by_name["Corrupt Disc.chd"]
    assert "Invalid 7z archive header" in by_name["Corrupt Pack.7z"]


def test_library_doctor_classifies_playable_vs_needs_conversion(tmp_path):
    """Switch .nsz and archived disc images are flagged as needing conversion."""
    sw = tmp_path / "switch"
    sw.mkdir()
    (sw / "Playable.nsp").write_bytes(_valid_nsp())
    (sw / "Compressed.nsz").write_bytes(b"PFS0" + struct.pack("<III", 1, 16, 0) + b"\x00" * 64)

    dc = tmp_path / "dc"
    dc.mkdir()
    (dc / "Playable.chd").write_bytes(b"MComprHD" + b"\x00" * 64)
    (dc / "Archived.7z").write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 64)

    snes = tmp_path / "snes"
    snes.mkdir()
    (snes / "Super Metroid.sfc").write_bytes(b"\x00" * 1024)
    (snes / "Packed.7z").write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 64)

    arcade = tmp_path / "arcade"
    arcade.mkdir()
    (arcade / "sf2.zip").write_bytes(b"PK\x03\x04" + b"\x00" * 64)

    report = scan_library_health(tmp_path)
    assert report["ok"] is True
    assert report["summary"]["corrupt_files"] == 0
    assert report["summary"]["playable_files"] == 4
    assert report["summary"]["needs_conversion_files"] == 3

    conv_names = {row["path"].split("/")[-1].split("\\")[-1] for row in report["needs_conversion_files"]}
    assert conv_names == {"Compressed.nsz", "Archived.7z", "Packed.7z"}


def test_scan_configured_libraries_aggregates_integrity_and_playability(tmp_path):
    """Multi-root scan aggregates corrupt, playable, and needs_conversion counts."""
    root1 = tmp_path / "lib1"
    root2 = tmp_path / "lib2"
    (root1 / "switch").mkdir(parents=True)
    (root2 / "psx").mkdir(parents=True)
    (root1 / "switch" / "Good.nsp").write_bytes(_valid_nsp())
    (root1 / "switch" / "Bad.nsp").write_bytes(b"<html>502 Bad Gateway</html>")
    (root2 / "psx" / "Game.7z").write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00" * 64)

    report = scan_configured_libraries([root1, root2])
    assert report["ok"] is True
    assert report["summary"]["playable_files"] == 1
    assert report["summary"]["corrupt_files"] == 1
    assert report["summary"]["needs_conversion_files"] == 1
    assert len(report["corrupt_files"]) == 1
    assert len(report["needs_conversion_files"]) == 1
