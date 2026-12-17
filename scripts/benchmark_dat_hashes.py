"""Read-only loose-file hash comparison. Run from the checkout with python -m scripts.benchmark_dat_hashes."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
from pathlib import Path
import stat
import sys
import time

from romarr.dat import file_hash_variants

MAX_FILES = 256
MAX_BYTES = 4 * 1024**3
ARCHIVES = {".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz"}


def fingerprint(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("Expected regular, non-symlink sample files")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def prepare(paths):
    if not 1 <= len(paths) <= MAX_FILES:
        raise ValueError("Expected 1–256 explicit sample files")
    rows = []
    seen = set()
    total = 0
    for path in paths:
        if path.suffix.lower() in ARCHIVES:
            raise ValueError("Use loose sample files, not archives")
        ident = fingerprint(path)
        key = (ident[:2] if ident[1] else path.resolve())
        if key in seen:
            raise ValueError("Duplicate sample file")
        seen.add(key)
        total += ident[2]
        if total > MAX_BYTES:
            raise ValueError("Sample corpus exceeds 4 GiB")
        rows.append((path, ident))
    return rows, total


def hash_sample(row):
    path, expected = row
    if fingerprint(path) != expected:
        raise ValueError("A sample changed during benchmark")
    result = file_hash_variants(path)
    if fingerprint(path) != expected:
        raise ValueError("A sample changed during benchmark")
    return result


def run(rows, workers, total, progress):
    executor = ThreadPoolExecutor(max_workers=workers)
    pending = {}
    results = [None] * len(rows)
    work = iter(enumerate(rows))
    started = time.perf_counter()
    cpu = time.process_time()

    def submit():
        for index, row in work:
            pending[executor.submit(hash_sample, row)] = index
            break

    try:
        for _ in range(workers):
            submit()
        done_count = 0
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                results[pending.pop(future)] = future.result()
                done_count += 1
            for _ in done:
                submit()
            if progress and (done_count == len(rows) or done_count % 16 == 0):
                print(f"{workers} worker(s): {done_count}/{len(rows)}", file=sys.stderr)
    finally:
        executor.shutdown(cancel_futures=True)
    elapsed = time.perf_counter() - started
    return results, dict(workers=workers, elapsed_seconds=elapsed,
                         cpu_seconds=time.process_time() - cpu,
                         mib_per_second=total / 1024**2 / elapsed if elapsed else 0.0)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--medium", choices=("hdd", "ssd", "nas", "fixture"), default="fixture")
    parser.add_argument("--json", action="store_true", help="Write aggregate JSON to stdout")
    parser.add_argument("paths", type=Path, nargs="+", metavar="SAMPLE_FILE")
    args = parser.parse_args(argv)
    try:
        rows, total = prepare(args.paths)
        baseline, _ = run(rows, 1, total, False)
        report = []
        for pair in range(args.pairs):
            for workers in ((1, 2) if pair % 2 == 0 else (2, 1)):
                values, metrics = run(rows, workers, total, not args.json)
                if values != baseline:
                    raise ValueError("Hash variants disagreed between passes")
                report.append(dict(pair=pair + 1, **metrics))
        output = dict(medium=args.medium, files=len(rows), bytes=total,
                      hash_variants_match=True, untimed_warmup=True, passes=report)
        if args.json:
            print(json.dumps(output))
        else:
            print(f"{args.medium}: {len(rows)} files, {total} bytes, identical hash variants")
            for row in report:
                print(f"pair {row['pair']}, {row['workers']} worker(s): "
                      f"{row['elapsed_seconds']:.3f}s, {row['mib_per_second']:.2f} MiB/s, "
                      f"{row['cpu_seconds']:.3f}s CPU")
        return 0
    except KeyboardInterrupt:
        print("Benchmark interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError):
        print("Benchmark failed: unreadable, invalid, or changed fixture, or hash mismatch.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
