"""Fuzz target: the folder-confinement check behind every request-supplied path.

Contract under test: `confined` either raises ValueError or returns a path that
is the root itself or lies strictly beneath it; it never returns anything that
escapes the configured root, however the path is spelled.
"""
import os
import sys
import tempfile

import atheris

with atheris.instrument_imports():
    from romarr.path_guard import confined

ROOT = os.path.realpath(tempfile.mkdtemp(prefix="romarr-fuzz-root-"))
os.makedirs(os.path.join(ROOT, "roms"), exist_ok=True)


def test_one_input(data: bytes) -> None:
    provider = atheris.FuzzedDataProvider(data)
    spelling = provider.ConsumeUnicodeNoSurrogates(provider.ConsumeIntInRange(0, 256))
    candidates = (spelling, os.path.join(ROOT, spelling), os.path.join(ROOT, "roms", spelling))
    for value in candidates:
        try:
            result = confined(value, [ROOT])
        except ValueError:
            continue
        if result != ROOT and not result.startswith(ROOT + os.sep):
            raise AssertionError(f"confined() returned a path outside the root: {result!r}")


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
