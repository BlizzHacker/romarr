"""Exercise filtered pytest batches without starting a full suite."""
from threading import Barrier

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

    def run_batch(batch, pytest_args):
        """Require both parallel batches to reach the barrier before returning."""
        if batch == ["tests/test_manual_upload.py"]:
            assert sorted(completed) == ["tests/test_a.py", "tests/test_b.py"]
        else:
            workers.wait(timeout=5)
            completed.extend(batch)
        return 0

    monkeypatch.setattr(run_platform_suite, "run_batch", run_batch)
    assert run_platform_suite.main([]) == 0
