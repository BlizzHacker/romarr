#!/usr/bin/env python3
"""Check byte parity of a clean installed ROM Hub validator and the reviewed RC.

Run with `python -I` in a disposable venv using the exact previously attested
wheel, installed with --no-deps --no-compile. This tool never imports ROM Hub
and grants no runtime trust.
"""
from argparse import ArgumentParser
from hashlib import file_digest
from importlib.machinery import PathFinder
from importlib.metadata import PackageNotFoundError, distribution
import os
from pathlib import Path, PurePosixPath
import sys
from zipfile import ZipFile


WHEEL_SHA = "3cef0155cd702555689fcd3460e2af4c7a27370df5823564394202a42706eb14"
SDK_VERSION = "0.1.0rc1"
REQUIRED = {"__init__.py", "host_companion.py",
            "host_companions/romm-on-demand.host-companion.json"}


def check_payload(wheel: Path, package: Path, *, expected_sha: str) -> int:
    if package.is_symlink() or not package.is_dir():
        raise ValueError("Expected a regular installed ROM Hub package directory")
    with wheel.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != expected_sha:
            raise ValueError("Wheel does not match the reviewed release digest")
        source.seek(0)
        with ZipFile(source) as archive:
            expected = {}
            for entry in archive.infolist():
                if not entry.filename.startswith("rom_hub/") or entry.is_dir():
                    continue
                name = entry.filename.removeprefix("rom_hub/")
                path = PurePosixPath(name)
                if (not name or path.is_absolute() or path.as_posix() != name
                        or ".." in path.parts or "\\" in name or name in expected):
                    raise ValueError("Invalid or duplicate SDK wheel member")
                expected[name] = entry
            if REQUIRED - expected.keys():
                raise ValueError("Wheel lacks required host companion validator files")
            actual = set()
            for root, folders, files in os.walk(package, followlinks=False):
                parent = Path(root)
                if any((parent / child).is_symlink() for child in folders + files):
                    raise ValueError("Unexpected symlink in installed ROM Hub package")
                for name in files:
                    child = parent / name
                    if not child.is_file():
                        raise ValueError("Unexpected nonregular SDK file")
                    actual.add(child.relative_to(package).as_posix())
            if actual != expected.keys():
                raise ValueError("Installed SDK files do not match the reviewed wheel")
            for name, entry in expected.items():
                with archive.open(entry) as archived, (package / name).open("rb") as installed:
                    if (file_digest(archived, "sha256").digest()
                            != file_digest(installed, "sha256").digest()):
                        raise ValueError(f"Installed SDK bytes differ: {name}")
            return len(expected)


def main(argv=None) -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    args = parser.parse_args(argv)
    if not sys.flags.isolated or sys.prefix == sys.base_prefix:
        parser.exit(1, "Use python -I in a clean disposable virtual environment.\n")
    try:
        sdk = distribution("rom-hub")
        package = Path(sdk.locate_file("rom_hub"))
        entrypoint = package / "__init__.py"
        spec = PathFinder.find_spec("rom_hub")
        if (sdk.version != SDK_VERSION
                or not package.resolve().is_relative_to(Path(sys.prefix).resolve())
                or spec is None or spec.origin is None
                or Path(spec.origin).resolve() != entrypoint.resolve()):
            raise ValueError("Resolved SDK is not the reviewed installation in this venv")
        count = check_payload(args.wheel, package, expected_sha=WHEEL_SHA)
    except (OSError, ValueError, PackageNotFoundError) as error:
        parser.exit(1, f"Installed ROM Hub validator verification failed: {error}\n")
    print(f"Verified ROM Hub {SDK_VERSION}: {count} installed SDK files match the reviewed wheel.")


if __name__ == "__main__":
    main()
