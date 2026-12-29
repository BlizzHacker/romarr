"""Library Doctor estimates require a complete, scan-wide view of disc ownership."""
from pathlib import Path

from romarr.library_doctor import scan_configured_libraries, scan_library_health

MIB = 1024 * 1024


def _disc_file(path: Path, size: int) -> Path:
    """Create a sparse local fixture without allocating a real disc image."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        stream.truncate(size)
    return path


def test_cue_tracks_in_another_directory_do_not_look_like_duplicates(tmp_path):
    """A descriptor owns its tracks even if their directory is scanned first."""
    platform = tmp_path / "psx"
    first = _disc_file(platform / "Game (USA).bin", 6 * MIB)
    second = _disc_file(platform / "Game (Europe).bin", 6 * MIB)
    descriptor = platform / "sets" / "Game.cue"
    descriptor.parent.mkdir()
    descriptor.write_text(f'FILE "../{first.name}" BINARY\nFILE "../{second.name}" BINARY\n')
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["duplicate_groups"] == 0
    # Conversion correctly rejects a sheet that references outside its own folder.
    assert result["summary"]["compressible_disc_count"] == 0
    assert result["summary"]["estimated_compression_savings_bytes"] == 0


def test_cue_can_own_tracks_in_a_distinct_configured_root(tmp_path):
    """Cross-root references remain within explicitly verified libraries."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    a = _disc_file(second / "Game (USA).bin", 6 * MIB)
    b = _disc_file(second / "Game (Europe).bin", 6 * MIB)
    cue = first / "Game.cue"
    cue.write_text(f'FILE "../second/{a.name}" BINARY\nFILE "../second/{b.name}" BINARY\n')
    for roots in ([first, second], [second, first]):
        report = scan_configured_libraries(roots)
        assert report["coverage_complete"]
        assert report["summary"]["duplicate_groups"] == 0
        assert report["summary"]["compressible_disc_count"] == 0
        assert report["summary"]["estimated_compression_savings_bytes"] == 0


def test_shared_disc_tracks_are_not_counted_twice(tmp_path):
    """Two different descriptors using the same track are not independent savings."""
    _disc_file(tmp_path / "track.bin", 20 * MIB)
    for name in ("First", "Second"):
        (tmp_path / f"{name}.cue").write_text('FILE "track.bin" BINARY\n')
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["compressible_disc_count"] == 0
    assert result["summary"]["estimated_compression_savings_bytes"] == 0


def test_gdi_descriptor_is_one_disc_and_playlist_is_not_another(tmp_path):
    """A playlist references discs rather than creating another compression unit."""
    _disc_file(tmp_path / "track01.bin", 6 * MIB)
    _disc_file(tmp_path / "track02.raw", 6 * MIB)
    (tmp_path / "Game.gdi").write_text("2\n1 0 4 2352 track01.bin 0\n2 100 0 2352 track02.raw 0\n")
    (tmp_path / "Game.m3u").write_text("Game.gdi\n")
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["compressible_disc_count"] == 1
    assert result["summary"]["compressible_bytes"] == 12 * MIB
    assert result["compressible_discs"][0]["path"] == "Game.gdi"


def test_gdi_blank_lines_do_not_change_disc_ownership_or_estimate(tmp_path):
    """Conversion ignores blank lines before, between, and after GDI records."""
    _disc_file(tmp_path / "track.bin", 20 * MIB)
    gdi = tmp_path / "Game.gdi"
    for contents in ("1\n1 0 4 2352 track.bin 0\n", " \n\n1\n \n1 0 4 2352 track.bin 0\n\n"):
        gdi.write_text(contents)
        result = scan_library_health(tmp_path)
        assert result["coverage_complete"]
        assert result["summary"]["compressible_disc_count"] == 1
        assert result["summary"]["compressible_bytes"] == 20 * MIB
        assert result["summary"]["estimated_compression_savings_bytes"] == 10 * MIB
    gdi.write_text("\n2\n1 0 4 2352 track.bin 0\n")
    assert not scan_library_health(tmp_path)["coverage_complete"]


def test_incomplete_ownership_is_not_a_zero_or_reliable_estimate(tmp_path):
    """An unscanned root could contain descriptors that own previously seen files."""
    readable = tmp_path / "readable"
    _disc_file(readable / "Game (USA).bin", 20 * MIB)
    _disc_file(readable / "Game (Europe).bin", 20 * MIB)
    result = scan_configured_libraries([readable, tmp_path / "missing"])
    assert result["ok"] and not result["coverage_complete"]
    assert result["total_files"] == 2
    assert result["summary"]["duplicate_groups"] is None
    assert result["summary"]["duplicate_reclaimable_bytes"] is None
    assert result["summary"]["compressible_disc_count"] is None
    assert result["summary"]["estimated_compression_savings_bytes"] is None
    assert result["duplicate_groups"] == result["compressible_discs"] == []


def test_broken_disc_does_not_offer_its_present_track_for_compression(tmp_path):
    """Keep the broken CUE finding; do not estimate a partial disc's savings."""
    _disc_file(tmp_path / "present.bin", 20 * MIB)
    (tmp_path / "Game.cue").write_text('FILE "present.bin" BINARY\nFILE "missing.bin" BINARY\n')
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["broken_cues"] == 1
    assert result["summary"]["compressible_disc_count"] == 0


def test_malformed_descriptor_does_not_allow_unverified_estimates(tmp_path):
    """A nonempty descriptor with an unparsed declaration makes ownership uncertain."""
    _disc_file(tmp_path / "track.bin", 20 * MIB)
    (tmp_path / "Game.cue").write_text("FILE\n")
    result = scan_library_health(tmp_path)
    assert not result["coverage_complete"]
    assert result["summary"]["compressible_disc_count"] is None
    assert result["compressible_discs"] == []


def test_hardlinked_images_do_not_promise_reclaimable_storage(tmp_path):
    """An independently compressible name may still share its original storage."""
    import os
    image = _disc_file(tmp_path / "Game.iso", 20 * MIB)
    os.link(image, tmp_path / "Other.iso")
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["compressible_disc_count"] == 0
    assert result["summary"]["estimated_compression_savings_bytes"] == 0


def test_cross_root_reference_cannot_collapse_link_components(tmp_path):
    """Never accept a lexical path that would traverse an unverified link."""
    import pytest
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    _disc_file(second / "track.bin", 20 * MIB)
    link = first / "link"
    try:
        link.symlink_to(second, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable: {exc}")
    (first / "Game.cue").write_text('FILE "link/../../second/track.bin" BINARY\n')
    result = scan_configured_libraries([first, second])
    assert not result["coverage_complete"]
    assert result["summary"]["compressible_disc_count"] is None


def test_valid_cue_with_nested_tracks_is_one_conversion_candidate(tmp_path):
    """A complete sheet in Conversion's supported shape aggregates its small tracks."""
    from romarr.format_scan import scan
    _disc_file(tmp_path / "tracks" / "Game (USA).bin", 6 * MIB)
    _disc_file(tmp_path / "tracks" / "Game (Europe).bin", 6 * MIB)
    cue = tmp_path / "Game.cue"
    cue.write_text('FILE "tracks\\Game (USA).bin" BINARY\nFILE "tracks\\Game (Europe).bin" BINARY\n')
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["duplicate_groups"] == 0
    assert result["summary"]["compressible_disc_count"] == 1
    assert result["summary"]["compressible_bytes"] == 12 * MIB
    assert result["summary"]["estimated_compression_savings_bytes"] == 6 * MIB
    assert result["compressible_discs"][0]["path"] == "Game.cue"
    units = scan(tmp_path).units
    assert len(units) == 1 and units[0].primary == cue and not units[0].problems
    assert len(units[0].payload) == 3


def test_loose_unsupported_images_are_not_reported_as_eligible(tmp_path):
    """Match the existing Conversion source contract, not an extension-only guess."""
    for suffix in ("bin", "img", "mdf", "nrg", "iso", "nkit.iso"):
        _disc_file(tmp_path / f"Game.{suffix}", 20 * MIB)
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["compressible_disc_count"] == 1
    assert result["compressible_discs"][0]["path"] == "Game.iso"
    assert result["summary"]["compression_review_file_count"] == 4
    assert result["summary"]["estimated_compression_savings_bytes"] == int(20 * MIB * 0.45)
    assert {row["path"]: row["size_bytes"] for row in result["compression_review_files"]} == {
        f"Game.{suffix}": 20 * MIB for suffix in ("bin", "img", "mdf", "nrg")
    }


def test_format_review_excludes_owned_tracks_and_withholds_partial_results(tmp_path):
    """A track never appears as another disc or a review file across configured roots."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    _disc_file(first / "track.BIN", 20 * MIB)
    second.mkdir()
    (second / "Game.cue").write_text('FILE "../first/track.BIN" BINARY\n')
    image = _disc_file(first / "raw.IMG", 20 * MIB)
    for roots in ([first, second], [second, first]):
        result = scan_configured_libraries(roots)
        assert result["coverage_complete"]
        assert result["summary"]["compression_review_file_count"] == 1
        assert result["summary"]["compressible_disc_count"] == 0
        assert result["compression_review_files"] == [{"path": str(image), "size_bytes": 20 * MIB}]
    result = scan_configured_libraries([first, tmp_path / "missing"])
    assert not result["coverage_complete"]
    assert result["summary"]["compression_review_file_count"] is None
    assert result["compression_review_files"] == []


def test_format_review_is_bounded_without_losing_total(tmp_path):
    """The review examples are capped, while the actual number is preserved."""
    for index in range(201):
        _disc_file(tmp_path / f"Image {index:03}.nrg", 20 * MIB)
    result = scan_library_health(tmp_path)
    assert result["coverage_complete"]
    assert result["summary"]["compression_review_file_count"] == 201
    assert len(result["compression_review_files"]) == 200
    assert result["summary"]["estimated_compression_savings_bytes"] == 0


def test_missing_gdi_and_playlist_references_are_reported_separately(tmp_path):
    """The existing CUE response stays compatible while other descriptors are actionable."""
    (tmp_path / "Game.cue").write_text('FILE "missing.bin" BINARY\n')
    (tmp_path / "Game.gdi").write_text("1\n1 0 4 2352 missing.bin 0\n")
    (tmp_path / "Game.m3u").write_text("missing-disc.chd\n")
    report = scan_library_health(tmp_path)
    assert report["summary"]["broken_cues"] == 1
    assert report["summary"]["broken_descriptors"] == 2
    assert {row["descriptor"] for row in report["broken_descriptors"]} == {"Game.gdi", "Game.m3u"}
    assert report["summary"]["estimated_compression_savings_bytes"] is None
    result = scan_configured_libraries([tmp_path])
    assert result["summary"]["broken_descriptors"] == 2
    assert {row["descriptor"] for row in result["broken_descriptors"]} == {
        str(tmp_path / "Game.gdi"), str(tmp_path / "Game.m3u"),
    }


def test_changed_track_in_alias_view_makes_estimates_unavailable(tmp_path, monkeypatch):
    """Different observations of the same named file cannot support one savings figure."""
    from romarr import library_doctor as doctor

    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    track = _disc_file(first / "track.bin", 20 * MIB)
    (first / "Game.cue").write_text('FILE "track.bin" BINARY\n')
    first_path, first_identity = doctor._verified_root(first)
    second_path = second.resolve()
    real_scan = doctor._scoped_scandir
    real_stat = doctor._scoped_stat
    real_read = doctor._read_inventory_descriptor

    def list_view(base, path, identity, **kwargs):
        """Simulate another mount of the same directory after the track grows."""
        if base == second_path:
            with track.open("r+b") as stream:
                stream.truncate(40 * MIB)
            return real_scan(first_path, first_path / path.relative_to(second_path), first_identity, **kwargs)
        return real_scan(base, path, identity, **kwargs)

    def stat_view(base, path, identity):
        """Read the same underlying object through either mounted view."""
        if base == second_path:
            return real_stat(first_path, first_path / path.relative_to(second_path), first_identity)
        return real_stat(base, path, identity)

    def read_view(base, path, expected, identity, limit):
        """Read the same underlying descriptor through either mounted view."""
        if base == second_path:
            return real_read(first_path, first_path / path.relative_to(second_path), expected, first_identity, limit)
        return real_read(base, path, expected, identity, limit)

    monkeypatch.setattr(doctor, "_scoped_scandir", list_view)
    monkeypatch.setattr(doctor, "_scoped_stat", stat_view)
    monkeypatch.setattr(doctor, "_read_inventory_descriptor", read_view)
    result = scan_configured_libraries([first, second])
    assert result["ok"] and not result["coverage_complete"]
    assert result["summary"]["compressible_disc_count"] is None
    assert result["summary"]["estimated_compression_savings_bytes"] is None
    assert result["compressible_discs"] == []
    assert all(not row["coverage_complete"] for row in result["roots"])



def test_m3u8_uses_the_same_ownership_and_missing_reference_rules(tmp_path):
    """Both playlist extensions supported by Conversion are descriptor metadata, not games."""
    from romarr.format_scan import scan

    _disc_file(tmp_path / "Game.iso", 20 * MIB)
    playlist = tmp_path / "Game.m3u8"
    playlist.write_text("Game.iso\n")
    for result in (scan_library_health(tmp_path), scan_configured_libraries([tmp_path])):
        assert result["coverage_complete"]
        assert result["summary"]["duplicate_groups"] == 0
        assert result["summary"]["compressible_disc_count"] == 1
    playlist.write_text("Game.iso\nMissing.iso\n")
    result = scan_library_health(tmp_path)
    assert not result["coverage_complete"]
    assert result["summary"]["broken_descriptors"] == 1
    assert result["broken_descriptors"] == [
        {"descriptor": "Game.m3u8", "missing_tracks": ["Missing.iso"]},
    ]
    assert result["summary"]["duplicate_groups"] is None
    assert result["summary"]["estimated_compression_savings_bytes"] is None
    assert scan(tmp_path).playlists[0].problems
