"""Raw CD trials require geometry checks, selection and preserved originals."""
from pathlib import Path

import pytest
from format_support import FakeService, make_cue_set, write

from romarr.format_convert import cleanup, run_plan
from romarr.format_plan import plan
from romarr.format_scan import KIND_RAW_CD, RAW_SECTOR_BYTES, raw_cd_track_mode


def raw_data_cd(mode=1, sectors=40):
    """Synthetic ISO descriptors in contiguous raw sectors (no game data)."""
    def bcd(n):
        return (n // 10) * 16 + n % 10

    data = bytearray(sectors * RAW_SECTOR_BYTES)
    for index in range(sectors):
        start = index * RAW_SECTOR_BYTES
        minute, rem = divmod(index + 150, 4500)
        second, frame = divmod(rem, 75)
        data[start:start + 16] = (
            b"\0" + b"\xff" * 10 + b"\0"
            + bytes((bcd(minute), bcd(second), bcd(frame), mode)))
    offset = 16 if mode == 1 else 24
    primary = 16 * RAW_SECTOR_BYTES + offset
    data[primary:primary + 7] = b"\x01CD001\x01"
    data[primary + 80:primary + 84] = sectors.to_bytes(4, "little")
    data[primary + 84:primary + 88] = sectors.to_bytes(4, "big")
    data[primary + 128:primary + 130] = (2048).to_bytes(2, "little")
    data[primary + 130:primary + 132] = (2048).to_bytes(2, "big")
    terminator = 17 * RAW_SECTOR_BYTES + offset
    data[terminator:terminator + 7] = b"\xffCD001\x01"
    return bytes(data)


@pytest.mark.parametrize("extension", [".bin", ".IMG", ".mdf"])
@pytest.mark.parametrize("mode", [1, 2])
def test_raw_cd_trial_restores_bytes_but_retains_originals(tmp_path, extension, mode):
    original = write(tmp_path / "Game" / f"Disc{extension}", raw_data_cd(mode))
    root = original.parent
    preview = plan(root, platform="psx")
    item = preview.items[0]
    assert item.kind == KIND_RAW_CD and item.status == "ready" and item.mode == "createcd"
    assert item.estimated_saving_bytes == (0, 0) and not item.cleanup_possible
    assert "original track layout is unknown" in item.verification
    observed_cue = []

    def observe(source, _output):
        assert source.suffix == ".cue" and source.parent != root
        observed_cue.append(source.read_text())
        assert (source.parent / "track.bin").read_bytes() == original.read_bytes()

    service = FakeService(on_create=observe)
    manifests = tmp_path / "manifests"
    result = run_plan(preview, service, manifests, only=[str(original)])
    item = result.items[0]
    assert item.status == "unverified" and item.verification["data_bytes_match"]
    assert item.restored_sha256 == item.payload_sha256
    assert item.verification["ok"] is False and item.cleanup["eligible"] is False
    assert f"TRACK 01 MODE{mode}/2352" in observed_cue[0]
    assert item.payload[0]["path"] == str(original)
    assert Path(item.output).exists()
    assert original.read_bytes() == raw_data_cd(mode)
    assert not list(root.glob(".romarr-partial-*"))
    refused = cleanup(manifests, result.run_id, authorize=True)
    assert refused["results"][0]["status"] == "kept"
    assert original.exists()
    assert all(not call["delete_on_verify"] for call in service.calls)


def test_raw_cd_requires_explicit_selection(tmp_path):
    original = write(tmp_path / "Game.bin", raw_data_cd())
    service = FakeService()
    result = run_plan(plan(tmp_path, platform="psx"), service, tmp_path / "manifests")
    assert result.items[0].status == "skipped"
    assert not service.calls and original.exists()


@pytest.mark.parametrize("mutation", ["mixed-sector", "gap", "subheader", "extra-data",
                                       "missing-pvd", "unknown-volume", "non-raw", "nrg"])
def test_ambiguous_or_damaged_inputs_are_never_published(tmp_path, mutation):
    mode = 2 if mutation == "subheader" else 1
    data = bytearray(raw_data_cd(mode))
    extension = ".bin"
    if mutation == "mixed-sector":
        data[20 * RAW_SECTOR_BYTES + 15] = 2
    elif mutation == "gap":
        data[20 * RAW_SECTOR_BYTES + 14] = 0
    elif mutation == "subheader":
        data[20 * RAW_SECTOR_BYTES + 16] = 1
    elif mutation == "extra-data":
        data += b"\0" * RAW_SECTOR_BYTES
    elif mutation == "missing-pvd":
        data[16 * RAW_SECTOR_BYTES + 17] = 0
    elif mutation == "unknown-volume":
        data[16 * RAW_SECTOR_BYTES + 16 + 84] = 99
    elif mutation == "non-raw":
        data = bytearray(b"unknown")
    elif mutation == "nrg":
        extension = ".nrg"
    original = write(tmp_path / f"Game{extension}", data)
    preview = plan(tmp_path, platform="psx")
    service = FakeService()
    report = run_plan(preview, service, tmp_path / "manifests", only=[str(original)])
    assert report.items[0].status in ("failed", "skipped")
    assert not service.calls
    assert original.read_bytes() == data
    assert not (tmp_path / "Game.chd").exists()


@pytest.mark.parametrize("suffix", [".CUE", ".SUB", ".CCD", ".MDS", ".TOC", ".GDI"])
def test_associated_metadata_blocks_raw_trial(tmp_path, suffix):
    write(tmp_path / "Game.bin", raw_data_cd())
    write(tmp_path / f"game{suffix}", b"metadata")
    preview = plan(tmp_path, platform="psx")
    assert all(i.kind != KIND_RAW_CD for i in preview.items)


def test_cue_owned_track_is_not_an_independent_raw_trial(tmp_path):
    cue = make_cue_set(tmp_path, "Game", tracks=1)
    write(tmp_path / "Game (Track 1).bin", raw_data_cd())
    items = plan(tmp_path, platform="psx").items
    assert len(items) == 1 and items[0].source == str(cue)


def test_raw_cd_corrupt_restore_is_discarded(tmp_path):
    source = write(tmp_path / "Game.bin", raw_data_cd())
    result = run_plan(plan(tmp_path, platform="psx"), FakeService(corrupt_restore=True),
                      tmp_path / "manifests", only=[str(source)])
    assert result.items[0].status == "failed"
    assert source.exists() and not (tmp_path / "Game.chd").exists()


def test_sidecar_added_after_preview_blocks_execution(tmp_path):
    source = write(tmp_path / "Game.bin", raw_data_cd())
    preview = plan(tmp_path, platform="psx")
    write(tmp_path / "Game.cue", b"sheet")
    service = FakeService()
    result = run_plan(preview, service, tmp_path / "manifests", only=[str(source)])
    assert result.items[0].status == "failed" and not service.calls


def test_raw_cd_probe_reads_bounded_sectors():
    data = raw_data_cd()
    read = []
    def read_at(offset, length):
        read.append((offset, length))
        return data[offset:offset + length]
    assert raw_cd_track_mode(".bin", len(data), read_at) == "MODE1/2352"
    assert len(read) == 4 and all(length == RAW_SECTOR_BYTES for _, length in read)




def test_raw_cd_requires_extra_staging_space(tmp_path, monkeypatch):
    source = write(tmp_path / "Game.bin", raw_data_cd())
    import romarr.format_convert as convert
    original_space_check = convert._space_error
    requested = []

    def space_check(folder, needed):
        requested.append(needed)
        return original_space_check(folder, needed)

    monkeypatch.setattr(convert, "_space_error", space_check)
    result = run_plan(plan(tmp_path, platform="psx"), FakeService(),
                      tmp_path / "manifests", only=[str(source)])
    assert result.items[0].status == "unverified"
    assert requested == [source.stat().st_size * 3]


def test_raw_cd_changed_after_preview_is_rejected(tmp_path):
    source = write(tmp_path / "Game.bin", raw_data_cd())
    preview = plan(tmp_path, platform="psx")
    source.write_bytes(raw_data_cd(sectors=41))
    service = FakeService()
    result = run_plan(preview, service, tmp_path / "manifests", only=[str(source)])
    assert result.items[0].status == "failed" and not service.calls


def test_raw_cd_trial_does_not_rewrite_playlist(tmp_path):
    first = write(tmp_path / "Game (Disc 1).bin", raw_data_cd())
    second = make_cue_set(tmp_path, "Game (Disc 2)")
    playlist = write(tmp_path / "Game.m3u", (first.name + "\n" + second.name + "\n").encode())
    original = playlist.read_bytes()
    result = run_plan(plan(tmp_path, platform="psx"), FakeService(),
                      tmp_path / "manifests", only=[str(first), str(second)])
    assert {i.status for i in result.items} == {"verified", "unverified"}
    assert playlist.read_bytes() == original and not (tmp_path / "Game.chd.m3u").exists()
