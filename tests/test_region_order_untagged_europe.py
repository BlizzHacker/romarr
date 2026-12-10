"""Region order must hold for untagged No-Intro dumps (Discord, Dec 2026).

With regions "germany,europe,world,uk,usa,japan" and languages German,
English, the plan kept "ACME Animation Factory (USA)" and called the Europe
dump "same region rank". No-Intro leaves the language tag off an English-only
Europe dump, so Europe should win on region.
"""

from romarr.collections import MISSING, Policy, build_plan
from romarr.dat import parse_dat

_DAT = """\
clrmamepro (
\tname "Nintendo - Super Nintendo Entertainment System"
\tversion "2026.12.01"
)

game (
\tname "ACME Animation Factory (USA)"
\trom ( name "ACME Animation Factory (USA).sfc" size 100 crc aaaaaaaa )
)

game (
\tname "ACME Animation Factory (Europe)"
\tcloneof "ACME Animation Factory (USA)"
\trom ( name "ACME Animation Factory (Europe).sfc" size 100 crc bbbbbbbb )
)

game (
\tname "Bravo (Germany)"
\trom ( name "Bravo (Germany).sfc" size 100 crc cccccccc )
)

game (
\tname "Bravo (USA)"
\tcloneof "Bravo (Germany)"
\trom ( name "Bravo (USA).sfc" size 100 crc dddddddd )
)
"""

POLICY = Policy(
    regions=("germany", "europe", "world", "uk", "usa", "japan"),
    preferred_languages=("German", "English", "Global"),
    translation_policy="fill",
    translation_langs=("de", "en"),
)


def _rows():
    return {t.parent: t for t in build_plan(parse_dat(_DAT), {}, POLICY).titles}


def test_untagged_europe_dump_outranks_usa():
    row = _rows()["ACME Animation Factory"]
    assert row.name == "ACME Animation Factory (Europe)"
    assert row.status == MISSING
    assert "region EUROPE is 2 of 6" in row.chosen_because
    lost = dict(row.discarded)
    assert "same region rank" not in lost["ACME Animation Factory (USA)"]


def test_untagged_german_dump_wins_for_a_german_first_set():
    row = _rows()["Bravo"]
    assert row.name == "Bravo (Germany)"
    assert "language German is 1 of" in row.chosen_because
