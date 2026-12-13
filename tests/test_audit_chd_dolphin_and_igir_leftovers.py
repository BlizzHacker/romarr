"""Regression tests for #661, #662, #663, and #664."""
from __future__ import annotations

import hashlib
import shutil
import struct
import subprocess
import time
from pathlib import Path

from romarr import chd_header, compressatorium, hub
from romarr.app import ROMarr
from romarr.dat import BAD_DUMP, UNKNOWN, VERIFIED, Match


class _FakeDats:
    def __init__(self, by_sha1: dict[str, tuple[str, str]], bad_names: set[str] | None = None):
        self.dats = ["TestDAT"]
        self._by_sha1 = by_sha1
        self._bad_names = bad_names or set()

    def lookup(self, sha1: str = "", filename: str = "", **_kw):
        hit = self._by_sha1.get(sha1.lower())
        if hit:
            return Match(VERIFIED, game=hit[0], dat=hit[1])
        if filename and filename in self._bad_names:
            return Match(BAD_DUMP, game=Path(filename).stem, dat="TestDAT")
        return Match(UNKNOWN)


def _make_chd_v5(path: Path, tag: bytes) -> None:
    hdr = bytearray(124)
    hdr[0:8] = chd_header.CHD_MAGIC
    struct.pack_into(">I", hdr, 12, 5)
    struct.pack_into(">Q", hdr, 48, 124)
    meta = bytearray(16)
    meta[0:4] = tag
    path.write_bytes(bytes(hdr) + bytes(meta))


# --- #661: CD / GD-ROM CHD verification including Dreamcast data-tracks-only match ---

def test_661_verify_cd_or_gd_chd_accepts_dreamcast_data_tracks_match(tmp_path: Path, monkeypatch):
    chd = tmp_path / "Sonic Adventure (USA).chd"
    _make_chd_v5(chd, b"CHGT")

    trk1_bytes = b"TRACK1_DATA"
    trk2_bytes = b"TRACK2_AUDIO_PREGAP_DIFF"
    trk3_bytes = b"TRACK3_DATA"
    sha1_t1 = hashlib.sha1(trk1_bytes).hexdigest()
    sha1_t3 = hashlib.sha1(trk3_bytes).hexdigest()

    def fake_run(cmd, **kwargs):
        cue_path = Path(cmd[cmd.index("-o") + 1])
        (cue_path.parent / "track01.bin").write_bytes(trk1_bytes)
        (cue_path.parent / "track02.bin").write_bytes(trk2_bytes)
        (cue_path.parent / "track03.bin").write_bytes(trk3_bytes)
        cue_path.write_text(
            'FILE "track01.bin" BINARY\n  TRACK 01 MODE1/2352\n'
            'FILE "track02.bin" BINARY\n  TRACK 02 AUDIO\n'
            'FILE "track03.bin" BINARY\n  TRACK 03 MODE1/2352\n',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/chdman" if name == "chdman" else None)
    monkeypatch.setattr(subprocess, "run", fake_run)

    dats = _FakeDats({
        sha1_t1: ("Sonic Adventure (USA)", "Redump - Sega - Dreamcast"),
        sha1_t3: ("Sonic Adventure (USA)", "Redump - Sega - Dreamcast"),
    })
    match, digest = chd_header.verify_cd_or_gd_chd(chd, dats)
    assert match.status == VERIFIED
    assert match.game == "Sonic Adventure (USA)"
    assert match.detail == "verified (data tracks)"
    assert digest["sha1"] == sha1_t1


# --- #662: Library Audit skips .cue/.gdi referenced tracks from Exact Duplicates ---

def test_662_audit_does_not_flag_sheet_referenced_tracks_as_duplicates(tmp_path: Path):
    lib = tmp_path / "library"
    dc = lib / "dc"
    g1 = dc / "Deep Fighter"
    g2 = dc / "Hidden & Dangerous"
    g1.mkdir(parents=True)
    g2.mkdir(parents=True)

    shared_audio = b"SHARED_REDUMP_AUDIO_TRACK" * 16
    (g1 / "track02.bin").write_bytes(shared_audio)
    (g1 / "Deep Fighter.gdi").write_text('3\n1 0 4 2352 deep_fighter_t01.bin 0\n2 450 0 2352 track02.bin 0\n', encoding="utf-8")
    (g2 / "track02.bin").write_bytes(shared_audio)
    (g2 / "Hidden & Dangerous.gdi").write_text('3\n1 0 4 2352 hidden_dangerous_t01.bin 0\n2 450 0 2352 track02.bin 0\n', encoding="utf-8")

    svc = ROMarr({"ROMARR_DATA": str(tmp_path / "data"), "ROMARR_LIBRARY_DIR": str(lib)}, defer_dats=True)
    svc.library = lib
    svc.dats = _FakeDats({})
    svc.audit_library("dc")
    for _ in range(100):
        if svc._audit_state.get("status") != "running":
            break
        time.sleep(0.05)
    assert svc._audit_state["status"] == "done"
    assert svc._audit_state["scanned"] >= 2
    assert svc._audit_state["duplicates"] == []
    assert svc._audit_state["shared_tracks"] >= 2


# --- #663: Dolphin verification distinguishes hash-no-DAT-match from tool failure/timeout ---

def test_663_dolphin_detailed_distinguishes_no_dat_match_from_timeout(tmp_path: Path, monkeypatch):
    rvz = tmp_path / "007 - Nightfire (USA).rvz"
    rvz.write_bytes(b"RVZ\x01" + b"\x00" * 64)
    digest = "a" * 40

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/dolphin-tool" if name == "dolphin-tool" else None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=f"SHA-1: {digest}\n", stderr=""),
    )
    match, reason, sha = compressatorium.verify_dolphin_image_detailed(rvz, _FakeDats({}))
    assert match is not None
    assert match.status == UNKNOWN
    assert reason == "hash computed, no DAT match"
    assert sha == digest

    def boom_timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 180))

    monkeypatch.setattr(subprocess, "run", boom_timeout)
    match2, reason2, sha2 = compressatorium.verify_dolphin_image_detailed(rvz, _FakeDats({}))
    assert match2 is None
    assert reason2 == "timeout"
    assert sha2 == ""


# --- #664: Igir failed run reports (and optionally cleans) leftover temp files ---

def test_664_failed_igir_run_reports_and_cleans_leftover_temps(tmp_path: Path, monkeypatch):
    out = tmp_path / "library" / "psp"
    out.mkdir(parents=True)
    inp = tmp_path / "in"
    inp.mkdir()

    def failing_igir(cmd, **kwargs):
        (out / "Crisis Core.iso.a1b2c3d4").write_bytes(b"partial")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="corrupt zip")

    monkeypatch.setattr(hub, "HOME", tmp_path / "hub-home")
    monkeypatch.setattr(hub, "igir_status", lambda: {"available": True, "binary": "/usr/bin/igir"})
    monkeypatch.setattr(subprocess, "run", failing_igir)
    monkeypatch.delenv("ROMARR_IGIR_CACHE", raising=False)

    res = hub.run_igir({
        "input_dirs": [str(inp)],
        "output_dir": str(out),
        "dat_dirs": [str(tmp_path / "dats")],
        "dry_run": False,
    })
    assert res["ok"] is False
    assert len(res.get("leftover_temps", [])) == 1
    assert "leftover temp file" in res.get("warning", "").lower()
    assert (out / "Crisis Core.iso.a1b2c3d4").exists()

    # With cleanup_leftovers=True, the leftover temp file is removed
    res2 = hub.run_igir({
        "input_dirs": [str(inp)],
        "output_dir": str(out),
        "dat_dirs": [str(tmp_path / "dats")],
        "dry_run": False,
        "cleanup_leftovers": True,
    })
    assert res2["ok"] is False
    assert len(res2.get("leftover_temps", [])) == 1
    assert not (out / "Crisis Core.iso.a1b2c3d4").exists()
