"""Converting, verifying, and the rule that originals outlive both.

The conversion service is a stand-in (`format_support.FakeService`) that wraps
and unwraps bytes. What is under test is ROMarr's own conduct: verify before
publish, never overwrite, never delete in a run, delete only after explicit
authorisation and only what still matches.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from format_support import FakeService, blob, make_cue_set, make_gdi_set, make_iso, write
from romarr import format_convert
from romarr.format_convert import cleanup, list_runs, load_run, run_plan
from romarr.format_plan import plan


def staging_left(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if ".romarr-partial-" in str(p)]


def run(root, platform, service=None, tmp=None, **kwargs):
    service = service or FakeService()
    manifests = (tmp or root.parent) / "manifests"
    result = plan(root, platform=platform, player=kwargs.pop("player", ""),
                  format_override=kwargs.pop("format_override", ""))
    return run_plan(result, service, manifests, **kwargs), service, manifests


def test_a_ps1_set_is_converted_verified_and_published(tmp_path):
    root = tmp_path / "psx"
    cue = make_cue_set(root, "Game", tracks=3, sbi=True)
    originals = sorted(root.iterdir())
    report, service, _ = run(root, "psx", romarr_version="1.20.0-test")
    item = report.items[0]
    assert item.status == "verified" and item.verification["ok"] is True
    assert item.verification["method"] == "round-trip"
    assert Path(item.output) == root / "Game.chd" and Path(item.output).is_file()
    assert item.output_sha256 and item.payload_sha256 and item.restored_sha256 == item.payload_sha256
    # The originals are all still there, plus the output.
    assert [p for p in sorted(root.iterdir()) if p.name != "Game.chd"] == originals
    assert cue.exists() and staging_left(root) == []
    # Two jobs: create, then the restore that proves it.
    assert [c["mode"] for c in service.calls] == ["createcd", "extractcd"]
    assert all(c["delete_on_verify"] is False for c in service.calls)


def test_the_run_never_asks_the_service_to_delete(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    _, service, _ = run(root, "psx")
    assert not any(c["delete_on_verify"] for c in service.calls)


def test_the_manifest_records_tool_versions_and_identities(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    report, _, manifests = run(root, "psx", FakeService(version="4.5.2"),
                               romarr_version="1.20.0-test")
    data = json.loads(Path(report.manifest).read_text())
    assert data["tools"]["compressatorium"]["version"] == "4.5.2"
    assert data["tools"]["compressatorium"]["per_tool_versions"] == "not reported by the service"
    assert "chdman" in data["tools"]["compressatorium"]["ready_tools"]
    assert data["tools"]["romarr"] == "1.20.0-test"
    assert data["tools"]["recommendations"]["doc_commit"]
    assert "untouched" in data["originals"]
    row = data["items"][0]["payload"][0]
    assert row["sha256"] and len(row["identity"]) == 4
    assert [r["run_id"] for r in list_runs(manifests)] == [report.run_id]


def test_a_service_that_does_not_list_tools_is_recorded_as_unknown(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    report, _, _ = run(root, "psx", FakeService(version="", list_tools=False))
    assert report.tools["compressatorium"]["version"] == "unknown"
    assert report.tools["compressatorium"]["ready_tools"] is None


# ------------------------------------------------------------- verification --

def test_an_output_that_does_not_restore_is_discarded(tmp_path):
    root = tmp_path / "psx"
    cue = make_cue_set(root, "Game")
    before = sorted(root.iterdir())
    report, _, _ = run(root, "psx", FakeService(corrupt_restore=True))
    item = report.items[0]
    assert item.status == "failed" and item.verification["ok"] is False
    assert "does not restore" in item.error
    assert sorted(root.iterdir()) == before and cue.exists()   # no output, nothing lost
    assert not (root / "Game.chd").exists() and staging_left(root) == []


def test_a_restore_that_fails_is_a_failed_verification(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    report, _, _ = run(root, "psx", FakeService(fail_restore=True))
    item = report.items[0]
    assert item.status == "failed" and "could not restore" in item.error
    assert not (root / "Game.chd").exists()


def test_a_service_that_cannot_write_gets_the_usual_explanation(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    service = FakeService(fail_modes={"createcd"})
    real = service.submit_job

    def refuse(**kwargs):
        result = real(**kwargs)
        service.jobs[result.job_id] = service.jobs[result.job_id].__class__(
            result.job_id, "failed", kwargs["file_path"], kwargs["mode"],
            error="Error creating CHD file: Permission denied")
        return result

    service.submit_job = refuse
    report, _, _ = run(root, "psx", service)
    assert "Permission denied" in report.items[0].error
    assert "PUID and PGID" in report.items[0].error


def test_a_failed_conversion_leaves_everything_as_it_was(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    before = sorted(root.iterdir())
    report, _, _ = run(root, "psx", FakeService(fail_modes={"createcd"}))
    assert report.items[0].status == "failed" and "tool exploded" in report.items[0].error
    assert sorted(root.iterdir()) == before and staging_left(root) == []


@pytest.mark.parametrize("folder, builder, player, override", [
    ("ngc", lambda r: make_iso(r, "G"), "", ""),
    ("psp", lambda r: make_iso(r, "G"), "", ""),
    ("ps2", lambda r: make_iso(r, "G"), "opl", ""),
    ("ps2", lambda r: make_iso(r, "G"), "pcsx2", ""),
    ("3ds", lambda r: write(r / "G.cci", blob("c")), "", ""),
    ("switch", lambda r: write(r / "G.nsp", blob("n")), "storage", ""),
    ("wiiu", lambda r: write(r / "G.wud", blob("w")), "", "wux"),
    ("snes", lambda r: write(r / "G.sfc", blob("s")), "", ""),
    ("snes", lambda r: write(r / "G.sfc", blob("s")), "retroarch", ""),
    ("saturn", lambda r: make_cue_set(r, "G"), "", ""),
])
def test_every_writable_format_round_trips(tmp_path, folder, builder, player, override):
    root = tmp_path / folder
    builder(root)
    report, _, _ = run(root, folder, player=player, format_override=override)
    item = report.items[0]
    assert item.status == "verified", item.error
    assert Path(item.output).is_file()


@pytest.mark.parametrize("folder, builder", [
    ("dc", lambda r: make_gdi_set(r, "G")),
    ("xbox", lambda r: make_iso(r, "G")),
    ("xbox360", lambda r: make_iso(r, "G")),
])
def test_formats_with_no_restore_path_convert_but_are_unverified(tmp_path, folder, builder):
    root = tmp_path / folder
    builder(root)
    report, _, manifests = run(root, folder)
    item = report.items[0]
    assert item.status == "unverified" and item.verification["method"] == "none"
    assert item.cleanup["eligible"] is False
    assert Path(item.output).is_file()
    refused = cleanup(manifests, report.run_id, authorize=True)
    assert refused["results"][0]["status"] == "kept"
    assert (root / "G.iso").exists() or (root / "G.gdi").exists()


# ----------------------------------------------------------------- safety --

def test_nothing_is_overwritten_if_the_output_appears_meanwhile(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")

    def appears(_source, _out):
        write(root / "Game.chd", b"somebody else's file")

    report, _, _ = run(root, "psx", FakeService(on_create=appears))
    assert report.items[0].status == "failed"
    assert (root / "Game.chd").read_bytes() == b"somebody else's file"


def test_a_conversion_is_blocked_when_the_disk_is_too_full(tmp_path, monkeypatch):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    usage = shutil.disk_usage(root)
    monkeypatch.setattr(format_convert.shutil, "disk_usage",
                        lambda _p: usage._replace(free=1024))
    report, service, _ = run(root, "psx")
    assert report.items[0].status == "blocked"
    assert "not enough free space" in report.items[0].error
    assert service.calls == []


def test_an_unreachable_service_converts_nothing(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Game")
    report, service, _ = run(root, "psx", FakeService(reachable=False))
    assert "not reachable" in report.error and report.items == [] and service.calls == []


def test_unsupported_and_blocked_items_are_skipped_with_their_reason(tmp_path):
    root = tmp_path / "psx"
    make_cue_set(root, "Good")
    write(root / "Bad.ccd", b"x")
    report, service, _ = run(root, "psx")
    by_name = {Path(i.source).name: i for i in report.items}
    assert by_name["Good.cue"].status == "verified"
    assert by_name["Bad.ccd"].status == "skipped"
    assert "unsupported" in by_name["Bad.ccd"].error
    assert len(service.calls) == 2


def test_already_converted_items_are_recorded_not_reconverted(tmp_path):
    root = tmp_path / "psx"
    write(root / "Done.chd", b"x" * 50)
    report, service, _ = run(root, "psx")
    assert report.items[0].status == "already-target" and service.calls == []


def test_only_limits_the_run_to_named_sources(tmp_path):
    root = tmp_path / "psx"
    a = make_cue_set(root, "A")
    make_cue_set(root, "B")
    result = plan(root, platform="psx")
    report = run_plan(result, FakeService(), tmp_path / "m", only=[str(a)])
    assert [Path(i.source).name for i in report.items] == ["A.cue"]
    assert not (root / "B.chd").exists()


# ---------------------------------------------------------------- cleanup --

def converted(tmp_path, **kwargs):
    root = tmp_path / "psx"
    make_cue_set(root, "Game", tracks=2, sbi=True, extras=True)
    report, _, manifests = run(root, "psx", **kwargs)
    assert report.items[0].status == "verified"
    return root, report, manifests


def test_cleanup_without_authorisation_removes_nothing(tmp_path):
    root, report, manifests = converted(tmp_path)
    before = sorted(root.iterdir())
    for value in (False, None, "yes", 1, "true"):
        out = cleanup(manifests, report.run_id, authorize=value)
        assert out["ok"] is False and "authorization" in out["error"]
    assert cleanup(manifests, report.run_id)["ok"] is False
    assert sorted(root.iterdir()) == before


def test_authorised_cleanup_removes_originals_and_only_originals(tmp_path):
    root, report, manifests = converted(tmp_path)
    out = cleanup(manifests, report.run_id, authorize=True)
    assert out["ok"] and out["results"][0]["status"] == "removed"
    left = sorted(p.name for p in root.iterdir())
    # The converted file and every companion stay; the sheet and tracks go.
    assert left == ["Game.chd", "Game.jpg", "Game.nfo", "Game.sbi", "Game.srm"]
    log = load_run(manifests, report.run_id)["cleanup_log"]
    assert log and log[0]["results"][0]["status"] == "removed"


def test_cleanup_twice_does_nothing_the_second_time(tmp_path):
    root, report, manifests = converted(tmp_path)
    cleanup(manifests, report.run_id, authorize=True)
    again = cleanup(manifests, report.run_id, authorize=True)
    assert again["results"][0]["reason"] == "already cleaned up"


def test_cleanup_keeps_everything_if_the_output_changed(tmp_path):
    root, report, manifests = converted(tmp_path)
    out = Path(report.items[0].output)
    out.write_bytes(out.read_bytes() + b"tampered")
    result = cleanup(manifests, report.run_id, authorize=True)
    assert result["results"][0]["status"] == "kept"
    assert "changed since it was verified" in result["results"][0]["reason"]
    assert (root / "Game.cue").exists() and (root / "Game (Track 1).bin").exists()


def test_cleanup_keeps_an_original_that_changed_after_verification(tmp_path):
    root, report, manifests = converted(tmp_path)
    track = root / "Game (Track 2).bin"
    track.write_bytes(b"replaced by something else")
    result = cleanup(manifests, report.run_id, authorize=True)["results"][0]
    assert result["status"] in ("kept", "partial") and "changed" in result["reason"]
    assert track.read_bytes() == b"replaced by something else"
    assert (root / "Game.cue").exists() or result["status"] == "partial"


def test_cleanup_of_a_missing_output_keeps_the_originals(tmp_path):
    root, report, manifests = converted(tmp_path)
    Path(report.items[0].output).unlink()
    result = cleanup(manifests, report.run_id, authorize=True)["results"][0]
    assert result["status"] == "kept" and (root / "Game.cue").exists()


def test_cleanup_can_be_limited_to_named_sources(tmp_path):
    root = tmp_path / "psx"
    a = make_cue_set(root, "A")
    make_cue_set(root, "B")
    report = run_plan(plan(root, platform="psx"), FakeService(), tmp_path / "m")
    cleanup(tmp_path / "m", report.run_id, authorize=True, only=[str(a)])
    assert not (root / "A.cue").exists() and (root / "B.cue").exists()


def test_run_ids_cannot_name_other_files(tmp_path):
    (tmp_path / "secret.json").write_text("{}")
    assert load_run(tmp_path, "../secret") is None
    assert load_run(tmp_path, "secret") is None
    assert cleanup(tmp_path, "../secret", authorize=True)["ok"] is False


# --------------------------------------------------------------- playlists --

def two_discs(tmp_path, with_m3u=True):
    root = tmp_path / "psx"
    make_cue_set(root, "Game (Disc 1)")
    make_cue_set(root, "Game (Disc 2)")
    if with_m3u:
        write(root / "Game.m3u", b"Game (Disc 1).cue\nGame (Disc 2).cue\n")
    return root


def test_a_converted_set_gets_a_new_playlist_and_the_old_one_waits(tmp_path):
    root = two_discs(tmp_path)
    original = (root / "Game.m3u").read_bytes()
    report, _, manifests = run(root, "psx")
    assert [i.status for i in report.items] == ["verified", "verified"]
    new = root / "Game.chd.m3u"
    assert new.read_text().splitlines() == ["Game (Disc 1).chd", "Game (Disc 2).chd"]
    assert (root / "Game.m3u").read_bytes() == original        # untouched by the run
    cleanup(manifests, report.run_id, authorize=True)
    assert (root / "Game.m3u").read_text().splitlines() == \
        ["Game (Disc 1).chd", "Game (Disc 2).chd"]
    assert not new.exists()


def test_the_playlist_is_not_replaced_until_every_disc_is_cleaned(tmp_path):
    root = two_discs(tmp_path)
    report, _, manifests = run(root, "psx")
    first = str(root / "Game (Disc 1).cue")
    out = cleanup(manifests, report.run_id, authorize=True, only=[first])
    assert out["playlists"][0]["status"] == "kept"
    assert (root / "Game.m3u").read_text().splitlines()[0].endswith(".cue")


def test_no_playlist_is_written_if_a_disc_did_not_verify(tmp_path):
    root = two_discs(tmp_path)
    corrupt_second = FakeService()
    calls = {"n": 0}
    real = corrupt_second._restore

    def flaky(container, out_dir):
        calls["n"] += 1
        corrupt_second.corrupt_restore = calls["n"] == 2
        return real(container, out_dir)

    corrupt_second._restore = flaky
    report, _, _ = run(root, "psx", corrupt_second)
    assert [i.status for i in report.items] == ["verified", "failed"]
    assert not (root / "Game.chd.m3u").exists()
    assert "not every disc" in report.playlists[0]["reason"]


def test_missing_playlists_are_only_created_when_asked(tmp_path):
    root = two_discs(tmp_path, with_m3u=False)
    report, _, _ = run(root, "psx")
    assert report.playlists == [] and not list(root.glob("*.m3u"))
    root2 = two_discs(tmp_path / "again", with_m3u=False)
    report2, _, _ = run(root2, "psx", create_playlists=True)
    assert (root2 / "Game.chd.m3u").is_file()
    assert report2.playlists[0]["written"].endswith("Game.chd.m3u")


def test_a_manifest_survives_a_json_round_trip(tmp_path):
    root = two_discs(tmp_path)
    report, _, manifests = run(root, "psx")
    assert load_run(manifests, report.run_id)["run_id"] == report.run_id
    assert json.dumps(report.to_dict())
    assert os.path.isfile(report.manifest)


class _OutsideOutput(FakeService):
    """A service reporting an existing source instead of its staged output."""

    def __init__(self, original, *, restore=False):
        super().__init__()
        self.original = original
        self.restore = restore

    def _create(self, source, mode, out_dir):
        if self.restore:
            return super()._create(source, mode, out_dir)
        return self.original

    def _restore(self, container, out_dir):
        if self.restore:
            return self.original
        # Reproduce a bad completed response whose reported restore matches
        # the source bytes. A correct client refuses the first output path
        # before invoking this job, regardless of the apparent round trip.
        return write(out_dir / "restored.bin", self.original.read_bytes())


@pytest.mark.parametrize("raw", [False, True])
@pytest.mark.parametrize("restore", [False, True])
def test_service_output_path_cannot_escape_stage_or_move_original(tmp_path, monkeypatch,
                                                                 raw, restore):
    """Preserve originals even on the no-clobber rename path used for NFS."""
    from test_raw_cd_trial import raw_data_cd

    root = tmp_path / "psx"
    original = (write(root / "Game.bin", raw_data_cd()) if raw
                else make_iso(root, "Game"))
    contents = original.read_bytes()
    service = _OutsideOutput(original, restore=restore)
    monkeypatch.setattr(format_convert.library, "network_filesystem", lambda _path: True)
    report, _, manifests = run(root, "psx", service, only=[str(original)])
    item = report.items[0]
    assert item.status == "failed" and "invalid or unreadable output path" in item.error
    assert original.read_bytes() == contents and not (root / "Game.chd").exists()
    assert len(service.calls) == (2 if restore else 1)
    assert cleanup(manifests, report.run_id, authorize=True)["results"][0]["status"] == "kept"
    assert original.exists() and not staging_left(root)


def _symlink_or_skip(link, target, *, directory=False):
    """A Windows host may need permission for this platform-specific fixture."""
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (NotImplementedError, OSError) as exc:
        if isinstance(exc, NotImplementedError) or (os.name == "nt" and getattr(exc, "winerror", None) == 1314):
            pytest.skip("symlink creation is unavailable on this test host")
        raise


@pytest.mark.parametrize("inside", [False, True])
@pytest.mark.parametrize("directory", [False, True])
def test_service_output_links_are_refused(tmp_path, inside, directory):
    root = tmp_path / "psx"
    original = make_iso(root, "Game")
    before = original.read_bytes()

    class LinkedOutput(FakeService):
        def _create(self, source, mode, out_dir):
            target = super()._create(source, mode, out_dir)
            link = out_dir / "link.chd"
            _symlink_or_skip(link, target if inside else original)
            return out_dir if directory else link

    report, _, _ = run(root, "psx", LinkedOutput())
    assert report.items[0].status == "failed"
    assert original.read_bytes() == before and not (root / "Game.chd").exists()
    assert not staging_left(root)


def test_nonregular_reported_directory_entry_is_refused(tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO files are not available on this platform")
    root = tmp_path / "psx"
    original = make_iso(root, "Game")
    before = original.read_bytes()

    class FifoOutput(FakeService):
        def _create(self, source, mode, out_dir):
            super()._create(source, mode, out_dir)
            os.mkfifo(out_dir / "pipe")
            return out_dir

    report, _, _ = run(root, "psx", FifoOutput())
    assert report.items[0].status == "failed"
    assert original.read_bytes() == before and not (root / "Game.chd").exists()


@pytest.mark.parametrize("inside", [False, True])
def test_restored_cue_cannot_reference_linked_track(tmp_path, inside):
    root = tmp_path / "psx"
    cue = make_cue_set(root, "Game", tracks=1)
    originals = {p: p.read_bytes() for p in root.iterdir()}

    class LinkedTrack(FakeService):
        def _restore(self, container, out_dir):
            result = super()._restore(container, out_dir)
            track = next(result.glob("*.bin"))
            target = result / "other.bin"
            track.rename(target)
            _symlink_or_skip(track, target if inside else cue)
            return next(result.glob("*.cue"))

    report, _, _ = run(root, "psx", LinkedTrack())
    assert report.items[0].status == "failed"
    assert all(p.read_bytes() == saved for p, saved in originals.items())
    assert not (root / "Game.chd").exists()


def test_reported_cue_with_regular_sibling_track_is_supported(tmp_path):
    root = tmp_path / "psx"
    cue = make_cue_set(root, "Game", tracks=2)

    class CueOutput(FakeService):
        def _restore(self, container, out_dir):
            result = super()._restore(container, out_dir)
            return next(result.glob("*.cue"))

    report, _, _ = run(root, "psx", CueOutput())
    assert report.items[0].status == "verified" and cue.exists()


def test_service_cannot_replace_staging_destination_with_link(tmp_path):
    root = tmp_path / "psx"
    original = make_iso(root, "Game")
    before = original.read_bytes()

    class ReplacedDirectory(FakeService):
        def _create(self, source, mode, out_dir):
            out_dir.rmdir()
            _symlink_or_skip(out_dir, root, directory=True)
            return out_dir / original.name

    report, _, _ = run(root, "psx", ReplacedDirectory())
    assert report.items[0].status == "failed"
    assert original.read_bytes() == before and not (root / "Game.chd").exists()


@pytest.mark.parametrize("raw", [False, True])
def test_create_output_directory_cannot_change_during_restore(tmp_path, monkeypatch, raw):
    """Recheck the original stage after the separate restore service call."""
    from test_raw_cd_trial import raw_data_cd

    root = tmp_path / "psx"
    original = (write(root / "Game.bin", raw_data_cd()) if raw
                else make_iso(root, "Game"))
    contents = original.read_bytes()

    class ChangedStage(FakeService):
        def _create(self, source, mode, out_dir):
            return write(out_dir / original.name, contents)

        def _restore(self, container, out_dir):
            payload = container.read_bytes()
            container.unlink()
            container.parent.rmdir()
            _symlink_or_skip(container.parent, root, directory=True)
            return write(out_dir / "restored.bin", payload)

    monkeypatch.setattr(format_convert.library, "network_filesystem", lambda _path: True)
    report, service, manifests = run(root, "psx", ChangedStage(), only=[str(original)])
    item = report.items[0]
    assert len(service.calls) == 2 and item.restored_sha256 == item.payload_sha256
    assert item.status == "failed" and not item.verification["ok"]
    assert "output changed" in item.error
    assert original.read_bytes() == contents and not (root / "Game.chd").exists()
    assert cleanup(manifests, report.run_id, authorize=True)["results"][0]["status"] == "kept"
    assert original.exists() and not staging_left(root)


@pytest.mark.parametrize("replace_file", [False, True])
def test_create_output_cannot_change_after_restoration(tmp_path, replace_file):
    """Refuse changed bytes or identity even if restored bytes already matched."""
    root = tmp_path / "psx"
    original = make_iso(root, "Game")
    contents = original.read_bytes()

    class ChangedOutput(FakeService):
        def _restore(self, container, out_dir):
            result = super()._restore(container, out_dir)
            data = container.read_bytes()
            before = container.stat()
            if replace_file:
                replacement = write(container.with_suffix(".replacement"), data)
                replacement.replace(container)
            else:
                container.write_bytes(bytes([data[0] ^ 1]) + data[1:])
                # Simulate a same-size modification with restored mtime. A
                # path and stat check alone must not accept the changed bytes.
                os.utime(container, ns=(before.st_atime_ns, before.st_mtime_ns))
            return result

    report, _, _ = run(root, "psx", ChangedOutput())
    item = report.items[0]
    assert item.restored_sha256 == item.payload_sha256
    assert item.status == "failed" and not item.verification["ok"]
    assert "output changed" in item.error
    assert original.read_bytes() == contents and not (root / "Game.chd").exists()
    assert not staging_left(root)
