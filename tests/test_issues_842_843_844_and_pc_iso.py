"""Regression tests for Issues #842, #843, #844, and Dreamcast PC/ISO (4020) on NZBGeek."""
from __future__ import annotations

import zipfile

from romarr import collections, dat, platforms, selection, soundtracks
from romarr.library import import_rom
from romarr.selection import Release, judge


def test_issue_842_unlicensed_exclude_reads_rom_filename_tags():
    """No-Intro aftermarket/unlicensed tags on the ROM filename must be excluded."""
    clrmame = (
        'clrmamepro (\n'
        '    name "Nintendo - Game Boy"\n'
        '    version "2026-12-27"\n'
        ')\n'
        'game (\n'
        '    name "Adulting! (World) (v2.0)"\n'
        '    rom ( name "Adulting! (World) (v2.0) (Aftermarket) (Unl).gb" size 32768 crc 11111111 )\n'
        ')\n'
        'game (\n'
        '    name "Tetris (World) (Rev 1)"\n'
        '    rom ( name "Tetris (World) (Rev 1).gb" size 32768 crc 22222222 )\n'
        ')\n'
    )
    loaded = dat.parse_dat(clrmame)
    policy = collections.Policy(
        regions=("usa", "world", "europe"),
        one_game_one_rom=True,
        region_mode="strict",
        exclude=frozenset({"proto", "beta", "debug", "promo", "demo", "hack", "translation", "unlicensed"}),
    )
    plan = collections.build_plan(loaded, {}, policy)
    names = [t.name for t in plan.titles]
    assert names == ["Tetris (World) (Rev 1)"]
    assert plan.excluded == 1

    # Also verify non-1G1R mode and preferred_languages mode exclude ROM-tagged aftermarket titles.
    plan_all = collections.build_plan(
        loaded, {},
        collections.Policy(regions=("usa", "world"), one_game_one_rom=False, exclude=frozenset({"unlicensed"})),
    )
    assert [t.name for t in plan_all.titles] == ["Tetris (World) (Rev 1)"]
    assert plan_all.excluded == 1

    plan_lang = collections.build_plan(
        loaded, {},
        collections.Policy(
            regions=("usa", "world"),
            one_game_one_rom=True,
            preferred_languages=("en",),
            exclude=frozenset({"unlicensed"}),
        ),
    )
    assert [t.name for t in plan_lang.titles] == ["Tetris (World) (Rev 1)"]
    assert plan_lang.excluded == 1


def test_issue_843_c64_accepts_nib_and_g64_on_import(tmp_path):
    """Commodore 64 platform must accept No-Intro (PP) .nib and .g64 disk images."""
    c64 = platforms.resolve("c64")
    assert c64 is not None
    assert ".nib" in c64.extensions
    assert ".g64" in c64.extensions

    zpath = tmp_path / "Menace (USA, Europe).zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Menace (USA, Europe) (Side 1).nib", b"MNIB-1541-RAW" + b"\x00" * 4096)
        zf.writestr("Menace (USA, Europe) (Side 2).nib", b"MNIB-1541-RAW" + b"\x01" * 4096)

    lib_root = tmp_path / "roms"
    lib_root.mkdir()
    results = import_rom(zpath, c64, lib_root)
    assert results and all(r.ok for r in results), [r.reason for r in results]
    imported_files = sorted(p.name for p in lib_root.rglob("*.nib"))
    assert len(imported_files) == 2

    g64_path = tmp_path / "Turrican (Europe).g64"
    g64_path.write_bytes(b"GCR-1541" + b"\x00" * 4096)
    g64_results = import_rom(g64_path, c64, lib_root)
    assert g64_results and g64_results[0].ok, [r.reason for r in g64_results]


def test_issue_844_soundtrack_multipart_encodes_utf8(tmp_path):
    """Accented track filenames must be UTF-8 encoded in _Multipart body for RomM."""
    track = tmp_path / "01 Café Crème.mp3"
    payload = b"ID3\x03\x00" + b"\x00" * 32
    track.write_bytes(payload)

    body = soundtracks._Multipart("01 Café Crème.mp3", str(track), len(payload), "testboundary")
    # Must decode strictly as UTF-8 (what RomM's streaming_form_data expects), never raw latin-1 0xe9.
    decoded_head = body.head.decode("utf-8")
    assert 'filename="01 Café Crème.mp3"' in decoded_head
    assert b"\xe9" not in body.head
    assert len(body) == len(body.head) + len(payload) + len(body.tail)


def test_console_releases_in_pc_iso_and_pc_games_require_explicit_platform_evidence():
    """Console/computer releases filed under PC (4000), PC/ISO (4020), or PC/Games (4050)
    are accepted across platforms when the title proves the platform, while generic PC
    releases and PC scene/repack releases are still rejected.
    """
    dc = platforms.resolve("dc")
    ps2 = platforms.resolve("ps2")
    gc = platforms.resolve("ngc")
    saturn = platforms.resolve("saturn")
    dos = platforms.resolve("dos")
    assert all(p is not None for p in (dc, ps2, gc, saturn, dos))

    # Dreamcast under 4020 (PC/ISO) and 4050 (PC/Games) with explicit Dreamcast name or .gdi.
    assert judge(Release("Sonic Adventure (USA) [Dreamcast]", 650 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/1", "usenet"), "Sonic Adventure", dc).points > 0
    assert judge(Release("Shenmue (USA) (Disc 1).gdi", 900 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/2", "usenet"), "Shenmue", dc).points > 0
    assert judge(Release("Crazy Taxi (USA) [Dreamcast]", 300 * 1024 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/3", "usenet"), "Crazy Taxi", dc).points > 0

    # Other consoles/computers under PC/ISO (4020) and PC/Games (4050) with explicit evidence.
    assert judge(Release("Gran Turismo 4 (USA) [PS2].iso", 3 * 1024 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/4", "usenet"), "Gran Turismo 4", ps2).points > 0
    assert judge(Release("Super Mario Sunshine (USA).rvz", 1200 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/5", "usenet"), "Super Mario Sunshine", gc).points > 0
    assert judge(Release("Panzer Dragoon Saga [Saturn].chd", 800 * 1024 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/6", "usenet"), "Panzer Dragoon Saga", saturn).points > 0
    assert judge(Release("Doom (1993) [MS-DOS].zip", 20 * 1024 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/7", "usenet"), "Doom", dos).points > 0

    # Generic PC ISOs in 4020 or 4050 WITHOUT explicit console evidence MUST still be rejected.
    assert judge(Release("Sonic Adventure (USA).iso", 650 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/8", "usenet"), "Sonic Adventure", dc).points < 0
    assert judge(Release("Sonic Adventure (USA).iso", 650 * 1024 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/9", "usenet"), "Sonic Adventure", dc).points < 0
    assert judge(Release("Gran Turismo 4 (USA).iso", 3 * 1024 * 1024 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/10", "usenet"), "Gran Turismo 4", ps2).points < 0

    # PC scene/repack releases in 4020/4050 MUST still be rejected even if title names a console.
    assert judge(Release("Sonic Adventure Dreamcast Collection-CODEX", 650 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/11", "usenet"), "Sonic Adventure", dc).points < 0
    assert judge(Release("Sonic Adventure Dreamcast FitGirl Repack", 650 * 1024 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/12", "usenet"), "Sonic Adventure", dc).points < 0

    # Console .exe releases remain blocked, while MS-DOS .exe is allowed (never disguised .iso.exe).
    assert judge(Release("Sonic Adventure [Dreamcast].exe", 650 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/13", "usenet"), "Sonic Adventure", dc).points < 0
    assert judge(Release("Sonic Adventure [Dreamcast].gdi.exe", 650 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/14", "usenet"), "Sonic Adventure", dc).points < 0

    # .pkg alone in PC/ISO is ambiguous with macOS installers, and _PC_REPACKERS like xatab are refused.
    ps3 = platforms.resolve("ps3")
    assert ps3 is not None
    assert judge(Release("Demon's Souls (USA).pkg", 5 * 1024 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/15", "usenet"), "Demon's Souls", ps3).points < 0
    assert judge(Release("Sonic Adventure [Dreamcast] RePack by xatab", 650 * 1024 * 1024, 0, (4020,), "https://api.nzbgeek.info/getnzb/16", "usenet"), "Sonic Adventure", dc).points < 0

    # Ambiguous shared .nib extension in category 4050 must not infer Windows,
    # while generic disc image .img in 4050 still infers Windows.
    nib_rel = Release("Karateka (USA).nib", 256 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/17", "usenet")
    assert selection.infer_platform(nib_rel) is None
    img_rel = Release("Half-Life (USA).img", 700 * 1024 * 1024, 0, (4050,), "https://api.nzbgeek.info/getnzb/18", "usenet")
    assert selection.infer_platform(img_rel).slug == "win"

    # Requested-title exemption: "Rune Factory" in PC/ISO (4020) for NDS passes despite scene group RUNE,
    # while an extra scene marker ("Rune Factory [NDS]-RUNE" or "-CODEX") is still refused.
    nds = platforms.resolve("nds")
    assert nds is not None
    assert judge(Release("Rune Factory (USA) [NDS].nds", 64 * 1024 * 1024, 0, (4020,), "u_rf1", "usenet"), "Rune Factory", nds).points > 0
    assert judge(Release("Rune Factory (USA) [NDS]-CODEX", 64 * 1024 * 1024, 0, (4020,), "u_rf2", "usenet"), "Rune Factory", nds).points < 0


def test_frozen_ranking_pc_iso_and_foreign_platform_conflicts():
    """Exact ranking over frozen real-world titles: single-title Dreamcast wins over
    compilations/PC/repacks, and [3DO] / (Apple II) / [ZX Spectrum] foreign labels are refused.
    """
    dc = platforms.resolve("dc")
    psx = platforms.resolve("psx")
    c64 = platforms.resolve("c64")
    assert dc is not None and psx is not None and c64 is not None

    dc_candidates = [
        Release("Sonic Adventure (USA) [Dreamcast].gdi", 700 * 1024 * 1024, 0, (4020,), "u1", "usenet"),
        Release("Sonic Adventure (USA) [Dreamcast]", 700 * 1024 * 1024, 0, (4020,), "u2", "usenet"),
        Release("Sonic Adventure + Sonic Adventure 2 Collection [Dreamcast]", 1400 * 1024 * 1024, 0, (4020,), "u3", "usenet"),
        Release("Sonic Adventure (USA).iso", 700 * 1024 * 1024, 0, (4020,), "u4", "usenet"),
        Release("Sonic Adventure Dreamcast Collection-CODEX", 700 * 1024 * 1024, 0, (4020,), "u5", "usenet"),
    ]
    ranked_dc = sorted(dc_candidates, key=lambda r: judge(r, "Sonic Adventure", dc).points, reverse=True)
    assert [r.title for r in ranked_dc[:2]] == [
        "Sonic Adventure (USA) [Dreamcast].gdi",
        "Sonic Adventure (USA) [Dreamcast]",
    ]
    assert judge(ranked_dc[0], "Sonic Adventure", dc).points > judge(ranked_dc[1], "Sonic Adventure", dc).points > 0
    assert judge(dc_candidates[2], "Sonic Adventure", dc).points < judge(dc_candidates[1], "Sonic Adventure", dc).points
    assert judge(dc_candidates[3], "Sonic Adventure", dc).points < 0
    assert judge(dc_candidates[4], "Sonic Adventure", dc).points < 0

    # [3DO] .chd on PlayStation request must be refused while real PS1 .chd wins.
    ps1_good = Release("Road Rash (USA).chd", 400 * 1024 * 1024, 0, (1000,), "p1", "usenet")
    ps1_3do = Release("Road Rash (USA) [3DO].chd", 400 * 1024 * 1024, 0, (4020,), "p2", "usenet")
    assert judge(ps1_good, "Road Rash", psx).points > 0
    assert judge(ps1_3do, "Road Rash", psx).points < 0

    # (Apple II) .nib and [ZX Spectrum] .tap on C64 request must be refused while C64 passes.
    c64_good = Release("Menace (USA, Europe).nib", 340 * 1024, 0, (1000,), "c1", "usenet")
    c64_apple2 = Release("Menace (USA) (Apple II).nib", 340 * 1024, 0, (1000,), "c2", "usenet")
    assert judge(c64_good, "Menace", c64).points > 0
    assert judge(c64_apple2, "Menace", c64).points < 0

    c64_tap = Release("Manic Miner (Europe).tap", 64 * 1024, 0, (1000,), "c3", "usenet")
    c64_zxs = Release("Manic Miner (Europe) [ZX Spectrum].tap", 64 * 1024, 0, (4020,), "c4", "usenet")
    assert judge(c64_tap, "Manic Miner", c64).points > 0
    assert judge(c64_zxs, "Manic Miner", c64).points < 0
