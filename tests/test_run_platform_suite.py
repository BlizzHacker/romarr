"""Exercise filtered pytest batches without starting a full suite."""
from contextlib import nullcontext
from threading import Barrier
from types import SimpleNamespace

import pytest

from scripts import run_platform_suite


@pytest.mark.parametrize(("statuses", "expected"), [((5, 0), 0), ((5, 5), 5), ((5, 1), 1)])
def test_batch_exit_status_for_filtered_suite(tmp_path, monkeypatch, statuses, expected):
    """Empty batches are harmless when a selected test passes."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests").mkdir()
    for index in range(33):
        (tmp_path / "tests" / f"test_{index:02}.py").touch()
    results = iter(statuses)

    def run_batch(batch, pytest_args):
        """Verify the selector reaches each batch and return its status."""
        assert pytest_args == ["-k", "selected"]
        assert batch
        return next(results)

    monkeypatch.setattr(run_platform_suite, "run_batch", run_batch)
    assert run_platform_suite.main(["-k", "selected"]) == expected


def test_parallel_batches_finish_before_serial_module(tmp_path, monkeypatch):
    """Run disjoint batches concurrently, then run the exclusive module alone."""
    monkeypatch.chdir(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("test_a.py", "test_b.py", "test_manual_upload.py"):
        (tests / name).touch()
    monkeypatch.setattr(run_platform_suite, "BATCH_SIZE", 1)
    workers = Barrier(2)
    completed = []
    serial_runs = []

    def run_batch(batch, pytest_args):
        """Require both parallel batches to reach the barrier before returning."""
        if batch == ["tests/test_manual_upload.py"]:
            assert sorted(completed) == ["tests/test_a.py", "tests/test_b.py"]
            serial_runs.append(batch)
        else:
            workers.wait(timeout=5)
            completed.extend(batch)
        return 0

    monkeypatch.setattr(run_platform_suite, "run_batch", run_batch)
    assert run_platform_suite.main([]) == 0
    assert serial_runs == [["tests/test_manual_upload.py"]]



def test_macos_prioritizes_batch_containing_switch_pack(tmp_path, monkeypatch):
    """The slow module can occur anywhere within its existing batch."""
    monkeypatch.chdir(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("test_a.py", "test_b.py", "test_c.py", "test_switch_pack.py"):
        (tests / name).touch()
    monkeypatch.setattr(run_platform_suite, "BATCH_SIZE", 2)
    monkeypatch.setattr(run_platform_suite, "MAX_CONCURRENT_BATCHES", 1)
    monkeypatch.setattr(run_platform_suite, "sys", SimpleNamespace(platform="darwin"))
    batches = []

    def run_batch(batch, pytest_args):
        batches.append(batch)
        return 0

    monkeypatch.setattr(run_platform_suite, "run_batch", run_batch)
    assert run_platform_suite.main([]) == 0
    assert batches == [
        ["tests/test_c.py", "tests/test_switch_pack.py"],
        ["tests/test_a.py", "tests/test_b.py"],
    ]


def test_batch_prints_output_before_process_exits(monkeypatch, capsys):
    """Expose partial pytest logs before waiting for the subprocess."""
    def wait():
        assert "[test_example.py] pytest reached setup" in capsys.readouterr().out
        return 1

    process = SimpleNamespace(stdout=iter(["pytest reached setup\n"]), wait=wait)
    monkeypatch.setattr(run_platform_suite.subprocess, "Popen", lambda *a, **kw: nullcontext(process))
    assert run_platform_suite.run_batch(["tests/test_example.py"], []) == 1
    assert "[test_example.py] Finished batch (exit 1)" in capsys.readouterr().out
