"""Regional English tags (`En-US,En-GB`) count as English (#507)."""

from romarr.dat import game_languages, normalise_lang, parse_dat_languages
from romarr.dat_table import Game
from romarr.hub import build_igir_command

POWER_QUEST = "Power Quest (USA) (En-US,En-GB,Fr,De,Es,It) (SGB Enhanced) (GB Compatible)"


def test_regional_subtags_fold_to_the_language():
    assert normalise_lang("En-US") == "en"
    assert normalise_lang("pt_BR") == "pt"
    assert normalise_lang("English") == "en"
    assert parse_dat_languages("En-US,En-GB,Fr") == ("en", "fr")


def test_title_with_regional_english_reads_as_english():
    assert game_languages(Game(name=POWER_QUEST)) == ("en", "fr", "de", "es", "it")
    assert game_languages(Game(name="Some Game (USA) (Fr,En-US)")) == ("fr", "en")
    assert game_languages(Game(name="Pro Pool (USA) (En,Fr,De)")) == ("en", "fr", "de")
    # A region group is still not mistaken for languages.
    assert game_languages(Game(name="Contra (USA)")) == ()


def test_strict_languages_never_hands_igir_a_hard_language_gate():
    cmd = build_igir_command({
        "single": True, "prefer_regions": ["USA", "WORLD"], "prefer_languages": ["EN"],
        "strict_regions": True, "strict_languages": True,
        "input_dirs": ["/in"], "dat_dirs": ["/dats"], "output_dir": "/out",
    })
    assert "--filter-language" not in cmd
    assert cmd[cmd.index("--filter-region") + 1] == "USA,WORLD"
    assert cmd[cmd.index("--prefer-language") + 1] == "EN"


def test_explicit_language_filter_is_still_honoured():
    cmd = build_igir_command({"filter_languages": ["en"], "input_dirs": ["/in"],
                              "dat_dirs": ["/dats"], "output_dir": "/out"})
    assert cmd[cmd.index("--filter-language") + 1] == "EN"
