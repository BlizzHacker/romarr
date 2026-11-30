"""Fuzz target: release-title matching and tag detection.

Indexers return arbitrary release titles. Scoring a wrong file does not raise,
but a crash or a pathological regular expression stalls the whole search.
Contract under test: these pure functions never raise and return quickly (the
fuzzer's per-input timeout catches a catastrophic regex).
"""
import sys

import atheris

with atheris.instrument_imports():
    from romarr.selection import detect_regions, is_foreign_language_tag, title_matches


def test_one_input(data: bytes) -> None:
    provider = atheris.FuzzedDataProvider(data)
    release = provider.ConsumeUnicodeNoSurrogates(provider.ConsumeIntInRange(0, 512))
    wanted = provider.ConsumeUnicodeNoSurrogates(provider.ConsumeIntInRange(0, 128))
    title_matches(release, wanted)
    is_foreign_language_tag(release)
    detect_regions(release)


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
