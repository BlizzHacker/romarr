"""Fuzz target: DAT parsing (Logiqx XML and ClrMamePro text).

DATs are downloaded from third-party mirrors, so the parser is handed attacker
controllable text. Contract under test: `parse_dat` never raises and always
returns a `Dat`, whatever the input; malformed input is ignored with a warning.
"""
import logging
import sys

import atheris

with atheris.instrument_imports():
    from romarr.dat import Dat, parse_dat

logging.disable(logging.CRITICAL)


def test_one_input(data: bytes) -> None:
    provider = atheris.FuzzedDataProvider(data)
    body = provider.ConsumeUnicodeNoSurrogates(provider.remaining_bytes())
    dat = parse_dat(body)
    if not isinstance(dat, Dat):
        raise AssertionError("parse_dat must return a Dat")


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
