"""Which platform a source's own words say a release is for.

Torrent and Usenet indexers file releases under categories, and the scorer
refuses a PC category for a console request. Archive.org has no categories for
machines it cannot emulate, such as the Xbox 360, so its title alone cannot
tell a console copy from the PC one. Its tags and description often can.

`read` turns those words into what the scorer already understands: a platform
hint, and a reason to leave a release for a person to choose when the words do
not settle it. It never scores anything itself.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import NamedTuple

from .platforms import PLATFORMS, Platform, same_machine

UNCONFIRMED = "platform unconfirmed: choose it yourself if it is the right one"
DEVELOPMENT = "looks like a development build, demo or press material"
EXTRA_WORDS = "the title says more than the game's name"
ONE_DISC = "one disc of a game that may have more"

#: Labels for a PC that do not say whether it runs DOS or Windows. The
#: catalogue lists some under one of the two, so `_named` returns `_PC` for
#: them and `read` lets it stand for whichever was asked for.
_PC = "pc"
_PC_NAMES = ("pc", "ibm pc", "ibm pc compatible", "pc game", "pc games")
_WINDOWS_NAMES = ("windows game", "win95", "win98", "winxp", "win32", "win64")

#: Machines the catalogue does not have, whose names contain one it does.
#: Without them "Xbox One" would read as the original Xbox.
_UNCATALOGUED = {
    "xbox one": "xbox-one", "xbone": "xbox-one", "xb1": "xbox-one",
    "xbox series": "xbox-series", "xbox series x": "xbox-series",
    "xbox series s": "xbox-series", "xbox series x s": "xbox-series",
}

#: Names that say nothing about a machine without more words around them.
_NOT_NAMES = frozenset({"nintendo", "sega", "sony", "atari", "microsoft"})

#: One-word names that are safe to read in prose. Others ("switch", "saturn",
#: "gb") are ordinary words or units there, though they are fine as tags.
_PROSE_WORDS = frozenset({"wii", "xbox", "playstation", "gamecube", "dreamcast",
                          "windows", "pc"})

#: A platform named beside one of these is something the game works with, not
#: what the file is for: "works with an Xbox 360 controller".
_ONLY_RELATED = re.compile(
    r"\b(?:controllers?|gamepads?|joysticks?|pads?|remotes?|compatible with|compatibility|works?|runs?|"
    r"playable|plays?|support\w*|emulat\w*|xenia|dolphin|cemu|rpcs3|ports?|ported|"
    r"also|versions? of|unlike|not)\b", re.IGNORECASE)
#: What only a PC copy says about itself.
_PC_COPY = re.compile(
    r"\b(?:exe|installer|setup|repack\w*|crack\w*|steam|gog|gfwl|directx|fitgirl|dodi)\b",
    re.IGNORECASE)

_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_BUILD_DATE = re.compile(
    rf"\([^()]*\b(?:{_MONTHS})[a-z]*\.? \d{{1,2}},? \d{{4}}[^()]*\)", re.IGNORECASE)
_DEVELOPMENT_WORDS = re.compile(
    r"\b(?:proto(?:type)?s?|press ?kits?|debug|beta|alpha|demos?|corrupt)\b", re.IGNORECASE)
_DEVELOPMENT_COLLECTION = re.compile(r"proto|press-?kit", re.IGNORECASE)
_DISC = re.compile(r"\b(?:disc|disk|dvd|cd) ?\d+\b", re.IGNORECASE)
_BRACKETED = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
#: Words beside a game's name that only say what kind of file it is.
_FILE_WORDS = frozenset({
    "rom", "iso", "wbfs", "wad", "nkit", "rvz", "xci", "nsp", "pkg", "god", "xex",
    "zip", "rar", "7z", "file", "game", "disc", "disk", "dvd", "full", "retail",
    "redump", "usa", "us", "europe", "eu", "japan", "pal", "ntsc", "en", "eng",
    "english", "multi", "the",
})
#: What brackets may hold and still leave the title a plain copy of the game:
#: regions, languages, revisions, years, title IDs and dump marks.
_BRACKET_WORDS = _FILE_WORDS | frozenset({
    "u", "e", "j", "w", "world", "uk", "asia", "korea", "china", "australia", "canada",
    "brazil", "france", "germany", "italy", "spain", "russia", "scandinavia", "region",
    "free", "rf", "all", "regions", "ja", "jp", "fr", "de", "es", "it", "nl", "pt", "sv",
    "no", "da", "fi", "zh", "ko", "pl", "ru", "cs", "hu", "sk", "tr", "el", "ar", "he",
    "french", "german", "italian", "spanish", "japanese", "russian", "rev", "version",
    "verified", "good", "xgd2", "xgd3", "jtag", "rgh", "x360",
})
_BRACKET_CODE = re.compile(r"v?\d{1,4}|rev[a-z0-9]|multi\d+|[0-9a-f]{8}")
_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9"}
_APOSTROPHE = re.compile(r"['\u2018\u2019`]")
_NON_WORD = re.compile(r"[\W_]+")


class Evidence(NamedTuple):
    """A platform slug for `Release.platform_hint`, and why only a person may grab it."""

    hint: str
    manual_only: str


def _fold(text: str) -> str:
    """`text` as lowercase words: no accents or punctuation, numerals as digits."""
    plain = unicodedata.normalize("NFKD", str(text or "")).casefold()
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    words = _NON_WORD.sub(" ", _APOSTROPHE.sub("", plain)).split()
    return " ".join(_ROMAN.get(word, word) for word in words)


def _build_names() -> list[tuple[str, str]]:
    """Every (folded name, slug), longest first so "xbox 360" beats "xbox"."""
    names = ({(name, _PC) for name in _PC_NAMES} | {(name, "win") for name in _WINDOWS_NAMES}
             | set(_UNCATALOGUED.items()))
    for platform in PLATFORMS:
        for name in (platform.slug, platform.name, *platform.aliases):
            folded = _fold(name)
            if (len(folded) > 1 and not folded.isdigit()
                    and folded not in _NOT_NAMES and folded not in _PC_NAMES):
                names.add((folded, platform.slug))
    return sorted(names, key=lambda pair: (-len(pair[0]), pair))


_NAMES = _build_names()


def _pieces(source: str, text: str) -> list[str]:
    """`text` in the pieces a platform name has to fit inside.

    Names are never read across a bracket, a tag or a sentence: "(Wii) (U)" is
    a Wii game from the USA. A tag that is only a number belongs to the one
    before it, because uploaders write "Xbox; 360".
    """
    if source == "description":
        return [part for part in re.split(r"[.!?;:()\[\]\n]+", text)
                if not _ONLY_RELATED.search(part)]
    parts: list[str] = []
    for part in re.split(r"[;,|/()\[\]{}]+", text):
        if parts and part.strip().isdigit():
            parts[-1] += " " + part.strip()
        else:
            parts.append(part)
    return [part for part in parts if source == "title" or not _ONLY_RELATED.search(part)]


def _named(pieces: Iterable[str], vague: set[str], *, prose: bool = False) -> set[str]:
    """Slugs of the platforms the pieces name as whole words, less the `vague` names."""
    found = set()
    for piece in pieces:
        left = f" {_fold(piece)} "
        for name, slug in _NAMES:
            if prose and " " not in name and name not in _PROSE_WORDS and not (
                    any(c.isdigit() for c in name) and any(c.isalpha() for c in name)):
                continue
            if f" {name} " in left:
                if name not in vague:
                    found.add(slug)
                # Taken out, so a longer name is not read again as a shorter one.
                left = left.replace(f" {name} ", " | ")
    return found


def _vague_names(wanted: Platform) -> set[str]:
    """Other machines' names that only begin the wanted one's: "Xbox" for the 360.

    People tag a 360 game "xbox", so that word is evidence neither way. Only
    the word is: "PSX" still says PlayStation 1 to a PlayStation 3 search.
    """
    mine = [name for name, slug in _NAMES if slug == wanted.slug]
    return {name for name, slug in _NAMES
            if slug != wanted.slug and any(own.startswith(name + " ") for own in mine)}


def _without_game(text: str, names: list[str]) -> str:
    """Folded `text` without the game's own name, under any title it has."""
    left = f" {_fold(text)} "
    for name in names:
        left = left.replace(f" {name} ", " | ")
    return left


def _says_more(title: str, names: list[str]) -> bool:
    """Whether the title goes beyond the game, a platform and the format.

    "Halo 3 Xbox 360 Fileshare Files" names the game and the machine and is
    neither: a category would have said so, and here nothing else does.
    """
    def unexplained(text: str) -> list[str]:
        left = _without_game(text, names)
        for name, _ in _NAMES:
            left = left.replace(f" {name} ", " ")
        return [word for word in left.replace("|", " ").split() if word not in _FILE_WORDS]

    return bool(unexplained(_BRACKETED.sub(" ", title))) or any(
        word not in _BRACKET_WORDS and not _BRACKET_CODE.fullmatch(word)
        for part in _BRACKETED.findall(title) for word in unexplained(part))


def read(wanted: Platform, game: str, title: str, *, subjects: str = "",
         collections: str = "", description: str = "",
         aliases: Iterable[str] = ()) -> Evidence:
    """What a source says about one release found while looking for `wanted`.

    The title counts first, then the tags, then the description. The first
    that names the wanted platform and no other settles it. Tags that name
    only other platforms are a contradiction, which the scorer refuses. A
    description is prose and may mention any machine, so it can confirm a
    platform but never rule one out.
    """
    # "The Orange Box" is also filed as "Orange Box, The".
    names = sorted({re.sub(r"^the ", "", _fold(name)) for name in (game, *aliases)} - {""},
                   key=lambda name: (-len(name), name))

    manual = ""
    if (_BUILD_DATE.search(title)
            or _DEVELOPMENT_WORDS.search(_without_game(f"{title} ; {subjects}", names))
            or _DEVELOPMENT_COLLECTION.search(collections)):
        manual = DEVELOPMENT
    elif _DISC.search(_without_game(title, names)):
        manual = ONE_DISC
    elif _says_more(title, names):
        manual = EXTRA_WORDS

    vague = _vague_names(wanted)
    pc = wanted.slug if wanted.slug in ("dos", "win") else "win"
    for source, text in (("title", title), ("tags", subjects), ("description", description)):
        # "Wii Sports" names the Wii without saying what the file is for.
        pieces = [_without_game(piece, names) for piece in _pieces(source, text)]
        found = {pc if slug == _PC else slug
                 for slug in _named(pieces, vague, prose=source == "description")}
        mine = {slug for slug in found if same_machine(slug, wanted.slug)}
        others = found - mine
        if others and not mine and source == "tags":
            return Evidence(min(others), manual)
        if others or (pc != wanted.slug and _PC_COPY.search(_without_game(text, names))):
            break
        if mine:
            return Evidence(wanted.slug, manual)
    return Evidence("", manual or UNCONFIRMED)
