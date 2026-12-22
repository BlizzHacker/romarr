"""Update versions: read the number a release or file states, and compare two.

An update goes by numbers that say nothing about each other. A Switch file
carries the title version the console counts in steps of 65536 (``[v131072]``),
while the release it came in is named after the version the game shows
(``Update v1.0.2``). PlayStation packages say ``A0105``, Xbox 360 counts title
updates. So a version here is a number *and* its scheme, and `compare` answers
None when the order is not certain.

Being wrong costs more than not knowing: an update taken for an old one is
never fetched. A title is therefore only read when everything in it that could
be a number is accounted for. A range, a build suffix, a file size or a
firmware number makes it None, and so do two different versions.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import zip_longest
from typing import Callable

from .game_packages import identify

#: The version of a title as the console's installer counts it.
TITLE = "title"
#: The version the game shows: 1.0.2, 4.04c, 01.05.
DOTTED = "dotted"
#: Xbox 360 title updates: "Title Update 5", "TU5".
NUMBER = "number"

#: Platforms where a newer update holds everything an older one did. PS3
#: updates and PC patches often have to be applied one after the other, so
#: there an older one can be exactly what is missing.
CUMULATIVE_PLATFORMS = ("switch", "switch-2", "ps4", "ps5", "psvita", "3ds", "wiiu", "xbox360")

_SWITCH = ("switch", "switch-2")
_PLAYSTATION = ("ps4", "ps5", "psvita")
#: No release title is longer; what is, is not worth reading.
_MAX_TITLE = 400

#: "v131072" and "[131072]". A Switch counts in steps of 65536, which is what
#: tells such a number from any other.
_SWITCH_NUMBER = re.compile(
    r"(?<![A-Za-z0-9])v(\d{5,10})(?![A-Za-z0-9]|\.\d)|[\[(](\d{5,10})[\])]", re.I)
_SWITCH_STEP = 0x10000
#: 3DS and Wii U title versions, in steps of 16: "[v1040]".
_CTR_NUMBER = re.compile(r"[\[(]v(\d{2,5})[\])]", re.I)
_APP_VERSION = re.compile(r"(?<![A-Za-z0-9])A(\d{2})(\d{2})(?=[-_ ]V\d{4})", re.I)
_TITLE_UPDATE = re.compile(r"(?<![A-Za-z0-9])(?:TU|title[ ._-]update)[ ._-]?(\d{1,3})(?![A-Za-z0-9])", re.I)

#: "[FW 18.0.1]", "(requires v1.0.0)": about something else.
_ASIDE = re.compile(r"[\[(]\s*(?:[co]?fw|firmware|requires?|for)\b[^\])]*[\])]", re.I)
_BACKPORT = re.compile(r"(?<![a-z0-9])backport(?:ed)?(?![a-z0-9])", re.I)
_EXTENSION = re.compile(r"\.(?:nsp|nsz|xci|xcz|pkg|cia|vpk|rar|zip|7z)$", re.I)
_GROUP = re.compile(r"-(?!TU\d)(?=[A-Za-z0-9]*[A-Za-z]{2})[A-Za-z0-9]+(?:-[A-Za-z]+)?$")
#: A number with its dotted parts, a word, or a joining sign. Only a number
#: has parts: in "NSW.Hotfix.2" the 2 stands by itself.
_TOKEN = re.compile(r"v?\d[^\W_]*(?:\.\d[^\W_]*)*|[^\W_]+|[+&]", re.I)
_VERSION = re.compile(r"(v)?(\d{1,4}(?:\.\d{1,7}){1,3})([a-f]?)", re.I)
_YEAR = re.compile(r"(?:19|20)\d{2}")
_UPDATE = re.compile(r"updates?|upd", re.I)
_JOIN = re.compile(r"[+&]|and|with|incl|including", re.I)
_DLC = re.compile(r"dlcs?|addons?", re.I)
#: Words that say nothing about a version: consoles, formats, regions,
#: languages, serials, title IDs, years and "INTERNAL".
_NEUTRAL = re.compile(
    r"nsw2?|ns2?|nintendo|switch|eshop|nsp|nsz|xci|xcz|ps[45v]|psvita|vita|playstation|pkg|vpk|"
    r"n?3ds|cia|wii|wiiu|xbox|xbox360|x360|360|digital|ver|version|"
    r"usa?|eu|eur|europe|jpn?|japan|asia|kor|korea|world|en|english|fr|es|it|ja|multi\d*|"
    r"[a-z]{4}\d{5}|[0-9a-f]{16}|v0|(?:19|20)\d{2}|internal", re.I)
#: A word that is a number, or could be a version with something added.
_NUMBER_WORD = re.compile(r"[a-z]{0,3}\d+(?:\.\d+)*[a-z]{0,2}\d*", re.I)
#: Words that make it something other than that version.
_CHANGED = re.compile(
    r"(?<![a-z0-9])(?:patch(?:es)?|hot[ ._-]?fix(?:es|ed)?\d*|hf\d*|beta\d*|alpha\d*|rc\d*|rev\d*|"
    r"build\d*|patch\d+|proper|repack|fix(?:ed)?\d*|backport(?:ed)?)(?![a-z0-9])", re.I)


@dataclass(frozen=True)
class Version:
    """One update version: its scheme, its parts as written, and a letter."""

    scheme: str
    parts: tuple[str, ...]
    letter: str = ""

    @property
    def key(self) -> str:
        """A text form `from_key` reads back, for an import preview."""
        return f"{self.scheme}:{'.'.join(self.parts)}{self.letter}"

    def __str__(self) -> str:
        return ("TU" if self.scheme == NUMBER else "v") + ".".join(self.parts) + self.letter


def title_version(number: int) -> Version:
    """The version for a title version number read from a package."""
    return Version(TITLE, (str(int(number)),))


def app_version(major: str, minor: str) -> Version:
    """The version for a PlayStation NN.NN application version."""
    return Version(DOTTED, (major, minor))


def from_key(key: str) -> Version | None:
    """The version a `Version.key` was made from; None for anything else."""
    scheme, _, rest = str(key or "").partition(":")
    found = re.fullmatch(r"(\d+(?:\.\d+)*)([a-z]?)", rest)
    if found is None or scheme not in (TITLE, DOTTED, NUMBER):
        return None
    return Version(scheme, tuple(found.group(1).split(".")), found.group(2))


def compare(a: Version | None, b: Version | None) -> int | None:
    """-1, 0 or 1 as `a` is older than, the same as or newer than `b`.

    None when that is not certain: another scheme, a letter on one side only
    (a fix or a beta), or a number that sorts one way as a decimal and the
    other as a counter, such as "1.10" and "1.9" or "1.09" and "1.1".
    """
    if a is None or b is None or a.scheme != b.scheme:
        return None
    counted = min(len(a.parts), len(b.parts)) > 2       # 1.10.0: nobody writes decimals so
    for index, (left, right) in enumerate(zip_longest(a.parts, b.parts, fillvalue="0")):
        order = (int(left) > int(right)) - (int(left) < int(right))
        if index and len(left) != len(right) and (int(left) or int(right)):
            width = max(len(left), len(right))
            as_decimal = int(left.ljust(width, "0")) - int(right.ljust(width, "0"))
            padded = any(part[0] == "0" and int(part) for part in (left, right))
            if order * as_decimal <= 0 and (padded or not counted):
                return None
        if order:
            return order
    if a.letter == b.letter:
        return 0
    return (1 if a.letter > b.letter else -1) if a.letter and b.letter else None


def _installer_numbers(text: str, platform_slug: str) -> set[Version]:
    """Every version stated the way the platform's own installer counts it."""
    if platform_slug in _SWITCH:
        numbers = {int(a or b) for a, b in _SWITCH_NUMBER.findall(text)}
        return {title_version(n) for n in numbers
                if n and n % _SWITCH_STEP == 0 and n <= 0xFFFFFFFF
                and not re.fullmatch(r"20\d{2}(?:0\d|1[0-2])[0-3]\d", str(n))}
    if platform_slug in ("3ds", "wiiu"):
        return {title_version(n) for n in map(int, _CTR_NUMBER.findall(text)) if n and n % 16 == 0}
    if platform_slug in _PLAYSTATION:
        return {app_version(*pair) for pair in _APP_VERSION.findall(text)}
    return set()


def _more_steps(text: str, stated: set[Version]) -> bool:
    """Whether a Switch number stands there in a plainer form too ("v65536-131072")."""
    known = {int(version.parts[0]) for version in stated}
    return any(n % _SWITCH_STEP == 0 and n not in known
               for n in map(int, re.findall(r"(?<![A-Za-z0-9])\d{5,7}(?![A-Za-z0-9])", text)))


def _dotted(token: str, platform_slug: str) -> Version | None:
    """The version a word states on this platform, or None."""
    found = _VERSION.fullmatch(token)
    if found is None:
        return None
    parts, letter = found.group(2).split("."), found.group(3).lower()
    if platform_slug in _PLAYSTATION:
        if letter or len(parts[0]) > 2:
            return None
        major = parts[0].zfill(2)
        # "1.5" may be 01.05 or 01.50, and on PS5 "1.04" any 01.004.xxx.
        if len(parts) == 2 and len(parts[1]) == 2 and platform_slug != "ps5":
            return app_version(major, parts[1])
        if len(parts) == 3 and platform_slug == "ps5" and len(parts[1]) == 3 and int(parts[1]) < 100:
            return Version(DOTTED, (major, f"{int(parts[1]):02d}", parts[2]))      # "01.004.000"
        return None
    # A scene name runs on with dots: "Update.v1.0.3.2026.NSW".
    if len(parts) == 4 and _YEAR.fullmatch(parts[-1]):
        parts.pop()
    dated = (any(_YEAR.fullmatch(part) for part in parts)
             or (len(parts) == 3 and all(len(part) == 2 for part in parts))
             or (len(parts) == 3 and 19 < int(parts[0]) < 40 and int(parts[1]) < 13 and int(parts[2]) < 32)
             or (parts[0][0] == "0" and len(parts[0]) > 1))
    if dated or any(len(part) == 8 for part in parts):
        return None
    return Version(DOTTED, tuple(parts), letter)


def _without_name(title: str, wanted: str) -> str:
    """`title` with the game's own name blanked, so its numbers are not read."""
    words = re.findall(r"[^\W_]+", str(wanted or ""))
    if not words:
        return title
    name = r"[\W_]*".join(map(re.escape, words))
    return re.sub(rf"(?<![^\W_]){name}(?![^\W_])", " | ", title, count=1, flags=re.I)


def is_backport(name: str) -> bool:
    """Whether a release is a version made to run on an older firmware."""
    return _BACKPORT.search(str(name or "")) is not None


def _unexplained(words: list[str]) -> list[int]:
    """Where in `words` a number stands that nothing accounts for."""
    return [index for index, word in enumerate(words)
            if _NUMBER_WORD.fullmatch(word) and not _NEUTRAL.fullmatch(word)
            # "+ 2 DLC" counts the DLC.
            and not (word.isdigit() and index + 1 < len(words) and _DLC.fullmatch(words[index + 1]))]


def _title_update(text: str) -> Version | None:
    """The one Xbox 360 title update a name is about, or None."""
    found = _TITLE_UPDATE.findall(text)
    rest = _TOKEN.findall(_TITLE_UPDATE.sub(" ", text))
    # Updates can differ by the disc's media ID.
    if len(found) != 1 or _unexplained(rest) or "media" in map(str.lower, rest):
        return None
    return Version(NUMBER, (str(int(found[0])),))


def _ends_there(after: list[str]) -> bool:
    """Whether the words after a version leave it as it is ("+ DLC", "NSW")."""
    if after and _JOIN.fullmatch(after[0]):
        joined = [word for word in after[1:] if not word.isdigit() and word.lower() != "all"]
        return bool(joined) and _DLC.fullmatch(joined[0]) is not None
    return not after or any(known.fullmatch(after[0]) for known in (_NEUTRAL, _UPDATE, _DLC))


def stated_version(text: str, wanted: str = "", platform_slug: str = "") -> Version | None:
    """The update version a release title or file name states, or None.

    The installer's own number wins. Otherwise the name has to read "Update"
    and one version, with nothing but known words (`_NEUTRAL`) between them,
    and no other number anywhere that is not accounted for. Listing what may
    stand there is the point: there is no end to what else people write.
    """
    text = str(text or "")
    if len(text) > _MAX_TITLE:
        return None
    text = _ASIDE.sub(" ", _without_name(text, wanted))
    stated = _installer_numbers(text, platform_slug)
    if stated:
        return next(iter(stated)) if len(stated) == 1 and not _more_steps(text, stated) else None
    if _CHANGED.search(text):
        return None
    text = _GROUP.sub("", _EXTENSION.sub("", text))
    if platform_slug == "xbox360":
        return _title_update(text)
    words = _TOKEN.findall(text)
    numbers = _unexplained(words)
    updates = [index for index, word in enumerate(words) if _UPDATE.fullmatch(word)]
    if len(numbers) != 1 or len(updates) != 1:
        return None
    here, update = numbers[0], updates[0]
    between = words[min(here, update) + 1:max(here, update)]
    # "Update 1.0.3" says so by its place; anywhere else, or in brackets, a
    # version has to be written as one.
    marked = (words[here][0] in "vV" or any(word.lower() in ("ver", "version") for word in between)
              or (here == update + 1 and not re.search(r"[\[(]\s*" + re.escape(words[here]), text)))
    if not marked or not all(map(_NEUTRAL.fullmatch, between)) or not _ends_there(words[here + 1:]):
        return None
    return _dotted(words[here], platform_slug)


# -- what the library has ---------------------------------------------------

@dataclass
class Holdings:
    """What the library has of one game, by title ID family ("" when unknown)."""

    #: Families of the game's base packages.
    bases: set[str] = field(default_factory=set)
    #: Versions of the updates filed, by family.
    updates: dict[str, list[Version]] = field(default_factory=dict)


class OwnedUpdates:
    """Answers whether an update would bring the library anything.

    `load` reads the library and runs at most once, on the first question, so
    a search that offers no update never touches the disk.
    """

    def __init__(self, load: Callable[[], Holdings]):
        self._load = load
        self._holdings: Holdings | None = None

    @property
    def holdings(self) -> Holdings:
        """What the library has, read once."""
        if self._holdings is None:
            self._holdings = self._load()
        return self._holdings

    def newest_covering(self, offered: Version | None, family: str = "") -> Version | None:
        """The owned version that makes `offered` pointless, or None.

        Without a family the update may be for any copy of the game, so every
        copy has to have it.
        """
        have = self.holdings
        # A copy that names no ID is the one its updates name.
        families = ({family} if family else
                    have.bases if have.bases - {""} else set(have.updates))
        covering = None
        for one in sorted(families) if offered is not None else ():
            covering = None
            for version in have.updates.get(one, ()):
                if compare(offered, version) in (-1, 0) and compare(version, covering) != -1:
                    covering = version
            if covering is None:
                return None
        return covering

    def fits(self, family: str) -> bool:
        """Whether an update for this title ID family may be for a copy that is here."""
        bases = self.holdings.bases
        return not family or not bases or bool(bases & {family, ""})

    def refusal(self, offered: Version | None, family: str = "") -> str:
        """Why an update is of no use here, or "" when it may be.

        `family` is the title ID family the update belongs to, when known.
        """
        if not self.fits(family):
            return (f"it is for title ID {family.upper()}, and the library's copy is "
                    + " and ".join(sorted(base.upper() for base in self.holdings.bases)))
        covering = self.newest_covering(offered, family)
        return "" if covering is None else f"update {offered} is not newer than {covering} in the library"


def offered_family(title: str, platform_slug: str) -> str:
    """The one title ID family a release names, or ""."""
    if platform_slug in _PLAYSTATION:
        serials = {f"{a}{b}".upper() for a, b in
                   re.findall(r"(?<![A-Za-z0-9])([A-Z]{4})[-_]?(\d{5})(?!\d)", title, re.I)}
        if len(serials) != 1:
            return ""
    return identify(title, platform_slug)[0]
