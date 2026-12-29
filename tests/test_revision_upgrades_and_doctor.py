"""Tests for the Revision Upgrade Engine and Library Doctor health analyzer."""

from __future__ import annotations

from romarr.library_doctor import scan_configured_libraries, scan_library_health
from romarr.revision_upgrades import (
    TIER_BAD_DUMP,
    TIER_BETA,
    TIER_PROTO,
    TIER_RETAIL,
    classify_release,
    compare_upgrade,
    scan_upgrade_candidates,
)


def test_classify_release_tiers_and_revisions():
    assert classify_release("Super Mario 64 (USA) [b1].z64").tier == TIER_BAD_DUMP
    assert classify_release("Zelda (USA) (Proto).z64").tier == TIER_PROTO
    assert classify_release("Metroid (USA) (Beta 2).sfc").tier == TIER_BETA
    r1 = classify_release("Ocarina of Time (USA) (Rev 1).z64")
    r2 = classify_release("Ocarina of Time (USA) (Rev 2).z64")
    assert r1.tier == TIER_RETAIL and r2.tier == TIER_RETAIL
    assert r2.revision > r1.revision


def test_compare_upgrade_beta_to_retail_and_rev_bumps():
    u1 = compare_upgrade("Chrono Trigger (USA) (Beta).sfc", "Chrono Trigger (USA).sfc")
    assert u1["upgrade"] is True
    assert "beta -> retail" in u1["reasons"][0]

    u2 = compare_upgrade("GoldenEye 007 (USA) (Rev A).z64", "GoldenEye 007 (USA) (Rev B).z64")
    assert u2["upgrade"] is True
    assert "Rev A -> Rev B" in u2["reasons"][0]

    downgrade = compare_upgrade("Super Metroid (USA).sfc", "Super Metroid (USA) (Proto).sfc")
    assert downgrade["upgrade"] is False


def test_scan_upgrade_candidates_reports_non_retail_games():
    res = scan_upgrade_candidates([
        {"id": "1", "name": "Star Fox 2 (Beta)", "file_name": "Star Fox 2 (USA) (Beta).sfc", "platform": "snes"},
        {"id": "2", "name": "Super Metroid", "file_name": "Super Metroid (USA).sfc", "platform": "snes"},
    ])
    assert res["scanned"] == 2
    assert res["upgradeable_count"] == 1
    assert res["opportunities"][0]["current_tier"] == "beta"


def test_library_doctor_detects_broken_cue_empty_files_duplicates_and_savings(tmp_path):
    psx = tmp_path / "psx"
    psx.mkdir()
    # Broken .cue pointing to missing .bin
    (psx / "BrokenGame.cue").write_text('FILE "MissingTrack.bin" BINARY\n  TRACK 01 MODE2/2352\n', encoding="utf-8")
    # Valid .cue + .bin
    (psx / "GoodGame.cue").write_text('FILE "GoodGame.bin" BINARY\n', encoding="utf-8")
    (psx / "GoodGame.bin").write_bytes(b"\x00" * (12 * 1024 * 1024))
    # Empty 0-byte file
    snes = tmp_path / "snes"
    snes.mkdir()
    (snes / "Corrupt.sfc").write_bytes(b"")
    # Duplicate multi-region titles
    (snes / "Super Metroid (USA).sfc").write_bytes(b"A" * 4096)
    (snes / "Super Metroid (Europe).sfc").write_bytes(b"B" * 4096)

    report = scan_library_health(tmp_path)
    assert report["ok"] is True
    assert report["summary"]["broken_cues"] == 1
    assert report["summary"]["empty_files"] == 1
    assert report["summary"]["duplicate_groups"] == 1
    assert report["summary"]["compressible_disc_count"] == 1
    assert report["summary"]["estimated_compression_savings_bytes"] > 0
    assert 0 <= report["health_score"] < 100


def test_library_doctor_preserves_multidisc_titles_and_normalizes_dotted_versions(tmp_path):
    psx = tmp_path / "psx"
    psx.mkdir()
    (psx / "Final Fantasy VII (USA) (Disc 1).chd").write_bytes(b"1" * 1024)
    (psx / "Final Fantasy VII (USA) (Disc 2).chd").write_bytes(b"2" * 1024)
    report = scan_library_health(tmp_path)
    assert report["summary"]["duplicate_groups"] == 0
    assert classify_release("Game (v1.0).rom").revision == classify_release("Game (v1.0.0).rom").revision


def test_doctor_respects_env_max_files_and_reports_truncation(tmp_path, monkeypatch):
    for i in range(12):
        p = tmp_path / "snes" / f"Game {i} (USA).sfc"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1024)
    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "10")
    res = scan_library_health(tmp_path)
    assert res["ok"] is True
    assert res["truncated"] is True
    assert res["total_files"] == 10
    assert res["max_files"] == 10

    monkeypatch.setenv("ROMARR_DOCTOR_MAX_FILES", "50")
    full = scan_library_health(tmp_path)
    assert full["truncated"] is False
    assert full["total_files"] == 12
    assert full["max_files"] == 50


def test_doctor_avoids_false_duplicates_for_folders_tracks_and_variant_tags(tmp_path):
    files = [
        "vic20/Clowns (Japan, USA) (En) (Joystick).a0",
        "vic20/Clowns (Japan, USA) (En) (Paddle).a0",
        "vic20/Cannonball Blitz (Japan, USA) (En)/Cannonball Blitz (Japan, USA) (En).a0",
        "vic20/Cannonball Blitz (Japan, USA) (En)/Cannonball Blitz (Japan, USA) (En).20",
        "gc/Pokemon Colosseum (USA).rvz",
        "gc/Pokemon Colosseum (USA) (Bonus Disc).rvz",
        "psx/Gran Turismo 2 (USA) (Arcade Mode) (Rev 1).chd",
        "psx/Gran Turismo 2 (USA) (Simulation Mode) (Rev 2).chd",
        "dreamcast/Deep Fighter (USA) (Disc 1)/Deep Fighter (USA) (Disc 1) (Track 01).bin",
        "dreamcast/Deep Fighter (USA) (Disc 1)/Deep Fighter (USA) (Disc 1) (Track 02).bin",
        "wii/Sonic The Hedgehog 2 (USA) (SMD) (Virtual Console).wad",
        "wii/Sonic The Hedgehog 2 (USA) (SMS) (Virtual Console).wad",
        "wii/Punch-Out!! (USA) (Rev 1).rvz",
        "wii/Punch-Out!! (USA) (NES) (Virtual Console).wad",
    ]
    for rel in files:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1024)

    res = scan_library_health(tmp_path)
    assert res["duplicate_groups"] == []
    assert res["health_score"] == 100

    # Real duplicate in the platform root (same game, different revision) is still caught
    (tmp_path / "snes").mkdir(exist_ok=True)
    (tmp_path / "snes" / "Super Mario World (USA).sfc").write_bytes(b"a" * 2048)
    (tmp_path / "snes" / "Super Mario World (USA) (Rev 1).sfc").write_bytes(b"b" * 2048)
    res2 = scan_library_health(tmp_path)
    assert len(res2["duplicate_groups"]) == 1
    assert res2["duplicate_groups"][0]["platform"] == "snes"
    assert res2["duplicate_groups"][0]["count"] == 2


def test_configured_doctor_scans_all_roots_without_double_counting(tmp_path):
    """Distinct and nested libraries retain their own findings, not duplicate totals."""
    first = tmp_path / "first"
    nested = first / "nested"
    second = tmp_path / "second"
    nested.mkdir(parents=True)
    second.mkdir()
    (first / "Game.nes").write_bytes(b"a")
    (nested / "Game.nes").write_bytes(b"b")
    (second / "Game.nes").write_bytes(b"c")
    (second / "empty.nes").touch()
    report = scan_configured_libraries([first, nested, second, first], max_files=10)
    assert report["ok"] and report["coverage_complete"]
    assert report["total_files"] == 4 and report["total_bytes"] == 3
    assert report["summary"]["duplicate_groups"] == 0
    assert report["empty_files"] == [str(second.resolve() / "empty.nes")]
    assert {row["files_checked"] for row in report["roots"]} == {1, 2}
    assert len(report["roots"]) == 3


def test_configured_doctor_retains_available_results_and_shared_limit(tmp_path):
    """Missing and budget-skipped roots never masquerade as empty healthy folders."""
    first, second, missing = (tmp_path / name for name in ("first", "second", "missing"))
    first.mkdir()
    second.mkdir()
    (first / "empty.nes").touch()
    (second / "Game.nes").write_bytes(b"two")
    report = scan_configured_libraries([first, missing, second], max_files=5)
    assert report["ok"] and not report["coverage_complete"]
    assert report["total_files"] == 2 and report["summary"]["empty_files"] == 1
    unavailable = next(row for row in report["roots"] if not row["ok"])
    assert unavailable["path"] == str(missing.absolute())
    assert unavailable["files_checked"] is None and unavailable["error"]
    limited = scan_configured_libraries([first, second], max_files=1)
    assert limited["total_files"] == 1 and limited["truncated"]
    assert not limited["coverage_complete"]
    assert limited["roots"][1]["files_checked"] is None
    assert limited["roots"][1]["error"] == "Scan limit reached."
    none = scan_configured_libraries([missing, tmp_path / "other"])
    assert not none["ok"] and not none["coverage_complete"]
    assert len(none["roots"]) == 2 and all(row["error"] for row in none["roots"])


def test_configured_doctor_root_permission_error_keeps_other_root(tmp_path, monkeypatch):
    """A directory-read refusal leaves other roots scannable and marks coverage partial."""
    from romarr import library_doctor

    denied, readable = tmp_path / "denied", tmp_path / "readable"
    denied.mkdir()
    readable.mkdir()
    (readable / "Game.nes").write_bytes(b"good")
    real_scandir = library_doctor._scoped_scandir

    def refuse_one_root(base, path, identity, **kwargs):
        """Simulate an OS-level permission error at the pinned root."""
        if path == denied.resolve():
            raise PermissionError("denied")
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", refuse_one_root)
    report = scan_configured_libraries([denied, readable])
    assert report["ok"] and not report["coverage_complete"]
    assert report["total_files"] == 1
    assert report["roots"][0]["ok"] is False
    assert report["roots"][0]["error"]
    assert report["roots"][1]["coverage_complete"]


def _configured_doctor_alias_view(tmp_path, monkeypatch):
    """Create two configured roots sharing a pinned physical subtree."""
    from romarr import library_doctor

    parent, alias = tmp_path / "parent", tmp_path / "alias"
    subtree = parent / "nested"
    subtree.mkdir(parents=True)
    alias.mkdir()
    (parent / "other.nes").write_bytes(b"other")
    (alias / "shared.nes").write_bytes(b"shared")
    alias_path, alias_id = library_doctor._verified_root(alias)
    real_scandir = library_doctor._scoped_scandir

    def scandir(base, path, identity, **kwargs):
        """Model the same pinned physical directory through its alternate name."""
        if path == subtree.resolve():
            return real_scandir(alias_path, alias_path, alias_id, **kwargs)
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", scandir)
    return parent, alias


def test_configured_doctor_excludes_alias_subtree_by_identity(tmp_path, monkeypatch):
    """An alternate mount path for a nested configured root counts its files once."""
    parent, alias = _configured_doctor_alias_view(tmp_path, monkeypatch)
    for roots in ([parent, alias], [alias, parent]):
        report = scan_configured_libraries(roots, max_files=3)
        assert report["ok"] and report["coverage_complete"]
        assert report["total_files"] == 2 and report["total_bytes"] == 11
        assert sum(row["files_checked"] for row in report["roots"]) == 2
        assert all(row["coverage_complete"] for row in report["roots"])


def test_configured_doctor_resolves_missing_entry_ids_in_enumerated_view(tmp_path, monkeypatch):
    """Complete Windows-style missing entry IDs from the actual pinned mount view."""
    import os
    from contextlib import contextmanager

    parent, alias = _configured_doctor_alias_view(tmp_path, monkeypatch)
    raw_scandir = os.scandir

    class MissingIdentityStat:
        """Omit the identity fields while preserving all other native metadata."""

        st_ino = st_dev = st_nlink = 0

        def __init__(self, info):
            """Wrap the original stat result without rebuilding its platform fields."""
            self._info = info

        def __getattr__(self, name):
            """Forward native stat fields, including Windows file attributes."""
            return getattr(self._info, name)

    class MissingIdentity:
        """Model stat metadata lacking the file identity on Windows."""

        def __init__(self, entry):
            """Keep the real entry and expose its name."""
            self.entry = entry
            self.name = entry.name

        def stat(self, *, follow_symlinks):
            """Return normal metadata except for the missing identity fields."""
            return MissingIdentityStat(self.entry.stat(follow_symlinks=follow_symlinks))

    @contextmanager
    def scandir_without_ids(path):
        """Return entries with the same identity omission as Windows scandir."""
        with raw_scandir(path) as entries:
            yield (MissingIdentity(entry) for entry in entries)

    monkeypatch.setattr(os, "scandir", scandir_without_ids)
    for roots in ([parent, alias], [alias, parent]):
        report = scan_configured_libraries(roots)
        assert report["coverage_complete"]
        assert report["total_files"] == 2 and report["total_bytes"] == 11


def test_configured_doctor_counts_shared_intermediate_directory_once(tmp_path, monkeypatch):
    """Two distinct roots can share a nested pinned directory without either root being an alias."""
    from romarr import library_doctor

    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        (root / "shared").mkdir(parents=True)
        (root / "shared" / "Game.nes").write_bytes(b"game")
        (root / "independent.nes").write_bytes(b"independent")
    first_path, first_identity = library_doctor._verified_root(first)
    second_path = second.resolve()
    real_scandir = library_doctor._scoped_scandir

    def alias_scandir(base, path, identity, **kwargs):
        # Both names enumerate the same pinned physical subtree, as with a bind mount.
        if path == second_path / "shared":
            return real_scandir(first_path, first_path / "shared", first_identity, **kwargs)
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", alias_scandir)
    for roots in ([first, second], [second, first]):
        report = scan_configured_libraries(roots, max_files=4)
        assert report["ok"] and report["coverage_complete"]
        assert report["total_files"] == 3
        assert report["total_bytes"] == len(b"game") + 2 * len(b"independent")
        assert [row["files_checked"] for row in report["roots"]] == [2, 1]


def test_nested_root_keeps_parent_platform_and_game_unit(tmp_path):
    """Configured platform folders must not change an existing multi-file game unit."""
    platform = tmp_path / "vic20"
    game = platform / "Cannonball Blitz (Japan, USA) (En)"
    game.mkdir(parents=True)
    for suffix in ("a0", "20"):
        (game / f"Cannonball Blitz (Japan, USA) (En).{suffix}").write_bytes(b"x" * 1024)
    assert scan_library_health(tmp_path)["duplicate_groups"] == []
    for roots in ([tmp_path, platform], [platform, tmp_path]):
        result = scan_configured_libraries(roots)
        assert result["coverage_complete"] and result["total_files"] == 2
        assert result["duplicate_groups"] == []


def test_configured_doctor_retains_readable_alias_after_denied_root(tmp_path, monkeypatch):
    """A failed first name for a directory must not discard another usable name."""
    from romarr import library_doctor

    denied, readable = tmp_path / "denied", tmp_path / "readable"
    denied.mkdir()
    readable.mkdir()
    (readable / "Game.nes").write_bytes(b"good")
    real_verify = library_doctor._verified_root
    real_scandir = library_doctor._scoped_scandir
    _, readable_id = real_verify(readable)

    def verify(root):
        path, identity = real_verify(root)
        return (path, readable_id) if path == denied.resolve() else (path, identity)

    def scandir(base, path, identity, **kwargs):
        if path == denied.resolve():
            raise PermissionError("denied")
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_verified_root", verify)
    monkeypatch.setattr(library_doctor, "_scoped_scandir", scandir)
    for roots in ([denied, readable], [readable, denied]):
        result = scan_configured_libraries(roots)
        assert result["ok"] and result["total_files"] == 1
        assert not result["coverage_complete"]
        assert {row["path"] for row in result["roots"]} == {str(denied.resolve()), str(readable.resolve())}



def test_configured_doctor_counts_distinct_submount_views(tmp_path, monkeypatch):
    """Same parent identity can expose different descendants through a bind mount."""
    from romarr import library_doctor

    first, second = tmp_path / "a", tmp_path / "b"
    for root in (first, second):
        (root / "shared" / "sub").mkdir(parents=True)
    (first / "shared" / "common.nes").write_bytes(b"common")
    (first / "shared" / "sub" / "extra.nes").write_bytes(b"extra")
    first_path, first_identity = library_doctor._verified_root(first)
    second_path = second.resolve()
    real_scandir = library_doctor._scoped_scandir

    def alias_scandir(base, path, identity, **kwargs):
        """Both parent views enumerate the same directory; their submounts differ."""
        if path == second_path / "shared":
            return real_scandir(first_path, first_path / "shared", first_identity, **kwargs)
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", alias_scandir)
    for roots in ([first, second], [second, first]):
        report = scan_configured_libraries(roots, max_files=3)
        assert report["ok"] and report["coverage_complete"]
        assert report["total_files"] == 2 and report["total_bytes"] == 11
        assert sum(row["files_checked"] for row in report["roots"]) == 2


def test_configured_doctor_checks_descriptor_in_each_mount_view(tmp_path, monkeypatch):
    """One physical descriptor can see different tracks through different mount views."""
    import os

    from romarr import library_doctor

    first, second = tmp_path / "a", tmp_path / "b"
    for root in (first, second):
        (root / "shared" / "sub").mkdir(parents=True)
    cue = first / "shared" / "Game.cue"
    cue.write_text('FILE "sub/track.bin" BINARY\n', encoding="utf-8")
    os.link(cue, second / "shared" / "Game.cue")
    with (first / "shared" / "sub" / "track.bin").open("wb") as stream:
        stream.truncate(20 * 1024 * 1024)
    first_path, first_identity = library_doctor._verified_root(first)
    second_path = second.resolve()
    real_scandir = library_doctor._scoped_scandir

    def alias_scandir(base, path, identity, **kwargs):
        """Model a common directory with different submounts."""
        if path == second_path / "shared":
            return real_scandir(first_path, first_path / "shared", first_identity, **kwargs)
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", alias_scandir)
    for roots in ([first, second], [second, first]):
        report = scan_configured_libraries(roots)
        assert report["coverage_complete"]
        assert report["total_files"] == 2
        assert report["total_bytes"] == cue.stat().st_size + 20 * 1024 * 1024
        assert report["broken_cues"] == [{
            "cue": str(second_path / "shared" / "Game.cue"),
            "missing_tracks": ["sub/track.bin"],
        }]
        assert report["summary"]["compressible_disc_count"] == 1
        assert report["summary"]["estimated_compression_savings_bytes"] == 10 * 1024 * 1024
        assert report["compressible_discs"][0]["path"] == str(first_path / "shared" / "Game.cue")

    # Both views now resolve complete, but distinct, tracks. Do not choose
    # between their different payload sets for one physical descriptor.
    with (second / "shared" / "sub" / "track.bin").open("wb") as stream:
        stream.truncate(30 * 1024 * 1024)
    for roots in ([first, second], [second, first]):
        report = scan_configured_libraries(roots)
        assert report["coverage_complete"] and not report["broken_cues"]
        assert report["total_files"] == 3
        assert report["summary"]["compressible_disc_count"] == 0
        assert report["compressible_discs"] == []


def test_configured_doctor_keeps_duplicate_groups_across_nested_roots(tmp_path):
    """Splitting a parent scan at a configured child does not hide duplicates."""
    parent, unrelated = tmp_path / "library", tmp_path / "unrelated"
    nested = parent / "nes" / "alternate"
    nested.mkdir(parents=True)
    (unrelated / "nes").mkdir(parents=True)
    first = parent / "nes" / "Game (USA).nes"
    second = nested / "Game (Europe).nes"
    for path in (first, second, unrelated / "nes" / "Game (Japan).nes"):
        path.write_bytes(b"x" * 1024)
    baseline = scan_library_health(parent)
    assert baseline["summary"]["duplicate_groups"] == 1
    for roots in ([parent, nested, unrelated], [unrelated, nested, parent]):
        report = scan_configured_libraries(roots)
        assert report["coverage_complete"] and report["total_files"] == 3
        assert report["summary"]["duplicate_groups"] == 1
        assert report["summary"]["duplicate_reclaimable_bytes"] == 1024
        assert set(report["duplicate_groups"][0]["files"]) == {
            str(first.resolve()), str(second.resolve()),
        }
        assert report["health_score"] == baseline["health_score"]


def test_doctor_counts_all_duplicate_groups_before_display_cap(tmp_path):
    """The summary and savings describe all groups, not just the display prefix."""
    root = tmp_path / "library"
    platform = root / "nes"
    platform.mkdir(parents=True)
    for i in range(201):
        for region in ("USA", "Europe"):
            (platform / f"Game {i} ({region}).nes").write_bytes(b"xx")
    for result in (scan_library_health(root), scan_configured_libraries([root, platform])):
        assert result["coverage_complete"]
        assert result["summary"]["duplicate_groups"] == 201
        assert result["summary"]["duplicate_reclaimable_bytes"] == 402
        assert len(result["duplicate_groups"]) == 200


def test_doctor_deduplicates_identical_broken_cues_across_views(tmp_path, monkeypatch):
    """Repeated named descriptors with identical missing tracks count once."""
    import os

    from romarr import library_doctor

    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    cue = first / "Game.cue"
    cue.write_text('FILE "missing.bin" BINARY\n', encoding="utf-8")
    os.link(cue, second / "Game.cue")
    first_path, first_identity = library_doctor._verified_root(first)
    second_path = second.resolve()
    real_scandir = library_doctor._scoped_scandir

    def alias_scandir(base, path, identity, **kwargs):
        """Expose the same named descriptor through a second view."""
        if path == second_path:
            return real_scandir(first_path, first_path, first_identity, **kwargs)
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", alias_scandir)
    for roots in ([first, second], [second, first]):
        report = scan_configured_libraries(roots)
        assert report["coverage_complete"] and report["total_files"] == 1
        assert report["summary"]["broken_cues"] == 1
        assert report["health_score"] == 90
        assert report["broken_cues"][0]["missing_tracks"] == ["missing.bin"]
        assert report["broken_cues"][0]["cue"] == str(first_path / "Game.cue")


def test_doctor_nested_root_preserves_enclosing_descriptor_scope(tmp_path):
    """A configured child can reference tracks within its verified parent library."""
    library = tmp_path / "library"
    disc = library / "psx" / "disc"
    disc.mkdir(parents=True)
    cue = disc / "Game.cue"
    cue.write_text('FILE "../track.bin" BINARY\n', encoding="utf-8")
    for roots in ([library, disc], [disc, library]):
        result = scan_configured_libraries(roots)
        assert result["coverage_complete"]
        assert result["broken_cues"] == [{
            "cue": str(cue.resolve()), "missing_tracks": ["../track.bin"],
        }]
    (disc.parent / "track.bin").write_bytes(b"track")
    for roots in ([library, disc], [disc, library]):
        result = scan_configured_libraries(roots)
        assert result["coverage_complete"]
        assert result["summary"]["broken_cues"] == 0
    cue.write_text('FILE "../../../outside.bin" BINARY\n', encoding="utf-8")
    (tmp_path / "outside.bin").write_bytes(b"outside")
    result = scan_configured_libraries([library, disc])
    assert not result["coverage_complete"]
    assert result["summary"]["broken_cues"] == 0


def test_doctor_classifies_shared_file_in_each_mount_view(tmp_path, monkeypatch):
    """A shared named file must participate in both views' duplicate checks."""
    import os

    from romarr import library_doctor

    first, second = tmp_path / "a", tmp_path / "b"
    for root in (first, second):
        (root / "nes" / "alternate").mkdir(parents=True)
    common = first / "nes" / "Game (USA).nes"
    common.write_bytes(b"common")
    os.link(common, second / "nes" / common.name)
    alternate = second / "nes" / "alternate" / "Game (Europe).nes"
    alternate.write_bytes(b"alt")
    first_path, first_identity = library_doctor._verified_root(first)
    second_path = second.resolve()
    real_scandir = library_doctor._scoped_scandir
    same_alternate = False

    def alias_scandir(base, path, identity, **kwargs):
        """Both roots expose the same named file, but mount views may differ."""
        if path == second_path / "nes":
            return real_scandir(first_path, first_path / "nes", first_identity, **kwargs)
        if same_alternate and path == second_path / "nes" / "alternate":
            return real_scandir(first_path, first_path / "nes" / "alternate", first_identity, **kwargs)
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", alias_scandir)
    for roots in ([first, second], [second, first]):
        result = scan_configured_libraries(roots)
        assert result["coverage_complete"] and result["total_files"] == 2
        assert result["total_bytes"] == 9
        assert result["summary"]["duplicate_groups"] == 1
        assert result["summary"]["duplicate_reclaimable_bytes"] == 3
        assert set(result["duplicate_groups"][0]["files"]) == {
            str(second_path / "nes" / common.name), str(alternate.resolve()),
        }
    os.link(alternate, first_path / "nes" / "alternate" / alternate.name)
    same_alternate = True
    for roots in ([first, second], [second, first]):
        result = scan_configured_libraries(roots)
        assert result["coverage_complete"] and result["total_files"] == 2
        assert result["summary"]["duplicate_groups"] == 1
        assert result["summary"]["duplicate_reclaimable_bytes"] == 3


def test_doctor_shared_directory_uses_one_duplicate_unit_classification(tmp_path, monkeypatch):
    """The same physical directory has one unit interpretation across all root orders."""
    import itertools
    import os

    from romarr import library_doctor

    parent = tmp_path / "library"
    platform = parent / "nes"
    alias = platform / "alias"
    for folder in (platform / "x", alias / "x", alias / "alias"):
        folder.mkdir(parents=True)
    for region in ("USA", "Europe"):
        path = platform / f"Game ({region}).nes"
        path.write_bytes(b"x" * 1024)
        os.link(path, alias / path.name)
    (platform / "x" / "Game (Japan).nes").write_bytes(b"x" * 1024)
    platform_path, platform_id = library_doctor._verified_root(platform)
    alias_path = alias.resolve()
    real_scandir = library_doctor._scoped_scandir

    def alias_scandir(base, path, identity, **kwargs):
        """Model the same named entries through a nested mount view."""
        if path == alias_path:
            return real_scandir(platform_path, platform_path, platform_id, **kwargs)
        return real_scandir(base, path, identity, **kwargs)

    monkeypatch.setattr(library_doctor, "_scoped_scandir", alias_scandir)
    for roots in itertools.permutations((parent, platform, alias)):
        report = scan_configured_libraries(list(roots))
        assert report["coverage_complete"] and report["total_files"] == 3
        assert report["summary"]["duplicate_groups"] == 1
        assert report["summary"]["duplicate_reclaimable_bytes"] == 2048
        assert report["duplicate_groups"][0]["count"] == 3
