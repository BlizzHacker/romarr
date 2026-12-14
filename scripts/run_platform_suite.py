"""Run pytest in bounded subprocesses on each supported platform."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from pytest import ExitCode


BATCH_SIZE = 32
MAX_CONCURRENT_BATCHES = 2
# This module includes a 4 GiB loopback upload and needs the runner to itself.
SERIAL_MODULES = {"tests/test_manual_upload.py"}


def run_batch(batch: list[str], pytest_args: list[str]) -> int:
    """Run one batch and keep its output together in the CI log."""
    print(f"Test batch starting with {batch[0]} ({len(batch)} modules)", flush=True)
    with TemporaryDirectory(prefix="romarr-pytest-") as directory:
        log = Path(directory) / "pytest.log"
        with log.open("w", encoding="utf-8") as output:
            result = subprocess.run(
                [
                    sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfsE",
                    *pytest_args, "--basetemp", str(Path(directory) / "fixtures"), *batch,
                ],
                stdout=output,
                stderr=subprocess.STDOUT,
                check=False,
            )
        print(f"Finished batch starting with {batch[0]} (exit {result.returncode})", flush=True)
        print(log.read_text(encoding="utf-8", errors="replace"), end="", flush=True)
    return result.returncode


def main(pytest_args: list[str]) -> int:
    """Run every module once and fail on test errors or an empty suite."""
    modules = sorted(
        path.as_posix()
        for path in Path("tests").rglob("*.py")
        if path.name.startswith("test_") or path.name.endswith("_test.py")
    )
    if not modules:
        raise SystemExit("No pytest modules found in tests/")

    parallel_modules = [module for module in modules if module not in SERIAL_MODULES]
    batches = [
        parallel_modules[start:start + BATCH_SIZE]
        for start in range(0, len(parallel_modules), BATCH_SIZE)
    ]
    if sys.platform == "darwin":
        # Start the longest measured macOS batch while the second worker handles the others.
        batches.sort(key=lambda batch: batch[0] != "tests/test_switch_pack.py")
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_BATCHES) as pool:
        results = [pool.submit(run_batch, batch, pytest_args) for batch in batches]
        statuses = [result.result() for result in results]
    serial_modules = sorted(SERIAL_MODULES.intersection(modules))
    if serial_modules:
        statuses.append(run_batch(serial_modules, pytest_args))

    if any(status not in (ExitCode.OK, ExitCode.NO_TESTS_COLLECTED) for status in statuses):
        return 1
    if ExitCode.OK in statuses:
        return ExitCode.OK
    # Match pytest for an empty selection across the entire suite.
    return ExitCode.NO_TESTS_COLLECTED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
