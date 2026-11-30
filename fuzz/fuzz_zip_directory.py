"""Fuzz target: the ZIP central-directory preflight.

Downloaded archives are attacker controlled, and ROMarr checks their metadata
before opening them. Contract under test: `check_zip_central_directory` either
returns or raises ValueError / zipfile.BadZipFile; any other exception, or a
hang, is a bug.
"""
import sys
import tempfile
import zipfile
from pathlib import Path

import atheris

with atheris.instrument_imports():
    from romarr.nested_zip import check_zip_central_directory

WORKDIR = Path(tempfile.mkdtemp(prefix="romarr-fuzz-zip-"))
TARGET = WORKDIR / "input.zip"


def test_one_input(data: bytes) -> None:
    TARGET.write_bytes(data)
    try:
        check_zip_central_directory(TARGET, max_members=64)
    except (ValueError, zipfile.BadZipFile):
        pass


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
