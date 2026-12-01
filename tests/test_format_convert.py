"""Converting, verifying, and the rule that originals outlive both.

The conversion service is a stand-in (`format_support.FakeService`) that wraps
and unwraps bytes. What is under test is ROMarr's own conduct: verify before
publish, never overwrite, never delete in a run, delete only after explicit
authorisation and only what still matches.
"""

from __future__ import annotations

import hashlib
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
    source = Path(row["path"])
    info = source.lstat()
    assert row["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert row["identity"] == [
        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ]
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
