"""The opt-in FitGirl and DODI repack unpacker.

A fake innoextract stands in for the real one so each test controls what the
"installer" holds; it is a small Python script that writes files, never an
installer. A fake scanner stands in for ClamAV so each test controls the
verdict on the unpacked files.
"""

from __future__ import annotations

import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from romarr import app as app_module
from romarr import repack_unpack as ru
from romarr.app import ROMarr
from romarr.clamav import Finding, ScanUnavailable
from romarr.store import DEFAULT_SETTINGS, QueueItem

INNO = b"MZ" + b"\0" * 4096 + b"Inno Setup Setup Data (5.6.2) (u)" + b"\0" * 64
NAME = "Hollow Quest [FitGirl Repack]"

posix_only = pytest.mark.skipif(os.name != "posix", reason="fake tools are POSIX scripts")


def _tool(tmp_path: Path, body: str, name: str = "fake-innoextract") -> str:
    """Write a fake extraction tool: a Python script given innoextract's arguments."""
    folder = tmp_path / "tools"
    folder.mkdir(exist_ok=True)
    script = folder / name
    script.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


GOOD_TOOL = """
import sys
from pathlib import Path
out = Path(sys.argv[sys.argv.index("--output-dir") + 1])
(out / "app" / "data").mkdir(parents=True)
(out / "app" / "HollowQuest.exe").write_bytes(b"MZgame")
(out / "app" / "data" / "level1.pak").write_bytes(b"level" * 100)
"""


def _repack(tmp_path: Path, *, data: bytes = b"idska32\x1a" + b"\0" * 64,
            name: str = NAME) -> Path:
    download = tmp_path / "dl" / name
    (download / "MD5").mkdir(parents=True)
    (download / "setup.exe").write_bytes(INNO)
    (download / "fg-01.bin").write_bytes(data)
    (download / "MD5" / "fitgirl-bins.md5").write_text("hashes")
    return download


# -- detection ---------------------------------------------------------------

@pytest.mark.parametrize("text, who", [
    ("Hollow Quest [FitGirl Repack]", "fitgirl"),
    ("Baldurs.Gate.3-DODI.Repack", "dodi"),
    ("Kodiak Adventure-CODEX", None),
    ("fitgirlish-pack", None),
    ("dodie mod", None),
])
def test_repacker_is_matched_as_a_whole_word(text, who):
    assert ru.repacker(text) == who


def test_a_repacks_plugin_row_counts_without_a_marker():
    assert ru.repacker("Hollow Quest", indexer="hub:repacks") == "repacks"
    assert ru.repacker("Hollow Quest", indexer="hub:other") is None


def test_installer_is_the_game_setup_not_a_redistributable(tmp_path):
    download = tmp_path / "game"
    (download / "_CommonRedist" / "vcredist").mkdir(parents=True)
    (download / "_CommonRedist" / "vcredist" / "setup.exe").write_bytes(b"x")
    (download / "setup.exe").write_bytes(b"x")
    (download / "unrelated.exe").write_bytes(b"x")
    assert ru.find_installer(download) == download / "setup.exe"


def test_inno_marker_is_found_past_the_first_read(tmp_path):
    exe = tmp_path / "setup.exe"
    exe.write_bytes(b"MZ" + b"\0" * (3 * 1024 * 1024 + 7) + b"rDlPtS" + b"\0" * 10)
    assert ru.is_inno_installer(exe)
    plain = tmp_path / "plain.exe"
    plain.write_bytes(b"MZ" + b"\0" * 10_000)
    assert not ru.is_inno_installer(plain)


@pytest.mark.parametrize("head, kind", [
    (b"ArC\x01xxxx", "freearc"), (b"idska32\x1axx", "inno-slice"),
    (b"7z\xbc\xaf\x27\x1cxx", "7z"), (b"Rar!\x1a\x07\x01\x00", "rar"),
    (b"PK\x03\x04xxxx", "zip"), (b"\x00\x11\x22\x33", "unknown"),
])
def test_data_files_are_classified_by_their_bytes(tmp_path, head, kind):
    path = tmp_path / "fg-01.bin"
    path.write_bytes(head)
    assert ru.classify(path) == kind


def test_a_non_inno_setup_is_not_unpacked(tmp_path):
    download = _repack(tmp_path)
    (download / "setup.exe").write_bytes(b"MZ" + b"\0" * 100)
    with pytest.raises(ru.UnpackSkipped, match="not an Inno Setup installer"):
        ru.plan(download)


# -- unpacking ---------------------------------------------------------------

@posix_only
@pytest.mark.parametrize("sandbox", [True, False], ids=["bwrap-if-present", "limits-only"])
def test_unpack_writes_the_game_folder_under_its_key(tmp_path, monkeypatch, sandbox):
    if not sandbox:
        monkeypatch.setattr(ru, "_bwrap", lambda: None)
    monkeypatch.setattr(ru, "innoextract_path", lambda: _tool(tmp_path, GOOD_TOOL))
    download = _repack(tmp_path)
    key = ru.staging_key(str(download), "r")
    game = ru.unpack(download, tmp_path / "lib" / "win", key=key, name=download.name)
    assert game == tmp_path / "lib" / "win" / key / "game" / NAME
    assert (game / "HollowQuest.exe").read_bytes() == b"MZgame"
    assert (game / "data" / "level1.pak").exists()
    assert not (game / "setup.exe").exists()
    assert key.startswith(".romarr-import-"), "Health must see a leftover unpack"


def test_freearc_data_is_reported_not_unpacked(tmp_path, monkeypatch):
    monkeypatch.setattr(ru, "innoextract_path", lambda: "/nonexistent/innoextract")
    download = _repack(tmp_path, data=b"ArC\x01" + b"\0" * 64)
    with pytest.raises(ru.UnpackSkipped, match="FreeArc"):
        ru.unpack(download, tmp_path / "lib", key=ru.staging_key("x"))
    assert not (tmp_path / "lib" / ru.staging_key("x")).exists()


def test_missing_innoextract_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(ru, "innoextract_path", lambda: None)
    with pytest.raises(ru.UnpackSkipped, match="innoextract is not installed"):
        ru.unpack(_repack(tmp_path), tmp_path / "lib", key=ru.staging_key("x"))


@posix_only
def test_a_link_in_the_output_discards_everything(tmp_path, monkeypatch):
    tool = _tool(tmp_path, GOOD_TOOL + """
import os
os.symlink("/etc/passwd", out / "app" / "passwd")
""")
    monkeypatch.setattr(ru, "innoextract_path", lambda: tool)
    key = ru.staging_key("link")
    with pytest.raises(ru.UnpackSkipped, match="link"):
        ru.unpack(_repack(tmp_path), tmp_path / "lib", key=key)
    assert not (tmp_path / "lib" / key).exists()


@posix_only
def test_an_installer_with_no_game_files_is_reported(tmp_path, monkeypatch):
    tool = _tool(tmp_path, """
import sys
from pathlib import Path
Path(sys.argv[sys.argv.index("--output-dir") + 1], "tmp").mkdir(parents=True)
""")
    monkeypatch.setattr(ru, "innoextract_path", lambda: tool)
    with pytest.raises(ru.UnpackSkipped, match="no game files"):
        ru.unpack(_repack(tmp_path), tmp_path / "lib", key=ru.staging_key("empty"))


@posix_only
def test_a_failing_tool_is_reported_with_its_last_line(tmp_path, monkeypatch):
    tool = _tool(tmp_path, """
import sys
print("Not a supported Inno Setup installer!", file=sys.stderr)
print("Done with 1 error.", file=sys.stderr)
sys.exit(2)
""")
    monkeypatch.setattr(ru, "innoextract_path", lambda: tool)
    with pytest.raises(ru.UnpackSkipped, match="Not a supported Inno Setup installer"):
        ru.unpack(_repack(tmp_path), tmp_path / "lib", key=ru.staging_key("bad"))


@posix_only
def test_a_tool_that_overruns_its_time_is_stopped(tmp_path):
    tool = _tool(tmp_path, "import time\ntime.sleep(30)\n")
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ru.UnpackSkipped, match="did not finish"):
        ru.run_restricted([tool], work, timeout=1)


@posix_only
def test_the_tool_gets_a_minimal_environment_and_no_input(tmp_path, monkeypatch):
    monkeypatch.setenv("ROMARR_API_KEY", "secret-value")
    tool = _tool(tmp_path, """
import os, sys
print(sorted(os.environ))
print(sys.stdin.read() == "")
""")
    work = tmp_path / "work"
    work.mkdir()
    output = ru.run_restricted([tool], work, timeout=60)
    assert "ROMARR_API_KEY" not in output
    assert "True" in output


@posix_only
def test_posix_runs_are_limited_before_the_tool_starts(tmp_path):
    command = ru.restricted_command(["innoextract", "x"], tmp_path, timeout=120)
    at = command.index(sys.executable)
    assert command[at + 1] == "-I" and "setrlimit" in command[at + 3]
    assert command[at + 4] == "120"
    assert command[-2:] == ["innoextract", "x"]


def test_staging_key_is_stable():
    assert ru.staging_key("a", "b") == ru.staging_key("a", "b") != ru.staging_key("a", "c")


# -- the import sweep --------------------------------------------------------

class FakeClient:
    """A download client that reports one finished download."""
    name = "fake"
    protocol = "torrent"
    configured = True

    def __init__(self, rows):
        self._rows = rows

    def completed(self):
        return list(self._rows)


@pytest.fixture
def verdicts(monkeypatch):
    """Record every scan target; `verdict` decides what unpacked files get."""
    seen = {"targets": [], "verdict": "clean"}

    def fake_scan(settings, env, target, session=None):
        target = Path(target)
        seen["targets"].append(target)
        seen.setdefault("settings", []).append(dict(settings))
        unpacked = any(part.startswith(ru.STAGING_PREFIX) for part in target.parts)
        if unpacked and seen["verdict"] == "infected":
            return [Finding(str(target / "HollowQuest.exe"), "Win.Trojan.Fixture")], []
        if unpacked and seen["verdict"] == "unavailable":
            raise ScanUnavailable("scanner went away")
        return [], []

    monkeypatch.setattr(app_module.scanners, "scan", fake_scan)
    return seen


def _sweep(tmp_path, monkeypatch, *, data=b"idska32\x1a" + b"\0" * 64, before=None, **settings):
    root = tmp_path / "roms"
    root.mkdir()
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(root)})
    service.store.settings.update(settings)
    monkeypatch.setattr(ru, "innoextract_path", lambda: _tool(tmp_path, GOOD_TOOL))
    download = _repack(tmp_path, data=data)
    row = QueueItem("Hollow Quest", "win", NAME, 5, "grabbed",
                    release_id="btih:" + "e" * 40, indexer="hub:repacks")
    service.queue.append(row)
    service.clients = [FakeClient([{"name": NAME, "content_path": str(download)}])]
    if before is not None:
        before(service, row)
    results = _sweep_until_settled(service)
    return service, root, row, results, download


def _wait_for_unpacks(service, timeout=30.0):
    """Block until no background unpack job is running."""
    import time
    jobs = getattr(service, "_unpack_job_table", None)
    deadline = time.monotonic() + timeout
    while jobs is not None and any(j.state == "running" for j in list(jobs._jobs.values())):
        if time.monotonic() > deadline:
            raise AssertionError("an unpack job never finished")
        time.sleep(0.02)


def _sweep_until_settled(service, sweeps=4):
    """Import sweeps until no result is waiting on a background unpack."""
    results = service.import_finished(retry_failed=False)
    for _ in range(sweeps):
        if not any(r.get("waiting") for r in results):
            break
        _wait_for_unpacks(service)
        results = service.import_finished(retry_failed=False)
    return results


SCANNER = {"clamav_enabled": True, "clamav_address": "tcp://x:3310"}


def _unpack_events(service):
    return [e.detail for e in service.store.events if e.kind == "unpack"]


@posix_only
def test_an_opted_in_repack_imports_as_its_unpacked_game(tmp_path, monkeypatch, verdicts):
    service, root, row, results, download = _sweep(
        tmp_path, monkeypatch, unpack_pc_repacks=True, **SCANNER)
    game = root / "win" / NAME
    assert row.state == "imported", results
    assert (game / "HollowQuest.exe").read_bytes() == b"MZgame"
    assert (game / "data" / "level1.pak").exists()
    assert not (game / "setup.exe").exists()
    assert any(ru.STAGING_PREFIX in str(t) for t in verdicts["targets"]), "unpacked files not scanned"
    assert not [p for p in (root / "win").iterdir() if p.name.startswith(".romarr-import-")]
    assert (download / "setup.exe").exists(), "the download must stay intact for seeding"
    assert any("Unpacked the FitGirl repack" in d for d in _unpack_events(service))


def test_the_unpacker_is_off_by_default(tmp_path, monkeypatch, verdicts):
    assert DEFAULT_SETTINGS["unpack_pc_repacks"] is False
    service, root, row, _, _ = _sweep(tmp_path, monkeypatch, **SCANNER)
    assert row.state == "imported"
    assert (root / "win" / NAME / "setup.exe").exists()
    assert not _unpack_events(service)


def test_no_scanner_means_no_unpack(tmp_path, monkeypatch):
    service, root, row, _, _ = _sweep(tmp_path, monkeypatch, unpack_pc_repacks=True)
    assert row.state == "imported"
    assert (root / "win" / NAME / "setup.exe").exists()
    assert any("malware scanner" in d for d in _unpack_events(service))


def test_freearc_repack_still_imports_as_the_installer(tmp_path, monkeypatch, verdicts):
    service, root, row, _, _ = _sweep(tmp_path, monkeypatch, data=b"ArC\x01" + b"\0" * 64,
                                      unpack_pc_repacks=True, **SCANNER)
    assert row.state == "imported"
    assert (root / "win" / NAME / "setup.exe").exists()
    assert (root / "win" / NAME / "fg-01.bin").exists()
    assert any("FreeArc" in d for d in _unpack_events(service))


@posix_only
def test_infected_unpacked_files_are_refused(tmp_path, monkeypatch, verdicts):
    verdicts["verdict"] = "infected"
    _service, root, row, results, _ = _sweep(tmp_path, monkeypatch,
                                            unpack_pc_repacks=True, **SCANNER)
    assert (row.state, row.release_fault) == ("import-failed", True)
    assert "Malware scan after unpacking" in str(results)
    assert not (root / "win" / NAME).exists()
    assert not [p for p in (root / "win").iterdir() if p.name.startswith(".romarr-import-")]


@posix_only
def test_no_verdict_on_unpacked_files_waits(tmp_path, monkeypatch, verdicts):
    verdicts["verdict"] = "unavailable"
    _service, root, row, results, _ = _sweep(tmp_path, monkeypatch,
                                            unpack_pc_repacks=True, **SCANNER)
    assert row.state == "grabbed", "the download waits for the next sweep"
    assert "waiting for a malware scan" in str(results)
    assert not (root / "win" / NAME).exists()


@posix_only
def test_turning_scanners_off_mid_unpack_never_imports_unscanned_files(tmp_path, monkeypatch, verdicts):
    real = ru.unpack
    seen = {}

    def unpack_then_switch_off(*args, **kwargs):
        out = real(*args, **kwargs)
        seen["service"].store.settings["clamav_enabled"] = False
        return out

    monkeypatch.setattr(ru, "unpack", unpack_then_switch_off)
    _service, _root, row, results, _ = _sweep(
        tmp_path, monkeypatch, unpack_pc_repacks=True,
        before=lambda service, _row: seen.update(service=service), **SCANNER)
    assert row.state == "imported", results
    # The unpack finishes off the sweep, and the sweep that collects it reads
    # its own settings snapshot. With every scanner off by then, the unpacked
    # files are never imported unscanned and their stage is removed: the
    # installer set imports instead.
    assert [t for t in verdicts["targets"] if ru.STAGING_PREFIX in str(t)] == []
    game = _root / "win" / NAME
    assert (game / "setup.exe").exists()
    assert not (game / "HollowQuest.exe").exists()
    assert not [p for p in (_root / "win").iterdir() if p.name.startswith(".romarr-import-")]


def test_a_download_confirmed_in_queue_keeps_its_installer_review(tmp_path, monkeypatch, verdicts):
    def never(*args, **kwargs):
        raise AssertionError("a reviewed download must not be unpacked")

    monkeypatch.setattr(ru, "unpack", never)

    def confirm(_service, row):
        row.import_intent = {"token": "reviewed"}

    service, root, _row, _, _ = _sweep(tmp_path, monkeypatch, unpack_pc_repacks=True,
                                       before=confirm, **SCANNER)
    assert not _unpack_events(service)
    win = root / "win"
    assert not (win.exists() and [p for p in win.iterdir()
                                  if p.name.startswith(".romarr-import-unpack-")])


def test_other_pc_releases_are_left_alone(tmp_path, monkeypatch, verdicts):
    root = tmp_path / "roms"
    root.mkdir()
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(root)})
    service.store.settings.update(unpack_pc_repacks=True, **SCANNER)
    name = "Hollow Quest-CODEX"
    download = _repack(tmp_path, name=name)
    service.queue.append(QueueItem("Hollow Quest", "win", name, 5, "grabbed",
                                   release_id="btih:" + "f" * 40))
    service.clients = [FakeClient([{"name": name, "content_path": str(download)}])]
    service.import_finished(retry_failed=False)
    assert (root / "win" / name / "setup.exe").exists()
    assert not _unpack_events(service)


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_the_setting_must_be_true_or_false(tmp_path, value):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json")})
    with pytest.raises(ValueError):
        service.store.update_settings({"unpack_pc_repacks": value})



# --- review follow-ups: background jobs, ownership, members, hard links -----

@posix_only
def test_the_first_sweep_only_starts_the_unpack_and_does_not_wait(tmp_path, monkeypatch, verdicts):
    """The sweep holds the collection lock; it must hand the unpack to a worker."""
    import threading
    gate = threading.Event()
    real = ru.unpack

    def slow_unpack(*args, **kwargs):
        gate.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(ru, "unpack", slow_unpack)
    root = tmp_path / "roms"
    root.mkdir()
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(root)})
    service.store.settings.update(unpack_pc_repacks=True, **SCANNER)
    monkeypatch.setattr(ru, "innoextract_path", lambda: _tool(tmp_path, GOOD_TOOL))
    download = _repack(tmp_path)
    row = QueueItem("Hollow Quest", "win", NAME, 5, "grabbed",
                    release_id="btih:" + "e" * 40, indexer="hub:repacks")
    service.queue.append(row)
    service.clients = [FakeClient([{"name": NAME, "content_path": str(download)}])]
    results = service.import_finished(retry_failed=False)
    assert row.state == "grabbed"
    assert results and results[0]["waiting"] is True
    assert "background" in results[0]["reason"]
    # A second sweep while it still runs neither waits nor starts another job.
    again = service.import_finished(retry_failed=False)
    assert again[0]["waiting"] is True
    assert len(service._unpack_job_table._jobs) == 1
    gate.set()
    _wait_for_unpacks(service)
    service.import_finished(retry_failed=False)
    assert row.state == "imported"


def test_jobs_are_bounded_and_owned(tmp_path):
    import threading
    jobs = ru.UnpackJobs(workers=1)
    release = threading.Event()
    first = jobs.start("k1", ("c", "1"), lambda: release.wait(10) and tmp_path)
    assert first is not None and first.state == "running"
    # Every worker busy: a second download waits instead of queueing a thread.
    assert jobs.start("k2", ("c", "2"), lambda: tmp_path) is None
    # Another owner can neither see nor take the job.
    assert jobs.get("k1", ("c", "other")) is None
    assert jobs.start("k1", ("c", "other"), lambda: tmp_path) is None
    assert jobs.finish("k1", ("c", "1")) is None, "a running job is never handed out"
    release.set()
    for _ in range(500):
        if not jobs.busy("k1"):
            break
        threading.Event().wait(0.01)
    done = jobs.finish("k1", ("c", "1"))
    assert done is not None and done.state == "done" and done.folder == tmp_path
    assert jobs.get("k1", ("c", "1")) is None


def test_a_failed_job_carries_its_reason(tmp_path):
    jobs = ru.UnpackJobs()

    def boom():
        raise ru.UnpackSkipped("no setup.exe in the download")

    jobs.start("k", ("o",), boom)
    for _ in range(500):
        if not jobs.busy("k"):
            break
        __import__("time").sleep(0.01)
    job = jobs.finish("k", ("o",))
    assert job.state == "skipped" and job.reason == "no setup.exe in the download"


def test_only_reported_members_can_be_the_installer(tmp_path):
    """An unrelated setup.exe the torrent never delivered is not read."""
    download = tmp_path / "dl"
    (download / "Game").mkdir(parents=True)
    stray = download / "setup.exe"
    stray.write_bytes(b"MZ stray")
    real = download / "Game" / "setup.exe"
    real.write_bytes(b"MZ real")
    assert ru.find_installer(download) == stray
    assert ru.find_installer(download, [real, download / "Game" / "readme.txt"]) == real
    assert ru.find_installer(download, [download / "Game" / "readme.txt"]) is None


@posix_only
def test_a_hard_link_in_the_output_discards_it(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("secret")
    (out / "game.exe").write_bytes(b"MZ")
    import os
    os.link(outside, out / "linked.txt")
    with pytest.raises(ru.UnpackSkipped, match="hard link"):
        ru.check_tree(out)


def test_a_row_waiting_for_review_is_not_unpacked(tmp_path, monkeypatch):
    """Queue reviews the installer set, so a review row imports that tree."""
    calls = []
    monkeypatch.setattr(ru, "unpack", lambda *a, **k: calls.append(a))
    _service, _root, _row, _results, _ = _sweep(
        tmp_path, monkeypatch, unpack_pc_repacks=True,
        before=lambda service, r: setattr(r, "state", "import-review"), **SCANNER)
    assert calls == []


def test_reconciliation_skips_private_unpack_stages():
    """A stage that never imported must not fulfil Wanted (review thread)."""
    import inspect

    from romarr.app import ROMarr as Service
    source = inspect.getsource(Service)
    assert "repack_unpack.STAGING_PREFIX" in source.split("def reconcile_platform", 1)[1].split("\n    def ", 1)[0]


def test_a_worker_that_cannot_start_frees_its_slot(tmp_path, monkeypatch):
    """A failed thread start must not hold the only slot forever (review thread)."""
    jobs = ru.UnpackJobs(workers=1)

    def no_threads(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(ru.threading.Thread, "start", no_threads)
    job = jobs.start("k1", ("a",), lambda: tmp_path, stage=tmp_path / "k1")
    assert (job.state, "could not start" in job.reason) == ("skipped", True)
    monkeypatch.undo()
    assert jobs.finish("k1", ("a",)) is job
    second = jobs.start("k2", ("b",), lambda: tmp_path, stage=tmp_path / "k2")
    assert second is not None, "the slot was never released"


def test_finished_jobs_nobody_collects_are_reaped(tmp_path):
    import time
    jobs = ru.UnpackJobs(workers=2)
    jobs.start("kept", ("a",), lambda: tmp_path, stage=tmp_path / "kept")
    jobs.start("gone", ("b",), lambda: tmp_path, stage=tmp_path / "gone")
    deadline = time.monotonic() + 10
    while any(j.state == "running" for j in list(jobs._jobs.values())):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert jobs.stages() == {str(tmp_path / "kept"), str(tmp_path / "gone")}
    assert jobs.reap({"kept"}) == [tmp_path / "gone"]
    assert jobs.stages() == {str(tmp_path / "kept")}


def test_innoextract_only_sees_reported_files(tmp_path):
    download = tmp_path / "dl"
    download.mkdir()
    for name in ("setup.exe", "setup-1.bin", "setup-2.bin"):
        (download / name).write_bytes(b"x")
    installer = ru._isolate(download / "setup.exe",
                            [download / "setup.exe", download / "setup-1.bin"],
                            tmp_path / "input")
    assert installer == tmp_path / "input" / "setup.exe"
    assert sorted(p.name for p in (tmp_path / "input").iterdir()) == ["setup-1.bin", "setup.exe"]


def test_the_staging_key_names_the_download_client():
    assert ru.staging_key("/dl/x", "rel", "qbit", "abc") != ru.staging_key("/dl/x", "rel", "tr", "abc")


@posix_only
def test_a_confirmation_saved_during_the_unpack_wins(tmp_path, monkeypatch, verdicts):
    """The tree confirmed in Queue is the tree imported (review thread)."""
    real_unpack = ru.unpack
    rows = []

    def unpack_then_confirm(*args, **kwargs):
        folder = real_unpack(*args, **kwargs)
        rows[0].import_intent = {"token": "confirmed during the unpack"}
        return folder

    monkeypatch.setattr(ru, "unpack", unpack_then_confirm)
    service, root, _row, results, _ = _sweep(
        tmp_path, monkeypatch, unpack_pc_repacks=True,
        before=lambda _service, row: rows.append(row), **SCANNER)
    assert not (root / "win" / NAME / "HollowQuest.exe").exists()
    assert not any("Unpacked the" in d for d in _unpack_events(service)), results
    assert not service._unpack_publishing, "reservations end with the sweep"


@posix_only
def test_the_row_is_reserved_while_its_unpack_is_scanned(tmp_path, monkeypatch, verdicts):
    """Queue refuses a confirmation from the start of the scan (review thread)."""
    real_scan = app_module.scanners.scan
    rows, reserved = [], []

    def scan(settings, env, target, session=None):
        if ru.STAGING_PREFIX in str(target) and rows:
            reserved.append(id(rows[0]) in service_box[0]._unpack_publishing)
        return real_scan(settings, env, target, session)

    service_box = []
    monkeypatch.setattr(app_module.scanners, "scan", scan)
    _sweep(tmp_path, monkeypatch, unpack_pc_repacks=True,
           before=lambda service, row: (rows.append(row), service_box.append(service)),
           **SCANNER)
    assert reserved and all(reserved)


# -- second review round -----------------------------------------------------

def test_a_support_installer_alone_is_never_the_game(tmp_path):
    download = tmp_path / "game"
    (download / "_CommonRedist" / "DirectX").mkdir(parents=True)
    (download / "_CommonRedist" / "DirectX" / "setup.exe").write_bytes(INNO)
    assert ru.find_installer(download) is None
    with pytest.raises(ru.UnpackSkipped, match="no setup.exe"):
        ru.plan(download)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0,
                    reason="needs a folder this user cannot read")
def test_an_unreadable_output_folder_discards_the_unpack(tmp_path):
    (tmp_path / "out" / "locked").mkdir(parents=True)
    (tmp_path / "out" / "game.exe").write_bytes(b"MZ")
    (tmp_path / "out" / "locked").chmod(0)
    try:
        with pytest.raises(ru.UnpackSkipped, match="could not be read"):
            ru.check_tree(tmp_path / "out")
    finally:
        (tmp_path / "out" / "locked").chmod(0o755)


def test_archives_merge_but_never_replace_a_file(tmp_path):
    game, part = tmp_path / "game", tmp_path / "part"
    (game / "data").mkdir(parents=True)
    (game / "data" / "a.pak").write_bytes(b"one")
    (part / "data").mkdir(parents=True)
    (part / "data" / "a.pak").write_bytes(b"one")
    (part / "data" / "b.pak").write_bytes(b"two")
    ru._merge(part, game)
    assert sorted(p.name for p in (game / "data").iterdir()) == ["a.pak", "b.pak"]
    (part / "data").mkdir(parents=True)
    (part / "data" / "a.pak").write_bytes(b"different")
    with pytest.raises(ru.UnpackSkipped, match="different copies"):
        ru._merge(part, game)
    assert (game / "data" / "a.pak").read_bytes() == b"one"


@posix_only
def test_a_download_named_like_a_work_folder_still_unpacks(tmp_path, monkeypatch):
    monkeypatch.setattr(ru, "innoextract_path", lambda: _tool(tmp_path, GOOD_TOOL))
    download = _repack(tmp_path, name="innoextract")
    game = ru.unpack(download, tmp_path / "lib", key=ru.staging_key("x"), name=download.name)
    assert game.name == "innoextract" and (game / "HollowQuest.exe").exists()


@posix_only
@pytest.mark.parametrize("body, reason", [
    ("(out / 'app').mkdir(parents=True)\n(out / 'app' / 'Game.exe').write_bytes(b'MZ')\n",
     "a single file"),
    (("(out / 'app').mkdir(parents=True)\n(out / 'app' / 'Game.exe').write_bytes(b'MZ')\n"
      "(out / 'app' / 'empty.cfg').write_bytes(b'')\n"), "an empty file"),
])
def test_a_tree_the_importer_cannot_take_falls_back(tmp_path, monkeypatch, body, reason):
    tool = _tool(tmp_path, "import sys\nfrom pathlib import Path\n"
                           "out = Path(sys.argv[sys.argv.index('--output-dir') + 1])\n" + body)
    monkeypatch.setattr(ru, "innoextract_path", lambda: tool)
    with pytest.raises(ru.UnpackSkipped, match=reason):
        ru.unpack(_repack(tmp_path), tmp_path / "lib", key=ru.staging_key("y"))
    assert not (tmp_path / "lib" / ru.staging_key("y")).exists()


@posix_only
def test_a_tool_that_fills_the_disk_is_stopped(tmp_path, monkeypatch):
    tool = _tool(tmp_path, "import time\ntime.sleep(30)\n")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(ru, "SPACE_POLL_SECONDS", 0.05)
    real = ru.shutil.disk_usage
    monkeypatch.setattr(ru.shutil, "disk_usage",
                        lambda path: real(path)._replace(free=10))
    with pytest.raises(ru.UnpackSkipped, match="running out of room"):
        ru.run_restricted([tool], work, timeout=60, floor=1024)


@posix_only
def test_a_scan_retry_reuses_the_unpacked_files(tmp_path, monkeypatch, verdicts):
    calls = []
    real_unpack = ru.unpack

    def counted(*args, **kwargs):
        calls.append(1)
        return real_unpack(*args, **kwargs)

    monkeypatch.setattr(ru, "unpack", counted)
    verdicts["verdict"] = "unavailable"
    service, root, _row, results, _ = _sweep(tmp_path, monkeypatch,
                                             unpack_pc_repacks=True, **SCANNER)
    assert results and results[0].get("waiting"), results
    jobs = service._unpack_job_table
    assert jobs.stages(), "the finished unpack is kept for the next scan"
    verdicts["verdict"] = "clean"
    service.import_finished(retry_failed=False)
    assert len(calls) == 1
    assert (root / "win" / NAME / "HollowQuest.exe").exists()
    assert not jobs.stages()


def test_import_completed_counts_waiting_repacks_apart(tmp_path, monkeypatch):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(tmp_path)})
    monkeypatch.setattr(service, "import_finished", lambda: [
        {"name": "a", "ok": True}, {"name": "b", "ok": False, "reason": "x", "waiting": True}])
    message = service.run_command("ImportCompleted")["message"]
    assert message.startswith("Imported 1;") and "run Import completed again" in message


def test_health_skips_a_stage_a_sweep_is_importing(tmp_path):
    service = ROMarr({"ROMARR_DATA": str(tmp_path / "s.json"),
                      "LIBRARY_KIND": "folder", "LIBRARY_PATH": str(tmp_path)})
    stage = tmp_path / "win" / ru.staging_key("z")
    service._stage_for_removal(stage)
    assert str(stage) in service._unpack_owned_stages()
    service._remove_unpacked()
    assert str(stage) not in service._unpack_owned_stages()
