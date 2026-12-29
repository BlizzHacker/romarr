"""Choosing which release to grab, and which file inside it is the ROM.

Both decisions are pure functions over metadata, so they are unit-testable
without a network, a download client, or a filesystem. That matters because
they are where this pipeline goes wrong in practice: grab the wrong release and
you download 40GB of a PC port instead of a 512KB cartridge; pick the wrong file
and RomM imports a readme.
"""

from __future__ import annotations

import logging
import posixpath
import re
import unicodedata
from dataclasses import dataclass

from . import release_classifier
from .release_guards import demo_refusal, executable_refusal, release_age_minutes
from .platforms import DISC, PLATFORMS, Platform, all_extensions, by_slug, resolve, same_machine
from .game_packages import (BASE, DLC, PACKAGE_PLATFORMS, UPDATE, describe_parts,
                           PLATFORM_CATEGORIES, extras_are_parts, filed_under, held_parts, names_platform,
                           normalise_parts, real_name, release_parts, starts_with_serial, title_before_parts)
from . import update_versions

log = logging.getLogger(__name__)

# Newznab/Torznab categories. 1000-1999 is Console, 4000-4999 is PC; only the
# console range and the PC-games sub-range are of interest here.
CONSOLE_CATEGORIES = range(1000, 2000)
PC_GAME_CATEGORIES = range(4050, 4070)
# Newznab "Other" (8000 Other, 8010 Misc, 8020 Hashed). General-purpose
# trackers -- BitSearch, Knaben, The Pirate Bay -- file most ROM uploads here,
# not under Console. A release in Other is a game only when its title proves
# it (see `other_has_rom_evidence`); a film or an album filed there is not.
OTHER_CATEGORIES = range(8000, 9000)
# "PC" (4000) and "PC/ISO" (4020): where general trackers put PC games they do
# not file under 4050 PC/Games -- next to every application. Same rule as
# Other: kept only when the title proves a game for the platform asked for.
PC_GENERIC_CATEGORIES = (4000, 4020)

# What a release in those categories is when it is not a game. Matched as
# whole words; any one of them refuses the release however good its title.
_NOT_A_GAME_MARKERS = (
    "ost", "soundtrack", "soundtracks", "flac", "mp3", "320kbps", "lossless",
    "artbook", "art book", "artworks", "ai generated", "wallpaper", "wallpapers",
    "manga", "comic", "comics", "novel", "cosplay", "audiobook", "magazine",
    "strategy guide", "players guide", "official guide",
)

# What a PC game's title carries instead of an extension or region tag.
_PC_GAME_EVIDENCE = (
    "gog", "fitgirl", "dodi", "elamigos", "kaos", "repack", "portable",
    "x64", "win64", "steam", "steamrip", "multi", "build",
)
_VERSION_STRING = re.compile(
    r"\bv\d+(?:\.\d+){1,3}[a-z]?\b|(?<![\d.])\d+\.\d+\.\d+(?:\.\d+)?(?![\d.])",
    re.IGNORECASE)
# A PC build for another operating system is not a Windows game.
_OTHER_OS_MARKERS = ("linux", "mac", "macos", "osx", "android", "apk")

# A No-Intro / Redump region tag: "(USA)", "(Europe)", "(Japan, USA)",
# "(World)", "(USA) (En,Fr)". The naming every ROM set uses and almost nothing
# else does, so it counts as evidence for a release filed under Other.
_DAT_REGION_TAG = re.compile(
    r"\((?:(?:USA|Europe|Japan|World|Asia|Korea|Brazil|Australia|Germany|France|"
    r"Spain|Italy|Netherlands|Sweden|China|Taiwan|Hong Kong|Canada|Russia|Scandinavia)"
    r"(?:,\s*)?)+\)", re.IGNORECASE)

# Platform names that, when they appear in a title, mean the release is for a
# DIFFERENT system than the one asked for. A search for a SNES game happily
# returns "[Nintendo Switch] Super Mario World (NSP)" -- the title matches and
# the size is plausible, so nothing else in the scorer rejects it, and you end
# up importing a Switch package into your SNES folder.
FOREIGN_PLATFORM_MARKERS = {
    "nintendo switch 2", "switch 2", "switch2", "nintendo switch", "switch", "nsp", "xci",
    "playstation", "ps1", "ps2", "ps3", "ps4", "ps5", "psp", "psx", "vita",
    "psx2psp", "ps12psp",
    # Spelled out, because a listing usually writes the machine in full and
    # the short forms never appear. Without these a PlayStation request took
    # "Dynasty Warriors 2 - PlayStation 2" as its own platform: "playstation"
    # is psx's alias, and it is a substring of every later Sony console.
    "playstation 2", "playstation 3", "playstation 4", "playstation 5",
    "playstation2", "playstation3", "playstation4", "playstation5",
    "playstation portable", "playstation vita", "ps vita", "psvita",
    "nintendo 64", "n64", "super nintendo", "super nes", "snes",
    "nintendo entertainment system", "nes",
    "game boy advance", "gameboy advance", "gba",
    "game boy color", "gameboy color", "gbc",
    "game boy", "gameboy",
    "sega genesis", "mega drive", "megadrive", "sega cd", "mega cd", "sega 32x",
    "sega saturn", "sega dreamcast", "master system", "game gear",
    # "xbox" is a substring of both later machines, so the spelled-out forms
    # are needed for the same reason "playstation 2" is above: markers are
    # tried longest-first, and without these an Xbox request treats an "Xbox
    # 360" title as naming itself and imports a disc no Xbox can read.
    "xbox", "xbox 360", "xbox360", "xbox one", "xboxone",
    "xbox live arcade", "xbox series",
    "xbox series x", "xbox series s", "xboxseriesx", "xboxseriess",
    "x360", "xbla",
    "nintendo gamecube", "gamecube", "gcn",
    "nintendo wii u", "nintendo wii", "wii", "wiiu", "wii u",
    "new nintendo 3ds", "new 3ds", "nintendo 3ds", "n3ds", "3ds",
    "nintendo dsi", "nintendo ds", "nds", "dsi", "ds",
    "pc engine supergrafx", "pc engine cd", "pc engine",
    "turbografx 16", "turbografx cd", "turbografx",
    "nec pc fx", "pc fx",
    "android", "apk", "ios",
    "pc", "windows", "steam", "gog", "repack",
    "dreamcast", "saturn", "psvr",
    "3do", "3do interactive", "panasonic 3do", "apple ii", "apple 2",
    "zx spectrum", "speccy", "amstrad cpc", "cpc",
    # Repackaged for a console that is not this one. A Wii Virtual Console WAD
    # of a Genesis game is not a Genesis cartridge: it cannot be played as one,
    # and it cannot even be imported, since no Genesis extension appears among
    # its files. Reported live -- a Genesis request grabbed
    # "Phantasy.Star.IV.USA.SMD.Virtual.Console", 14MB of .wad and .par2.
    #
    # "wii" alone does not catch it, because the title says Virtual Console and
    # never says Wii.
    "virtual console", "wiiware", "wad", "eshop",
    # Scene groups tag Switch releases "NSW-<group>" and Vita releases
    # "PSV-<group>", and often never spell the console out. Without these a
    # GameCube request for Paper Mario accepted the Switch remake's update patch,
    # and a PSP request for Lumines accepted a Vita release.
    "nsw", "psv",
    # A Switch dump container, so "Super Mario World (NUP)" is not a SNES ROM.
    "nup",
}

# Generic brand alias ("nintendo") only exists for resolve("nintendo") -> nes;
# never treat it as positive platform evidence or infer NES from it.
_NON_SCORING_ALIASES = frozenset({"nintendo"})


# Scene markers that only ever appear on a PC release. Kept apart from
# FOREIGN_PLATFORM_MARKERS because these say something different: not "names
# another console" but "is a cracked PC game", which is why the
# own-platform exemption must not apply to them -- no retro system is called
# CODEX or TENOKE.
#
# The gap they close, seen live: a PlayStation request for "Dynasty Warriors"
# grabbed "DYNASTY WARRIORS ORIGINS (CRACK FIXED)", a 2025 PC game. It names
# no platform at all, so nothing rejected it, and 42 seeders scored it above
# the correct "Dynasty Warriors - PlayStation" on one seeder. Seeder count
# should never outrank being the right machine.
PC_RELEASE_MARKERS = (
    "crack", "cracked", "crackfix", "denuvo", "goldberg", "steamworks",
    "tenoke", "codex", "plaza", "skidrow", "reloaded", "razor1911", "flt",
    "empress", "rune", "hoodlum", "prophet", "doge", "hi2u", "darksiders",
    "fitgirl", "dodi", "elamigos", "kaos", "sim0n", "0xdeadc0de",
    # A patch is not a game, however well seeded.
    "update v", "patch v", "hotfix", "dlc unlocker", "trainer",
    "x64", "x86", "win64", "win32",
)

# Names for "several games in one box", which a single-game request cannot use.
# Kept apart from _JUNK_MARKERS because these are matched as whole words: the
# substring "set" is inside "Sunset", and "classics" must not catch "Classic".
COMPILATION_MARKERS = (
    "classics", "collection", "compilation", "anthology", "romset",
    "rom set", "complete set", "full set", "no-intro", "nointro", "goodgen",
    "tosec", "redump", "everdrive", "megaset", "mega set", "all games",
)

# Dump-project names that mean "this dump is correct" on the medium the
# project actually covers, and "this is their whole set" everywhere else.
#
# Redump is the disc-preservation project -- what No-Intro is for cartridges.
# On a disc release its name is the single most reliable quality signal
# available, and it was in COMPILATION_MARKERS, which rejects outright. Every
# correctly-labelled disc dump would have been thrown out and the releases
# left standing would have been the unlabelled ones: the scorer would have
# systematically preferred worse dumps, and the reason it gave would have been
# "a compilation, not a single cartridge".
#
# Only the medium's own project is exempted, and only for that medium. A
# Redump-labelled SNES release really is a set, because Redump does not dump
# cartridges. `_is_a_set` still rejects "Redump - Sony PlayStation Collection"
# on the word "collection", which is what actually makes it a set.
_DUMP_PROJECT_FOR_MEDIUM = {DISC: ("redump",)}
_DUMP_PROJECT_BONUS = 40

# Words that mean "this is not a plain cartridge dump". Matched where a word
# starts (see `_junk_beyond_title`), so a stem such as "translat" catches
# "translated" and "translation"; it is also matched inside a word, to catch
# "retranslated" and "retranslation", because RetroWithin
# publishes "Chrono Trigger (Retranslated)" -- a hack the exact word missed.
_JUNK_MARKERS = (
    "beta", "proto", "prototype", "sample", "hack", "patched",
    "translat", "trainer", "repack", "update only", "dlc",
)

#: Junk markers that count inside a word as well: "Retranslated" is a
#: translation hack. Every other marker has to start a word, so "hack" is
#: not found in "Shackled" nor "beta" in "Alphabet".
_JUNK_MID_WORD = frozenset({"translat"})


def _junk_beyond_title(marker: str, lowered: str, wanted: str) -> bool:
    """Whether a release uses a junk marker more often than the asked title does.

    "Prototype" is a game. Read as the tag "proto", its name cost every real
    dump of it 120 points, more than any of them could earn back.
    """
    pattern = re.escape(marker) if marker in _JUNK_MID_WORD else (
        r"(?<![a-z0-9])" + re.escape(marker))
    return len(re.findall(pattern, lowered)) > len(re.findall(pattern, wanted.lower()))


def _scene_repack(lowered: str, platform) -> bool:
    """Whether "repack" in a title is the scene's tag for a fixed re-release
    of a console game (`Forza.Horizon.2.REPACK.XBOX360-iMARS`), not a PC
    repack or a modified dump: the title names the requested console itself,
    and no PC repacker."""
    if platform is None or platform.slug == "pc":
        return False
    words = f" {_normalise_marker(lowered)} "
    if " repack " not in words or any(
            f" {_normalise_marker(g)} " in words for g in _PC_REPACKERS):
        return False
    own = {_normalise_marker(n) for n in (platform.slug, platform.name, *platform.aliases)}
    return any(n and f" {n} " in words for n in own)


#: The same idea for PC, where "repack" is FitGirl's and DODI's normal
#: shipping form rather than a defect, and "patched" describes half the
#: catalogue. What still marks junk on PC: betas, demos, trainers, bare
#: updates and DLC-only uploads.
_JUNK_MARKERS_DIGITAL = (
    "beta", "sample", "trainer", "update only", "dlc only",
)
# "demo" is in neither list: as a substring it docked *Demon's Souls* as much
# as a real demo. `release_guards.demo_refusal` reads demos as words and
# refuses them outright, because a demo is never the game somebody asked for.

#: Markers the package step answers instead (see `_package_step`). On a
#: PS4, Switch or PC search "Game + Update v1.05 + DLC" is the best release
#: on offer, and these would have rejected it as a PC patch or docked it as
#: junk. Platforms without updates or DLC keep them.
_PACKAGE_HANDLED_MARKERS = frozenset({
    "update only", "dlc only", "dlc", "update v", "patch v", "hotfix",
})
_JUNK_MARKERS_PACKAGED = tuple(m for m in _JUNK_MARKERS if m not in _PACKAGE_HANDLED_MARKERS)
_JUNK_MARKERS_DIGITAL_PACKAGED = tuple(m for m in _JUNK_MARKERS_DIGITAL
                                       if m not in _PACKAGE_HANDLED_MARKERS)
_PC_RELEASE_MARKERS_PACKAGED = tuple(m for m in PC_RELEASE_MARKERS if m not in _PACKAGE_HANDLED_MARKERS)
#: Points for each requested part a release holds, and for each optional
#: part (update, DLC) it carries beyond the request when the game is wanted.
#: A combined pack outranks the bare game; a lone update never stands in for
#: a game.
_PACKAGE_PART_POINTS = 30
_PACKAGE_EXTRA_POINTS = 10
_PACKAGE_REDUNDANT_BASE_PENALTY = 15

#: Repack groups with long, consistent track records. The bonus exists so a
#: FitGirl repack outranks an anonymous upload of the same game -- the same
#: judgement a person makes on the search page.
_TRUSTED_REPACKERS = ("fitgirl", "dodi", "elamigos", "kaoskrew", "masquerade",
                      "gog-rip", "razor1911")
#: Names that make "repack" a PC repack whatever else the title says.
_PC_REPACKERS = (*_TRUSTED_REPACKERS, "kaos", "xatab", "corepack", "fitgirl repack")

# Language markers, and what they mean here.
#
# A release title says what was DONE to a ROM at least as often as it says
# which ROM it is, and none of that was being read. That is how a request for
# Chrono Trigger was answered with "[SNES] Chrono Trigger [RUS] [jRPG] [by
# Chief-NET] [1995]" -- a Russian fan translation. It is a genuine SNES
# cartridge dump of the right game, so every check above passes; it was simply
# the best-seeded of thirteen results and nothing in its title says "hack" or
# "translation" in so many words.
#
# Japanese is deliberately absent. "(J)" on a cartridge is a region, not a
# translation -- the game as published -- and the region ladder already ranks
# it below USA, World and Europe. Penalising it here would push a legitimate
# Japanese dump below a Russian fan patch, which is the same bug facing the
# other way.
#
# Two-letter codes are absent too. "(E)" is Europe and "it"/"es"/"de" appear in
# the No-Intro language field of releases that are perfectly fine; the gain is
# not worth the collision.
_NON_ENGLISH_MARKERS = (
    "rus", "russian", "ger", "german", "deu",
    "fra", "fre", "french", "esp", "spa", "spanish",
    "ita", "italian", "por", "portuguese", "pt br", "ptbr",
    "kor", "korean", "chs", "cht", "chinese",
    "pol", "polish", "dut", "ned", "dutch",
    "swe", "swedish", "tur", "turkish", "ukr", "ukrainian",
)

# GoodTools translation marks. "(T-Eng)" is a superseded translation patch,
# "(T+Rus)" the current one; either way the ROM has been altered after it left
# the cartridge. Included even when the target language is English, because a
# fan patch is still not the published game.
_TRANSLATION_TAG = re.compile(
    r"([\[(]\s*t[-+]\s*[a-z]{2,4}[^\])]*[\])]|\[\s*tr\s+[a-z]{2,4}[^\]]*\])",
    re.IGNORECASE,
)

_TAG_RE = re.compile(r"[\(\[]([^\)\]]+)[\)\]]")
# Language codes used in release tags. A two-letter tag alone is not evidence
# of a language: NP is the Nintendo Power release format, for example.
_LANGUAGE_CODES = frozenset("""
af ar bg ca cs cy da de el en es et eu fa fi fr ga gl he hi hr hu id is it
ja ko lt lv mk ms nl no pl pt ro ru sk sl sr sv th tr uk vi zh
""".split())


def is_foreign_language_tag(title: str) -> bool:
    regions = detect_regions(title)
    allowed = {"en"}
    if "japan" in regions:
        allowed.add("ja")
    if not regions.intersection({"usa", "japan"}):
        return False
    languages = set()
    for tag in _TAG_RE.findall(title.lower()):
        codes = set(re.split(r"[,/ ]+", tag.strip()))
        if codes and codes <= _LANGUAGE_CODES:
            languages.update(codes)
    return bool(languages and languages.isdisjoint(allowed))


_TOKEN_TO_REGIONS = {
    "usa": {"usa"}, "us": {"usa"}, "united states": {"usa"}, "america": {"usa"},
    "europe": {"europe"}, "eu": {"europe"}, "eur": {"europe"},
    "world": {"world"}, "global": {"world"},
    "japan": {"japan"}, "jp": {"japan"}, "jpn": {"japan"},
    "australia": {"australia"}, "au": {"australia"}, "aus": {"australia"},
    "germany": {"germany"}, "de": {"germany"}, "deu": {"germany"}, "ger": {"germany"}, "gr": {"germany"},
    "france": {"france"}, "fr": {"france"}, "fra": {"france"}, "fre": {"france"},
    "spain": {"spain"}, "es": {"spain"}, "esp": {"spain"}, "spa": {"spain"},
    "italy": {"italy"}, "it": {"italy"}, "ita": {"italy"},
    "netherlands": {"netherlands"}, "nl": {"netherlands"}, "holland": {"netherlands"}, "dut": {"netherlands"}, "ned": {"netherlands"},
    "sweden": {"sweden"}, "se": {"sweden"}, "swe": {"sweden"},
    "norway": {"norway"}, "no": {"norway"}, "nor": {"norway"},
    "denmark": {"denmark"}, "dk": {"denmark"}, "dan": {"denmark"},
    "finland": {"finland"}, "fi": {"finland"}, "fin": {"finland"},
    "brazil": {"brazil"}, "br": {"brazil"}, "pt-br": {"brazil"}, "ptbr": {"brazil"},
    "portugal": {"portugal"}, "pt": {"portugal", "brazil"},
    "korea": {"korea"}, "kr": {"korea"}, "kor": {"korea"},
    "china": {"china"}, "cn": {"china"}, "chn": {"china"}, "chs": {"china"}, "cht": {"china"}, "zh": {"china"},
    "russia": {"russia"}, "ru": {"russia"}, "rus": {"russia"},
    "poland": {"poland"}, "pl": {"poland"}, "pol": {"poland"},
    "canada": {"canada"}, "ca": {"canada"},
    "u": {"usa"}, "e": {"europe"}, "j": {"japan"}, "w": {"world"}, "a": {"australia"},
    "g": {"germany"}, "f": {"france"}, "s": {"spain"}, "i": {"italy"}, "k": {"korea"},
    "c": {"china"}, "b": {"brazil"},
    "ue": {"usa", "europe"}, "uj": {"usa", "japan"}, "ju": {"japan", "usa"},
    "jue": {"japan", "usa", "europe"}, "uej": {"usa", "europe", "japan"}, "jeu": {"japan", "europe", "usa"},
}

def detect_regions(title: str) -> set[str]:
    lowered = title.lower()
    detected = set()
    ambiguous = set()
    for tag_content in _TAG_RE.findall(lowered):
        tokens = [t for t in re.split(r"[,/ ]+", tag_content.strip()) if t]
        if not tokens:
            continue
        if all(token in _LANGUAGE_CODES for token in tokens):
            # A standalone compact country code still works as a region when
            # there is no stronger evidence. A list like En,Fr is language.
            if len(tokens) == 1:
                ambiguous.update(_TOKEN_TO_REGIONS.get(tokens[0], ()))
        elif all(token in _TOKEN_TO_REGIONS for token in tokens):
            for token in tokens:
                detected.update(_TOKEN_TO_REGIONS[token])
    if not detected:
        if re.search(r"\bpal\b", lowered):
            detected.add("europe")
        if re.search(r"\bntsc-u\b", lowered) or re.search(r"\bntsc-us\b", lowered):
            detected.add("usa")
        elif re.search(r"\bntsc-j\b", lowered):
            detected.add("japan")
        elif re.search(r"\bntsc\b", lowered):
            detected.update({"usa", "japan"})
    if not detected:
        detected = ambiguous
    return detected

# "[MULTI5]", "[MULTi8-ENG]", "MULTi10-PLAZA". In every result seen this marks
# a localised PC or emulator release, never a cartridge dump. `\d*` keeps it
# off "multiplayer".
_MULTI_LANGUAGE = re.compile(r"\bmulti-?\d*\b")

# "[by Chief-NET]", "by progameroms", "by SMW Central", "[By Destrap]". On a
# cartridge ROM a credit means somebody MADE this -- a hack, a translation, a
# repackage -- rather than dumped it. A published cartridge has a publisher in
# its title, not an author.
_CREDITED_TO_A_GROUP = re.compile(r"\bby\s+\S")

# Weights. The translation penalty is deliberately larger than the junk-marker
# one: a hacked or prototype dump of the right game in the right language is
# still closer to what was asked for than a fluent translation into a language
# the requester cannot read. Both are penalties rather than rejections, so a
# release can still be taken when it is genuinely the only thing that exists --
# though at -150 it will usually fall below the zero floor best_release applies.
_TRANSLATION_PENALTY = 150
_CREDIT_PENALTY = 80
# A group the operator asked for on this game. As strong as a verified dump:
# it is the operator's own choice, so it should decide between otherwise equal
# releases, but it never makes an unusable release usable.
PREFERRED_GROUP_BONUS = 50
PREFERRED_GROUP_MAX = 100


def clean_group_name(raw) -> str:
    """A preferred release group as stored: trimmed, one line, at most 100 characters.

    Raises ValueError for anything else, so a bad value is refused rather than
    silently cut down to something the operator did not type.
    """
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("group must be a string")
    group = raw.strip()
    if len(group) > PREFERRED_GROUP_MAX:
        raise ValueError(f"group must be {PREFERRED_GROUP_MAX} characters or fewer")
    if any(ord(c) < 32 or ord(c) == 127 for c in group):
        raise ValueError("group must be a single line")
    return group


def names_group(title: str, group: str) -> bool:
    """True when `title` names `group` as a whole word, ignoring case.

    Whole words, so a preference for "CPY" is not met by "CPYX" and "BAT" is
    not met by "Batman".
    """
    group = (group or "").strip().lower()
    if not group:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(group) + r"(?![a-z0-9])",
                     title.lower()) is not None
_GOOD_DUMP_BONUS = 50
# A .nup is a decrypted dump in one file: RomM reads it, but Tinfoil and the
# console cannot install it. 45 beats the 40-point seeder cap, so an otherwise
# equal .nsp/.xci always wins; `judge` stops it at 1 point, so a lone .nup is
# still taken when nothing else exists.
_NUP_PENALTY = 45

#: How far a title that may name another version of the game ranks below one
#: that names it exactly: more than seeders (40) and naming the platform can
#: make up.
_VARIANT_PENALTY = 60

# GoodTools "verified good dump": the strongest quality signal a ROM title
# carries, and worth more than any region preference.
_GOOD_DUMP_MARKER = "[!]"

# Region preference: most emulator users want USA, then World, then Europe.
_REGION_SCORE = (
    (("usa", "(u)", "[u]", "ntsc-u"), 40),
    (("world", "(w)", "global"), 30),
    (("europe", "(e)", "pal"), 20),
    (("japan", "(j)", "ntsc-j"), 10),
)

# The same preference as compact GoodTools region codes, which is how much of a
# real result set is labelled. The ladder above reads only the spelled-out
# forms and the single-letter ones, so "(UE)" and "(JU)" scored nothing at all
# for region -- "Super Metroid (JU) [!].smc", an ideal result, was ranked as if
# it had no region at all. A combined code is worth its best constituent: a
# (JU) dump runs on a US console, so it is worth what (U) is worth.
_REGION_CODES = {
    "u": 40, "us": 40, "ue": 40, "uj": 40, "ju": 40,
    "jue": 40, "uej": 40, "jeu": 40,
    "w": 30,
    "e": 20, "eu": 20, "eur": 20,
    "j": 10, "jp": 10, "jpn": 10,
}


@dataclass(frozen=True)
class Release:
    """One search result from an indexer."""

    title: str
    size: int                 # bytes
    seeders: int              # 0 for usenet
    categories: tuple[int, ...]
    download_url: str
    protocol: str             # "torrent" | "usenet"
    indexer: str = ""
    # Whether the indexer it came from is a private tracker. This changes two
    # decisions that are wrong by default for private trackers: what a seeder
    # count of zero means (see score) and whether a magnet may be rebuilt from
    # a bare infohash (see indexers._download_link).
    private: bool = False
    # The release's page on its indexer, when the indexer names one. Safe for
    # a browser -- unlike download_url it never carries a credential, and the
    # Search page links it so "what is this release" has a one-click answer.
    info_url: str = ""
    # A collection-backed result can name one exact file inside its torrent.
    # Keep that path server-side with the release; it is never a download URL.
    torrent_file_path: str = ""
    file_selection_required: bool = False
    content_kind: str = ""
    # When the indexer says the release was posted, as ISO-8601 UTC, or ""
    # when it did not say. Usenet minimum age and retention read it.
    published: str = ""
    # The platform the source itself files this release under (a Hydra
    # source's `platform` code, resolved to a ROMarr slug). Evidence for that
    # platform and a refusal for every other one.
    platform_hint: str = ""
    # Other links to the same release, best first, tried in order when the
    # download link cannot be fetched (a Hydra row's other file hosts).
    mirrors: tuple[str, ...] = ()
    # A pasted magnet or torrent URL has no trusted tracker-privacy
    # provenance. This is distinct from both known-public and known-private.
    torrent_privacy_unknown: bool = False
    # Safe https:// browser instant-play URL offered by a StreamProvider plugin
    # (for example Vimm.net's hosted EmulatorJS player page).
    play_url: str = ""
    # Why only a person may choose this release, or "". `best_release` skips
    # it, so no request, sweep or RSS grab takes it; see `platform_evidence`.
    manual_only: str = ""


def resolve_collection_folder(folder: str):
    """Recognize catalog labels without loosening general platform matching."""
    if folder.casefold() == "nintendo":
        return None
    direct = resolve(folder)
    if direct is not None:
        return direct
    label = re.sub(r"^RA\s+-\s+", "", folder, flags=re.I)
    label = re.sub(r"(?:\s+\([^()]*\))+$", "", label)
    label = re.sub(
        r"^(?:Nintendo|NEC|SNK|Bandai|Coleco|Mattel|GCE|Commodore|Microsoft|"
        r"Panasonic|Sega|Sony|Atari)\s+-\s+", "", label, flags=re.I)
    label = {"pc engine - turbografx-16": "pc engine",
             "pc engine cd - turbografx-cd": "pc engine cd",
             "mega-cd - sega cd": "segacd"}.get(label.casefold(), label)
    if label.casefold() == "nintendo":
        return None
    return resolve(label) or resolve(re.sub(r"^(Nintendo|Sega) +", "", label, flags=re.I))


def collection_content_kind(path: str) -> str:
    """Classify known collection media hierarchies, never words in a title.

    The final component is a filename, not a content branch. A Games folder
    nested under Manuals does not turn a document into a playable release.
    """
    parts = [re.sub(r"[\s_-]+", "-", unicodedata.normalize("NFKC", part).strip().casefold())
             for part in re.split(r"[\\/]+", str(path or "")) if part.strip() not in ("", ".")]
    directories = set(parts[:-1])
    if directories & {"manual", "manuals"}:
        return "manual"
    if directories & {"commercial", "commercials"}:
        return "commercial"
    if "tosec-pix" in directories:
        return "associated-media"
    return ""


def collection_content_refusal(release) -> str:
    kind = collection_content_kind(getattr(release, "torrent_file_path", ""))
    kind = kind or getattr(release, "content_kind", "")
    if kind in {"manual", "commercial", "associated-media"}:
        label = "TOSEC-PIX associated media" if kind == "associated-media" else kind
        return f"non-game collection content ({label})"
    return ""


def is_game_release(release: Release) -> bool:
    """Whether an indexer result is a game at all, by category."""
    return any(
        c in CONSOLE_CATEGORIES or c in PC_GAME_CATEGORIES
        for c in release.categories
    )


def is_other_release(release: Release) -> bool:
    """Filed only under Newznab "Other" (8000-8999), or generic PC / PC-ISO."""
    return bool(release.categories) and all(
        c in OTHER_CATEGORIES or c in PC_GENERIC_CATEGORIES for c in release.categories)


_AMBIGUOUS_PC_EXTENSIONS = frozenset({
    ".iso", ".bin", ".img", ".cue", ".gz", ".zip", ".7z", ".rar", ".tar", ".dmg", ".exe", ".pkg",
})


def _has_explicit_console_evidence(release: Release, platform, *, wanted: str = "") -> bool:
    """Whether a release's title explicitly proves a non-PC console platform.

    Used for console disc images filed under PC (4000), PC/ISO (4020), or
    PC/Games (4050) on indexers such as NZBGeek that lack dedicated console
    subcategories. Requires an explicit platform name/alias or a non-generic
    console ROM/disc extension (never bare `.iso`/`.bin`/`.zip`/`.pkg`), and
    refuses any release carrying PC scene/repack markers or non-game markers.
    """
    if platform is None or platform.slug == "win":
        return False
    lowered = (release.title or "").lower()
    spaced = re.sub(r"[._\-]+", " ", lowered)
    if any(_mentions(spaced, m) for m in _NOT_A_GAME_MARKERS):
        return False
    if any(_mentions_beyond_title(lowered, wanted, marker) for marker in (*PC_RELEASE_MARKERS, *_PC_REPACKERS)):
        return False
    console_exts = tuple(e for e in _evidence_extensions(platform) if e.lower() not in _AMBIGUOUS_PC_EXTENSIONS)
    if console_exts and _has_extension(lowered, console_exts):
        return True
    if _mentions(lowered, platform.slug.lower()) or _mentions(lowered, platform.name.lower()):
        return True
    return any(
        _mentions(lowered, a) for a in platform.aliases
        if a.lower() not in _NON_SCORING_ALIASES
    )


def other_has_rom_evidence(release: Release, platform, *, wanted: str = "") -> bool:
    """Whether an "Other" release's title proves it is a ROM for `platform`.

    A ROM extension of that platform, its name or a scoring alias, or a
    No-Intro / Redump region tag. Without a platform there is nothing to
    prove it against, so an Other release is never taken blind.
    """
    if platform is None:
        return False
    lowered = (release.title or "").lower()
    spaced = re.sub(r"[._\-]+", " ", lowered)
    if any(_mentions(spaced, m) for m in _NOT_A_GAME_MARKERS):
        return False
    if any(c in PC_GENERIC_CATEGORIES for c in release.categories) and platform.slug != "win":
        return _has_explicit_console_evidence(release, platform, wanted=wanted)
    if platform.slug == "win":
        if any(_mentions(spaced, m) for m in _OTHER_OS_MARKERS):
            return False
        return bool(any(_mentions(spaced, m) for m in _PC_GAME_EVIDENCE)
                    or _VERSION_STRING.search(lowered)
                    or _has_extension(lowered, platform.extensions))
    if _has_extension(lowered, _evidence_extensions(platform)):
        return True
    if _mentions(lowered, platform.slug.lower()) or _mentions(lowered, platform.name.lower()):
        return True
    if any(_mentions(lowered, a) for a in platform.aliases
           if a.lower() not in _NON_SCORING_ALIASES):
        return True
    return bool(_DAT_REGION_TAG.search(release.title or ""))


def _normalise(text: str) -> str:
    """Fold Unicode accents and punctuation into lowercase ASCII words."""
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", folded.lower()).strip()


def _normalise_marker(text: str) -> str:
    """Normalise a platform label or marker into space-separated lowercase tokens."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (text or "").lower())).strip()


_DASH_CHARS = "\\-\u2013\u2014"
_EXT_TOKEN_RE = re.compile(
    r"(?<=\S)\.([a-z0-9]{2,8})\s*$",
    re.IGNORECASE,
)
_BRACKET_GROUP_RE = re.compile(
    r"\((?!(?:19|20)\d{2}\))[^()]*\)|\[(?!(?:19|20)\d{2}\])[^\[\]]*\]|\{[^{}]*\}"
)
_YEAR_GROUP_RE = re.compile(r"^(?:19|20)\d{2}$")
_INVERTED_ARTICLE_RE = re.compile(rf",\s*(?:the|an?)(?=\s*$|\s*[:{_DASH_CHARS}])", re.IGNORECASE)
_LEADING_ARTICLE_RE = re.compile(r"^\s*(?:the|an?)\s+", re.IGNORECASE)
_PLUS_SEP_RE = re.compile(r"\s*\+\s*")
_PLATFORM_SEP_RE = re.compile(rf"\s+[{_DASH_CHARS}]\s+|:\s+")
_TRAILING_SUBTITLE_SEP_RE = re.compile(rf"^\s*(?::|[{_DASH_CHARS}]+(?=\s))")
_TRAILING_CHUNK_SPLIT_RE = re.compile(rf"\s*:\s*|\s+[{_DASH_CHARS}]+\s+")
_ALPHA_NUM_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Single-word console acronyms safe to strip as unbracketed prefixes before a
# game title even without a dash separator. Ambiguous English words or shared
# brand names ("nintendo", "switch", "genesis", "saturn", "dreamcast", "pc",
# "arcade", etc.) are excluded so they cannot strip real title prefixes.
_UNAMBIGUOUS_SINGLE_PLATFORMS = frozenset({
    "nes", "snes", "n64", "gba", "gbc", "gb", "nds", "3ds", "n3ds",
    "ps1", "ps2", "ps3", "ps4", "ps5", "psp", "psx", "psvita",
    "wii", "wiiu", "xbox", "xbox360", "x360",
    "sfc", "fds", "sfam", "megadrive", "segacd",
    "atari2600", "atari5200", "atari7800", "c64", "c128",
    "msx", "msx2", "pcfx", "pcecd", "cd32", "sg1000", "famicom",
})

# Multi-word platform aliases that are storefront/descriptive terms rather than
# system names and must never excuse an unbracketed title prefix.
_AMBIGUOUS_MULTI_PLATFORM_PREFIXES = frozenset({
    ("games", "on", "demand"),
    ("disk", "system"),
})

_ROMAN_TO_ARABIC = {
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
    "xi": "11",
    "xii": "12",
    "xiii": "13",
    "xiv": "14",
    "xv": "15",
    "xvi": "16",
    "xvii": "17",
    "xviii": "18",
    "xix": "19",
}

_SEQUEL_NEXT_TOKENS = frozenset({"0", "64", "x", *(str(n) for n in range(2, 20))})
_NON_EXT_PREFIXES = frozenset({"mr", "mrs", "ms", "dr", "st", "vs", "jr", "sr"})
_TRAILING_METADATA_TOKENS = frozenset({
    *_LANGUAGE_CODES,
    *(tok for key in _TOKEN_TO_REGIONS for tok in _normalise_marker(key).split()),
    "ntsc", "pal", "u", "j", "e", "w", "ue", "ju", "uj", "jue", "uej", "jeu",
    "rev", "v", "ver", "version", "disc", "disk", "cd", "dvd", "side", "part",
    "redump", "nointro", "no", "intro", "tosec", "unl", "unlicensed",
    "repack", "rip", "iso", "rom", "nsp", "xci", "nsz", "xcz", "pbp", "chd", "cso",
    "wad", "cia", "3ds", "eshop", "virtual", "console", "wiiware", "psn", "xbla",
    "pc", "windows", "win", "steam", "gog", "nintendo", "sony", "sega", "microsoft",
    "reloaded", "fitgirl", "dodi", "elamigos", "kaos", "kaoskrew", "masquerade",
    "codex", "plaza", "skidrow", "razor1911", "tenoke", "prophet", "hoodlum",
    "empress", "rune", "goldberg", "flt", "hi2u", "darksiders", "doge",
    "multi", "eng", "rus", "ger", "deu", "fra", "fre", "esp", "spa", "ita",
    "por", "kor", "chs", "cht", "pol", "dut", "ned", "swe", "tur", "ukr",
})


def _build_strippable_extensions() -> frozenset[str]:
    """Build the set of parsed ROM, archive, and NZB extensions for title cleaning."""
    extra = {".nzb", ".torrent", ".par2", ".rar", ".zip", ".7z", ".gz", ".tar"}
    exts = {ext.lower() for ext in (*all_extensions(), *extra)}
    return frozenset(ext for ext in exts if len(ext) >= 3 and not ext[1:].isdigit())


_STRIPPABLE_EXTENSIONS = _build_strippable_extensions()


def _build_platform_prefix_tuples() -> frozenset[tuple[str, ...]]:
    """Build normalised token tuples allowed as unbracketed platform prefixes."""
    prefixes: set[tuple[str, ...]] = {(tok,) for tok in _UNAMBIGUOUS_SINGLE_PLATFORMS}
    for plat in PLATFORMS:
        for label in (plat.name, plat.slug, *plat.aliases):
            norm = tuple(_normalise(label).split())
            if len(norm) >= 2 and norm not in _AMBIGUOUS_MULTI_PLATFORM_PREFIXES:
                prefixes.add(norm)
    return frozenset(prefixes)


_PLATFORM_PREFIX_TUPLES = _build_platform_prefix_tuples()


def _strip_extensions(text: str, *, min_len: int = 3) -> tuple[str, bool]:
    """Iteratively remove trailing known extensions of length >= `min_len` (dot included)."""
    current = (text or "").rstrip()
    removed = False
    while True:
        match = _EXT_TOKEN_RE.search(current)
        if not match:
            return current, removed
        ext = f".{match.group(1).lower()}"
        if len(ext) < min_len or ext not in _STRIPPABLE_EXTENSIONS:
            return current, removed
        if len(ext) <= 3:
            before = re.search(r"([a-z0-9]+)$", current[:match.start()], re.IGNORECASE)
            if before and before.group(1).lower() in _NON_EXT_PREFIXES:
                return current, removed
        current = current[:match.start()].rstrip()
        removed = True


#: Stands in a title core where a bracketed tag was removed. It is whitespace
#: to `str.split` and to a regex `\s`, so only `_read_tail` tells it apart.
_TAG_MARK = "\x1f"


def _strip_brackets(text: str, mark: str = " ") -> str:
    """Strip parenthetical and bracketed metadata in O(n) time unless doing so empties the text.

    Preserves 4-digit release years like ``(1998)`` or ``[2016]`` so remakes remain
    distinguishable, matching ``_BRACKET_GROUP_RE`` without quadratic regex looping.
    ``mark`` is what is left where a group was.
    """
    out: list[str] = []
    stacks: dict[str, list[int]] = {"(": [], "[": [], "{": []}
    pairs = {")": "(", "]": "[", "}": "{"}
    for ch in text:
        if ch in stacks:
            stacks[ch].append(len(out))
            out.append(ch)
        elif ch in pairs:
            opener = pairs[ch]
            if stacks[opener]:
                start_idx = stacks[opener].pop()
                if opener in ("(", "[") and len(out) - start_idx == 5:
                    inner = "".join(out[start_idx + 1:])
                    if _YEAR_GROUP_RE.match(inner):
                        out.append(ch)
                        # Keeping literal opener/closer prevents outer groups of
                        # the same bracket family from crossing this year group.
                        stacks[opener].clear()
                        continue
                for other_stack in stacks.values():
                    while other_stack and other_stack[-1] > start_idx:
                        other_stack.pop()
                del out[start_idx:]
                out.append(mark)
            else:
                out.append(ch)
        else:
            out.append(ch)
    stripped = "".join(out)
    return stripped if _normalise(stripped) else text


def _strip_articles(text: str) -> str:
    """Normalise catalog comma-inverted and leading English articles."""
    cleaned = _INVERTED_ARTICLE_RE.sub("", text)
    if _normalise(cleaned):
        candidate = _LEADING_ARTICLE_RE.sub("", cleaned)
        if _normalise(candidate):
            return candidate
        return cleaned
    return text


def _canonical_tokens(raw_tokens: list[str]) -> list[str]:
    """Canonicalise unambiguous Roman numerals in a token sequence.

    Leaves ``"v"`` untouched at index 0 (so ``V-Rally`` never becomes
    ``5-Rally``) or when immediately followed by ``"0"`` / ``"1"`` (version
    tags like ``v 1.0``), and never folds ``"i"`` or ``"x"``.
    """
    out: list[str] = []
    total = len(raw_tokens)
    for idx, tok in enumerate(raw_tokens):
        mapped = _ROMAN_TO_ARABIC.get(tok)
        if mapped is not None:
            out.append(mapped)
        elif tok == "v" and idx > 0 and (idx + 1 >= total or raw_tokens[idx + 1] not in ("0", "1")):
            out.append("5")
        else:
            out.append(tok)
    return out


#: The apostrophe of a possessive or a "n't": "Assassin's", "Don't".
_APOSTROPHE_RE = re.compile(
    r"(?<=[A-Za-z])['\u2019\u2018\u00b4`](?=[sStT](?![A-Za-z0-9]))")
#: A word and the "s" or "t" that a separator parts from it: "Assassin s".
_PARTED_ENDING_RE = re.compile(r"([^\W_]+)[ ._-]([sStT])(?![A-Za-z0-9])")


def _join_parted_endings(core: str, wanted_tokens: list[str]) -> str:
    """Join "Assassin s" when the wanted name has the word "assassins".

    Release names may put a separator in an apostrophe's place. Only the
    wanted name tells that from a region letter: "Tetris S" is Tetris, Spain.
    """
    return _PARTED_ENDING_RE.sub(
        lambda m: m[1] + m[2] if _normalise(m[1] + m[2]) in wanted_tokens else m[0], core)


def _prepare_core(text: str) -> str:
    """Return title core after extension, bracket, article and apostrophe normalisation.

    "Assassin's" becomes "Assassins". See `_join_parted_endings` for "Assassin s".
    """
    without_ext, removed = _strip_extensions(text or "")
    stripped = _strip_brackets(without_ext, _TAG_MARK)
    if not removed:
        stripped, _ = _strip_extensions(stripped, min_len=4)
    return _APOSTROPHE_RE.sub("", _strip_articles(stripped))


_RELEASE_NUMBER_PREFIX_RE = re.compile(r"^\s*\d{1,5}\s+-\s+")


def _prefix_is_platform(core: str, r_tokens: list[str], start: int) -> bool:
    """Whether tokens before `start` represent a platform prefix rather than game text."""
    if start == 0:
        return True
    prefix = tuple(r_tokens[:start])
    if prefix in _PLATFORM_PREFIX_TUPLES:
        return True
    # Also accept an explicit separator (`Platform - Game` or `Platform: Game`)
    # when the left side resolves to a non-generic platform name.
    for match in _PLATFORM_SEP_RE.finditer(core):
        left = core[:match.start()].strip()
        if not left:
            continue
        left_norm = _normalise(left)
        if left_norm in ("nintendo", "arcade"):
            continue
        if resolve(left) is None:
            continue
        left_tokens = tuple(_canonical_tokens(left_norm.split()))
        if left_tokens == prefix:
            return True
    return False


def _within_single_crossover_part(core: str, start: int, end: int) -> bool:
    """Whether `[start, end)` sits wholly inside one `+`-delimited compilation part."""
    parts = [part for part in _PLUS_SEP_RE.split(core) if _normalise(part)]
    if len(parts) <= 1:
        return False
    pos = 0
    for part in parts:
        count = len(_normalise(part).split())
        seg_end = pos + count
        if pos <= start and end <= seg_end:
            return True
        pos = seg_end
    return False


#: How a release title reads against the wanted one. NO_MATCH is another
#: title; VARIANT has words after the name that may mean another version of
#: the game, so it ranks below EXACT.
NO_MATCH, VARIANT, EXACT = 0, 1, 2

#: Words that name an edition when "edition" follows them, in any order:
#: "The Complete Edition", "Limited Collector's Edition".
_EDITION_WORDS = frozenset("""
    the game of year goty complete ultimate definitive deluxe digital gold
    platinum premium limited special collector collectors s enhanced extended
    anniversary legendary standard launch day one first arcade full steelbook
""".split())
_ORDINAL_RE = re.compile(r"\d+(?:st|nd|rd|th)")
#: Phrases that name an edition, or nothing at all, without that word.
_EDITION_PHRASES = tuple(tuple(phrase.split()) for phrase in (
    "game of the year", "goty", "complete", "platinum hits", "greatest hits",
    "players choice", "player s choice", "edition",
))
#: Words that can name another version of the game or a different game
#: altogether: Fable HD, Mortal Kombat Gold, BioShock Remastered. The title
#: alone cannot say which, so these are taken but ranked below the exact name.
_VARIANT_PHRASES = tuple(tuple(phrase.split()) for phrase in (
    "remastered", "remaster", "remake", "hd", "redux", "uncut", "uncensored",
    "enhanced", "definitive", "ultimate", "deluxe", "gold", "platinum", "premium",
    "directors cut", "director s cut",
))
#: Metadata words that are ordinary words too, so they do not show that the
#: name is over: "It Takes Two" does not start with an Italian tag. The words
#: after them decide.
_WEAK_METADATA_TOKENS = frozenset({
    *(tok for tok in _TRAILING_METADATA_TOKENS if len(tok) <= 2 and tok != "pc"),
    "part", "side", "multi", "console", "virtual", "version", "intro", "disc", "disk", "dvd",
    "for", "game", "full", "playable", "torrent", "kinect", "united", "states", "dan", "fin", "ned", "nor", "spa", "arcade", "god", "codex",
    # Release groups whose names are words games use as well.
    "reloaded", "prophet", "empress", "rune", "plaza", "masquerade", "darksiders",
    "kaos", "doge",
})
#: Region words only a bracketed tag can be trusted with: a bare "World" is
#: Super Mario World far more often than a region.
_TITLE_REGION_WORDS = frozenset({"world", "global", "america"})
#: Words that end the name in a release title and are not in the metadata list.
_NAME_END_TOKENS = frozenset({
    # Scene tags.
    "proper", "readnfo", "internal", "int", "rf", "region", "retail", "rerip", "dirfix",
    "nfofix", "scrubbed", "undub", "jtag", "rgh", "xex", "asia", "psn", "usenet",
    # Systems a PC release names.
    "linux", "macos", "osx", "android", "x64", "x86", "win32", "win64", "build",
    # What comes with the game, and who made the release.
    "dlc", "dlcs", "update", "updates", "patch", "hotfix", "addon", "addons",
    "incl", "including", "includes", "with", "plus", "by",
    # Judged by their own rules, which give the better reason.
    "beta", "alpha", "proto", "prototype", "demo", "trial", "kiosk", "sample", "hack",
    "patched", "trainer", "translated", "translation", "retranslated", "crack",
    "cracked", "crackfix", "denuvo", "ost", "soundtrack", "flac",
    *(marker for marker in COMPILATION_MARKERS if marker.isalpha()),
    *(tok for marker in _NON_ENGLISH_MARKERS for tok in marker.split() if len(tok) > 2),
    "english", "japanese",
})
_NAME_END_RE = re.compile(
    r"v\d+[a-z]?|(?:cd|dvd|disc|disk)\d+|multi\d+|tu\d+|xgd\d|\d+(?:gb|mb|kb)")
_STRONG_METADATA_TOKENS = ((_TRAILING_METADATA_TOKENS | _NAME_END_TOKENS)
                           - _WEAK_METADATA_TOKENS - _TITLE_REGION_WORDS)
_PLATFORM_NAMES = frozenset(
    tuple(_normalise(label).split())
    for plat in PLATFORMS
    for label in (plat.name, plat.slug, *plat.aliases, *plat.native_markers)
) - {(), ("arcade",), ("codex",)}
_LONGEST_PLATFORM_NAME = max(map(len, _PLATFORM_NAMES))
_GROUP_SUFFIX_RE = re.compile(r"-([A-Za-z0-9]{2,})$")
#: No game's name and edition take more words than this. Reading stops there,
#: so a hostile title cannot make the reader slow.
_MAX_TAIL_WORDS = 64


def _without_group(tail: str, title: str) -> str:
    """`tail` without a scene group's "-GROUP" ending.

    Only where the title is written as a scene name (dots, no spaces) or the
    ending is not spelled like a word ("-COMPLEX", "-iMARS"), so "Spider-Man"
    keeps its "Man".
    """
    tail = tail.rstrip()
    found = _GROUP_SUFFIX_RE.search(tail, max(0, len(tail) - 40))
    if found is None:
        return tail
    scene_name = re.search(r"\s", title.strip()) is None and re.search(r"[._]", title) is not None
    if scene_name or sum(ch.isupper() or ch.isdigit() for ch in found.group(1)) >= 2:
        return tail[:found.start()]
    return tail


def _edition_length(tokens: list[str]) -> int:
    """How many leading tokens name an edition of the same game."""
    run = 0
    while run < len(tokens) and (tokens[run] in _EDITION_WORDS or _ORDINAL_RE.fullmatch(tokens[run])):
        run += 1
    if run < len(tokens) and tokens[run] in ("edition", "editions"):
        return run + 1
    return _phrase_length(tokens, _EDITION_PHRASES)


def _phrase_length(tokens: list[str], phrases) -> int:
    """The length of the first of `phrases` that `tokens` starts with, or 0."""
    return next((len(p) for p in phrases if tuple(tokens[:len(p)]) == p), 0)


def _read_tail(tail: str, title: str) -> tuple[int, str]:
    """What the text after the wanted name in `title` makes the release.

    Returns EXACT, VARIANT or NO_MATCH, and for NO_MATCH the first word that
    is not release metadata. A release title puts the whole name first, so
    the words up to the first platform, region, group or bracketed tag belong
    to it: in "BioShock.Infinite.XBOX360-COMPLEX" that is "infinite".
    What follows such a tag is not read. A word nobody listed counts as part
    of the name, because taking the wrong game marks the wanted one as found,
    while a refused release can still be grabbed by hand.
    """
    tail = tail.split(_TAG_MARK, 1)[0]
    # As written first: the ending of "NEC PC-FX" is no group.
    found = _read_name_words(_ALPHA_NUM_TOKEN_RE.findall(tail.lower()))
    without_group = _without_group(tail, title)
    if found[0] == NO_MATCH and without_group != tail:
        found = _read_name_words(_ALPHA_NUM_TOKEN_RE.findall(without_group.lower()))
    return found


def _read_name_words(tokens: list[str]) -> tuple[int, str]:
    """`_read_tail` for the words themselves."""
    tokens = tokens[:_MAX_TAIL_WORDS]
    reading, at = EXACT, 0
    while at < len(tokens):
        rest = tokens[at:]
        if (rest[0] in _STRONG_METADATA_TOKENS or _NAME_END_RE.fullmatch(rest[0])
                or rest[:2] == ["early", "access"]
                or starts_with_serial(rest)
                or any(tuple(rest[:n]) in _PLATFORM_NAMES
                       for n in range(1, _LONGEST_PLATFORM_NAME + 1))):
            break
        if length := _edition_length(rest):
            at += length
        elif length := _phrase_length(rest, _VARIANT_PHRASES):
            reading = VARIANT
            at += length
        elif rest[0] in _WEAK_METADATA_TOKENS or rest[0].isdigit():
            at += 1
        else:
            return NO_MATCH, rest[0]
    return reading, ""


def _trailing_subtitle_is_allowed(folded_core: str, spans: list[re.Match[str]], end: int) -> bool:
    """Reject unmatched `: <subtitle>` or ` - <subtitle>` extensions unless platform/metadata/edition."""
    if not spans or end <= 0 or end > len(spans):
        return True
    tail = folded_core[spans[end - 1].end():]
    sep = _TRAILING_SUBTITLE_SEP_RE.match(tail)
    if not sep:
        return True
    after_sep = tail[sep.end():].strip()
    if not after_sep:
        return True
    chunks = [c.strip() for c in _TRAILING_CHUNK_SPLIT_RE.split(after_sep) if _normalise(c)]

    def is_metadata(tokens: list[str]) -> bool:
        while len(tokens) <= _MAX_TAIL_WORDS and (length := _edition_length(tokens)
                                                  or _phrase_length(tokens, _VARIANT_PHRASES)):
            tokens = tokens[length:]
        return all(
            tok in _TRAILING_METADATA_TOKENS or tok.isdigit() or re.fullmatch(r"v\d+", tok)
            for tok in tokens
        )

    for chunk in chunks:
        norm = _normalise(chunk)
        tokens = norm.split()
        if is_metadata(tokens):
            continue
        # A platform name, alone or followed only by metadata such as the
        # year: `Forza Horizon 2 - Xbox 360 (2014)`. The longest name wins,
        # so `Xbox 360` is not read as `Xbox` plus a stray `360`.
        if any(" ".join(tokens[:k]) not in ("nintendo", "arcade")
               and resolve(" ".join(tokens[:k])) is not None
               and is_metadata(tokens[k:])
               for k in range(len(tokens), 0, -1)):
            continue
        return False
    return True


def _title_reading(release_title: str, wanted: str) -> int:
    """How a release title reads against the wanted one: EXACT, VARIANT or NO_MATCH.

    Tries the release title as written first. If that fails and the title
    starts with a set-list number (``1456 - Game (Germany)``), it tries again
    with the number removed, so titles like ``1942 - The Battle of Midway``
    keep their raw reading and the number cannot shift other rules.
    """
    reading = _read_title(release_title, wanted)[0]
    if reading:
        return reading
    stripped = _RELEASE_NUMBER_PREFIX_RE.sub("", release_title, count=1)
    if stripped == release_title or not stripped.strip():
        return NO_MATCH
    return _read_title(stripped, wanted)[0]


def title_matches(release_title: str, wanted: str) -> bool:
    """Whether a release plausibly IS the requested game."""
    return _title_reading(release_title, wanted) != NO_MATCH


#: Most alias titles (#744) one judgement weighs. A game's manual and
#: provider-listed other names together rarely pass a handful; the cap keeps a
#: provider that lists dozens from turning every release into dozens of
#: title comparisons.
MAX_ALIAS_TITLES = 16

#: An alias needs at least this many letters/digits to be weighed. IGDB lists
#: abbreviations ("SMB", "FF") that would otherwise name far too much.
_MIN_ALIAS_CHARS = 4


#: Latin letters that do not split into a plain letter and an accent.
_PLAIN_LETTERS = str.maketrans({"\u00df": "ss", "\u00e6": "ae", "\u00c6": "AE",
                                "\u0153": "oe", "\u0152": "OE", "\u00f8": "o",
                                "\u00d8": "O", "\u0142": "l", "\u0141": "L"})
_ACCENTED_LATIN = re.compile(r"([A-Za-z])[\u0300-\u036f]+")


def search_spellings(title: str) -> tuple[str, ...]:
    """How to ask an indexer for `title`: without accents first, then as written.

    Release names are nearly always plain: "Viva Pi\u00f1ata" found no usable
    Xbox 360 copy where "Viva Pinata" found nine. Only Latin letters change,
    as the marks of other scripts are part of the letter.
    """
    split = unicodedata.normalize("NFD", title or "")
    plain = unicodedata.normalize("NFC", _ACCENTED_LATIN.sub(r"\1", split))
    plain = plain.translate(_PLAIN_LETTERS)
    written = unicodedata.normalize("NFC", title or "")
    return (title,) if plain == written else (plain, title)


def clean_aliases(wanted: str, aliases=None) -> tuple[str, ...]:
    """The alias titles worth matching against, in order (#744).

    Accepts strings or `{"name": ...}` dicts. Drops blanks, duplicates
    (compared on normalised tokens), the wanted title itself, and aliases
    with fewer than `_MIN_ALIAS_CHARS` letters/digits. At most
    `MAX_ALIAS_TITLES` are kept.
    """
    if not aliases:
        return ()
    if isinstance(aliases, (str, dict)):
        aliases = (aliases,)
    seen = {_normalise(_prepare_core(wanted or ""))}
    out: list[str] = []
    for alias in aliases:
        name = alias.get("name") if isinstance(alias, dict) else alias
        if not isinstance(name, str):
            continue
        name = " ".join(name.split())[:200]
        key = _normalise(_prepare_core(name))
        if not key or key in seen or len(key.replace(" ", "")) < _MIN_ALIAS_CHARS:
            continue
        seen.add(key)
        out.append(name)
        if len(out) >= MAX_ALIAS_TITLES:
            break
    return tuple(out)


def matched_title(release_title: str, wanted: str, aliases=None, *,
                  packaged: bool = False) -> str:
    """Which requested title a release names: `wanted`, an alias, or "".

    The wanted title is always tried first, so adding aliases never changes
    the reading of a release that already matched. Each alias goes through
    the same `title_matches` rules (sequel numbers, crossovers, subtitles),
    so an alias widens *which name* is accepted, never *how loosely*.
    """
    if _reading_of(release_title, wanted, packaged):
        return wanted
    for title in clean_aliases(wanted, aliases):
        if _reading_of(release_title, title, packaged) \
                and _alias_tail_has_no_sequel(release_title, title):
            return title
    return ""


#: Words after which a number is a revision, disc or part, not a sequel.
_ALIAS_NUMBER_QUALIFIERS = frozenset({"rev", "v", "ver", "disc", "disk",
                                      "cd", "dvd", "part", "side", "vol", "volume"})


def _alias_tail_has_no_sequel(release_title: str, alias: str) -> bool:
    """Whether some reading of the release names `alias` with no sequel after it.

    The base matcher tolerates unseparated words after the title, which is
    right for the canonical name and too loose for a provider's short alias:
    IGDB lists "Pokemon Black" for Pokemon Black Version, and that must not
    accept "Pokemon Black Version 2". So for an alias match, a sequel number
    (2-19, 0, 64, x, or a folded Roman numeral) anywhere in the unbracketed
    title after the alias rejects it -- unless it follows a revision/disc
    word ("Rev 2", "Disc 2").
    """
    a_tokens = _canonical_tokens(_normalise(_prepare_core(alias)).split())
    if not a_tokens:
        return False
    readings = [release_title]
    stripped = _RELEASE_NUMBER_PREFIX_RE.sub("", release_title, count=1)
    if stripped != release_title and stripped.strip():
        readings.append(stripped)
    n = len(a_tokens)
    for reading in readings:
        core = _join_parted_endings(_prepare_core(reading), a_tokens)
        folded = unicodedata.normalize("NFKD", core).encode("ascii", "ignore").decode("ascii")
        r_tokens = _canonical_tokens(_ALPHA_NUM_TOKEN_RE.findall(folded.lower()))
        for start in range(len(r_tokens) - n + 1):
            if r_tokens[start:start + n] != a_tokens:
                continue
            tail = r_tokens[start + n:]
            if not any(tok in _SEQUEL_NEXT_TOKENS
                       and not (i and tail[i - 1] in _ALIAS_NUMBER_QUALIFIERS
                                and tok not in ("x", "64"))
                       for i, tok in enumerate(tail)):
                return True
    return False


def _read_title(release_title: str, wanted: str) -> tuple[int, str]:
    """How a release title reads, and the word that made it another title.

    Compares contiguous token sequences after stripping known file extensions,
    bracketed release metadata (preserving year qualifiers like ``(2016)``),
    and leading/comma-inverted articles, while canonicalising unambiguous
    Roman numerals. Rejects differing sequel numbers, non-platform title
    prefixes (``New ...``, ``Dr. ...``, ``Paper ...``), unmatched colon/dash
    subtitles, single halves of ``A + B`` compilations/crossovers, and further
    name words after the wanted ones (see ``_read_tail``).

    The word is "" unless only such a further word stood in the way.
    """
    w_core = _prepare_core(wanted)
    w_tokens = _canonical_tokens(_normalise(w_core).split())
    if not w_tokens:
        return NO_MATCH, ""

    r_core = _join_parted_endings(_prepare_core(release_title), w_tokens)
    r_folded = unicodedata.normalize("NFKD", r_core).encode("ascii", "ignore").decode("ascii")
    r_spans = list(_ALPHA_NUM_TOKEN_RE.finditer(r_folded.lower()))
    r_tokens = _canonical_tokens([m.group(0) for m in r_spans])
    w_len = len(w_tokens)
    if len(r_tokens) < w_len:
        return NO_MATCH, ""

    best, extra = NO_MATCH, ""
    want_has_plus = "+" in w_core
    for start in range(len(r_tokens) - w_len + 1):
        end = start + w_len
        if r_tokens[start:end] != w_tokens:
            continue
        if not _prefix_is_platform(r_core, r_tokens, start):
            continue
        if end < len(r_tokens) and r_tokens[end] in _SEQUEL_NEXT_TOKENS:
            continue
        if not want_has_plus and _within_single_crossover_part(r_core, start, end):
            continue
        if not _trailing_subtitle_is_allowed(r_folded, r_spans, end):
            continue
        reading, word = _read_tail(r_folded[r_spans[end - 1].end():], release_title)
        best = max(best, reading)
        extra = extra or word
    return best, "" if best else extra


@dataclass(frozen=True)
class Judgement:
    """Why a release scored what it did.

    The scorer used to return a bare integer. That is enough to rank releases
    and useless for the only question anybody actually asks: why did it take
    *that* one. Every rejection in this file is a decision somebody may
    disagree with, and disagreeing requires seeing it.

    One implementation produces both views. A separate "explain" function that
    mirrored the scoring would drift from it, and a scorer that disagrees with
    its own explanation is worse than no explanation at all.
    """

    points: int
    reasons: tuple[tuple[int, str], ...] = ()
    # Set when a single rule disqualified the release outright, in which case
    # points is that rule's value and anything accumulated before it is void.
    verdict: str = ""

    @property
    def accepted(self) -> bool:
        return self.points > 0

    def why(self) -> list[str]:
        """Readable lines, worst first, for a UI or a log."""
        if self.verdict:
            return [self.verdict]
        lines = [f"{d:+d} {text}" for d, text in
                 sorted(self.reasons, key=lambda pair: pair[0])]
        if lines:
            return lines
        if self.points > 0:
            return [f"{self.points:+d} matched release"]
        return [f"{self.points:+d} no positive platform, region, or seeder score"]


def _scene_spaced(title: str) -> str:
    """A dot- or underscore-separated scene name read with spaces.

    `title_matches` itself never reads "The.Game.PS4" as "The Game" (its
    article and separator rules expect spaces). Fixing that there would
    change every platform's matching, so only the package-platform path uses this.
    The scene name is the first space-free chunk; trailing metadata such as
    " [USA]" may carry spaces of its own.
    """
    head, sep, tail = title.strip().partition(" ")
    return re.sub(r"[._]+", " ", head) + sep + tail



def _package_title_reading(title: str, wanted: str) -> int:
    """How a package release's title reads: the name before its package words.

    "Game + Update 1.05 + 3 DLC" and "Game.Update.v1.05.PS4-DUPLEX" name
    "Game". Console scene releases are dot-separated, so the spaced reading of
    the title is tried as well.

    A DLC on its own is named after itself ("Fallout 3 Broken Steel DLC"), so
    further words before "DLC" cannot tell it from another game's DLC. Such a
    release is a VARIANT: usable for a request for DLC (`_package_step`
    refuses it for the game), and ranked below one with the exact name.
    """
    if not extras_are_parts(title):
        return NO_MATCH   # "+ Another Game" is a compilation, never truncated away
    # Without the extension first: once the dots are spaces, "pkg" reads as a word.
    spaced = _scene_spaced(_strip_extensions(title)[0])
    candidates = [c for c in (spaced, title_before_parts(title, wanted),
                              title_before_parts(spaced, wanted)) if c.strip()]
    reading = max((_title_reading(c, wanted) for c in candidates), default=NO_MATCH)
    if reading == NO_MATCH and release_parts(title, wanted) == {DLC} and any(
            _read_title(c, wanted)[1] for c in candidates):
        return VARIANT
    return reading


def _reading_of(title: str, wanted: str, packaged: bool) -> int:
    """The best reading of a release title, as a package too where games have parts."""
    reading = _title_reading(title, wanted)
    return max(reading, _package_title_reading(title, wanted)) if packaged else reading


def _extra_word(title: str, wanted: str) -> str:
    """The word after the wanted name that alone makes `title` another title, or ""."""
    readings = (_read_title(t, wanted)[1] for t in (
        title, title_before_parts(title, wanted), _RELEASE_NUMBER_PREFIX_RE.sub("", title, count=1)))
    return next(filter(None, readings), "")


def _title_refusal(title: str, wanted: str) -> str:
    """Why a title does not match, naming the word that makes it another one."""
    refusal = f"title does not match {wanted!r}"
    if word := _extra_word(title, wanted):
        refusal += (f": {word!r} after the name looks like another game. If it is this one, "
                    "grab it by hand or add its name under Additional titles")
    return refusal


def _package_step(release: Release, wanted: str, platform: Platform,
                  parts) -> tuple[Judgement | None, list[tuple[int, str]], frozenset[str]]:
    """Score which parts of a game a release holds against what was asked.

    Returns a refusal, or the reasons to add, plus the parts the release
    holds. `parts` is what the request wants (default: the game itself).
    """
    asked = set(normalise_parts(parts))
    held = held_parts(release.title, wanted, platform.slug)
    covered = held & asked
    label = f"{platform.name} package: {describe_parts(held)}"
    if not covered:
        return (Judgement(-260, verdict=f"{label}, not the requested {describe_parts(asked)}"),
                [], held)
    if BASE in asked and BASE not in held:
        # The extras alone cannot satisfy a request for the game; once the
        # game is in, the parts still missing are requested on their own.
        return Judgement(-260, verdict=f"{label}; the request needs the base game"), [], held
    missing = asked - held
    reasons = [(_PACKAGE_PART_POINTS * len(covered),
                label + (f" (lacks {describe_parts(missing)})" if missing else ""))]
    if BASE in asked:
        extras = (held - asked) & {UPDATE, DLC}
        if extras:
            reasons.append((_PACKAGE_EXTRA_POINTS * len(extras),
                            f"also includes {describe_parts(extras)}"))
    elif BASE in held:
        reasons.append((-_PACKAGE_REDUNDANT_BASE_PENALTY,
                        "includes the base game again"))
    return None, reasons, held


def usenet_age_refusal(release: Release, profile) -> str:
    """Why a Usenet post is too young or too old for this profile, or "".

    Minimum age gives a fresh post time to propagate to the news server
    before a client asks for it; retention skips posts the server has
    already expired. A post with no date passes both: refusing every
    undated result would turn a missing field into an empty search.
    """
    age = release_age_minutes(release.published)
    if age is None:
        return ""
    minimum = int(getattr(profile, "usenet_minimum_age_minutes", 0) or 0)
    if minimum > 0 and age < minimum:
        return (f"posted {int(age)} minutes ago; Usenet minimum age is "
                f"{minimum} minutes")
    retention = int(getattr(profile, "usenet_retention_days", 0) or 0)
    if retention > 0 and age > retention * 1440:
        return f"older than the {retention}-day Usenet retention"
    return ""


#: A trailing file extension on a release title, as a direct listing names it.
_TITLE_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,5}$")


#: Archive wrappers any platform's ROM can arrive in.
_NEUTRAL_CONTAINERS = frozenset({".zip", ".7z", ".rar"})


def _evidence_extensions(platform: Platform) -> tuple[str, ...]:
    """The extensions that say a file is for `platform`.

    Many platforms list `.zip` or `.7z` because their games arrive in one, but
    an archive can hold anything: "Prototype release.7z" was CAD files, and its
    extension alone made it an Xbox 360 game. An archive is evidence only
    where the archive itself is the ROM, as on an arcade board.
    """
    if platform.archive_is_the_rom:
        return platform.extensions
    return tuple(ext for ext in platform.extensions if ext not in _NEUTRAL_CONTAINERS)


def _foreign_container(title: str, platform: Platform | None) -> bool:
    """True when `title` ends in another platform's ROM or container extension.

    `.nsp` or `.nca` on an NES search is a Switch file whatever its name
    says. The platform's own extensions and neutral archives never count.
    """
    if platform is None or not title:
        return False
    found = _TITLE_EXTENSION.search(title.strip())
    if found is None:
        return False
    ext = found.group(0).lower()
    return (ext not in platform.extensions and ext not in _NEUTRAL_CONTAINERS
            and ext in all_extensions())


def _is_dat_entry(title: str, dat_entry, platform: Platform | None = None) -> bool:
    """True when `title` (or it without a file extension) is a DAT entry.

    A title ending in another platform's ROM or container extension
    (`.nsp` on an NES search) never counts: the name may be right, but the
    file is for a different console (#506 review).
    """
    if dat_entry is None or not title:
        return False
    if _foreign_container(title, platform):
        return False
    try:
        return bool(dat_entry(title)
                    or dat_entry(_TITLE_EXTENSION.sub("", title.strip())))
    except Exception:  # noqa: BLE001 -- a lookup failure must never decide a grab
        return False


def judge(release: Release, wanted: str,
          platform: Platform | None = None, *,
          profile=None, blocklist=None, parts=None,
          preferred_group: str = "", dat_entry=None, aliases=None,
          owned=None, browsing: bool = False) -> Judgement:
    """Rank a release and record why. Higher is better; negative means no.

    `profile` and `blocklist` are operator policy and are applied before any
    scoring. A blocked release is refused even when a profile scores it
    highly: somebody who preferred a term and then blocked a specific release
    meant the block, and reading it the other way round is the worst available
    interpretation.

    `parts` is what a request wants (base, update, DLC) on a platform whose
    games have updates and DLC; see `game_packages.normalise_parts`.
    Platforms without them ignore it.

    `preferred_group` is the release group the operator favours for this game.
    A release naming it scores PREFERRED_GROUP_BONUS more and is not docked
    for being credited to a group. It ranks; it never rescues a refusal.

    `dat_entry`, when given, answers whether a name is an exact entry in a
    DAT loaded for `platform`. A release that is one is not refused for
    naming another system: No-Intro files re-release dumps under the
    original console with a trailing "(Switch)" or "(Wii U Virtual
    Console)", and the DAT is the authority imports verify against (#506).

    `aliases` are the game's other titles (#744): manual "Additional titles"
    and provider-listed localized names. A release naming one of them passes
    the title gate, and the rest of the judgement then reads the release
    against the title it named. See `matched_title`.

    `owned` answers what the library has of the game's updates
    (`update_versions.OwnedUpdates`). A release that is only an update is
    refused when it is no newer, or is for another title ID.

    `browsing` is a search over every platform for a person to choose from,
    where "super mario" is a question, not one game's name. Further words
    after the title then rank a release lower instead of refusing it. Nothing
    may be grabbed automatically on such a judgement.
    """
    content_refusal = collection_content_refusal(release)
    if content_refusal:
        return Judgement(-1200, verdict=content_refusal)
    blocked_for = platform.slug if platform else ""
    if blocklist is not None and blocklist.refuses(release, blocked_for):
        return Judgement(-2000,
                         verdict=f"blocklisted: {blocklist.reason_for(release, blocked_for)}")
    executable = executable_refusal(release.title, platform.slug if platform else "")
    if executable:
        return Judgement(-1500, verdict=executable)
    if profile:
        refusal = profile.refusal(release.title.lower(), getattr(release, "size", 0),
                                  content_path=release.torrent_file_path)
        if refusal:
            return Judgement(-900, verdict=refusal)
    if not is_game_release(release) and not (
            is_other_release(release) and other_has_rom_evidence(release, platform, wanted=wanted)):
        return Judgement(-1000, verdict="not a game release (wrong category)")
    if platform is not None and platform.media != "digital" and release.categories:
        if all(4000 <= c < 5000 for c in release.categories):
            if not _has_explicit_console_evidence(release, platform, wanted=wanted):
                return Judgement(-300, verdict="a PC release (PC categories)")
    packaged = platform is not None and platform.slug in PACKAGE_PLATFORMS
    named = matched_title(release.title, wanted, aliases, packaged=packaged)
    longer_name = not named and browsing and bool(_extra_word(release.title, wanted))
    if longer_name:
        named = wanted
    if not named:
        return Judgement(-500, verdict=_title_refusal(release.title, wanted))
    # The release names an alias: every later rule (demo, foreign markers,
    # package parts) reads it against that alias, the title it actually uses.
    wanted = named
    demo = demo_refusal(release.title, wanted)
    if demo:
        return Judgement(-1000, verdict=demo)
    hint = getattr(release, "platform_hint", "") or ""
    if platform is not None and hint and not same_machine(hint, platform.slug):
        return Judgement(-300, verdict=f"the source files it under another platform ({hint})")

    points = 0
    reasons: list[tuple[int, str]] = []
    lowered = release.title.lower()

    def add(delta: int, text: str) -> None:
        nonlocal points
        points += delta
        if delta:
            reasons.append((delta, text))

    # Availability. Usenet has no seeders, so it is not penalised for having none.
    #
    # What a zero means depends on where the result came from. On a public
    # tracker it means the torrent is dead and nothing will ever come of it. On
    # a private one it is routine and temporary: the rare retro content these
    # trackers exist for often sits at zero seeders until somebody idle
    # reconnects, and rejecting it outright means the whole catalogue of a
    # tracker like RetroWithin is unreachable.
    #
    # The bonus is capped low on purpose. At `min(seeders, 50) * 4` it reached
    # 200 -- more than every quality signal here added together -- so a
    # well-seeded public romset outranked an exact, correctly-labelled
    # cartridge dump, and a private tracker with a handful of seeders per
    # torrent could never win a ranking no matter how right its release was.
    # Capped at 40 it ranks alongside region preference, which is the weight
    # availability actually deserves: a tie-breaker, not the deciding vote.
    min_seeders = getattr(profile, "min_seeders", None) if profile else None
    if min_seeders is None or min_seeders < 1:
        min_seeders = 1
    if release.protocol == "torrent":
        if release.seeders < min_seeders:
            if not release.private:
                if min_seeders <= 1:
                    return Judgement(-400, verdict="no seeders on a public tracker")
                return Judgement(-400, verdict=f"less than {min_seeders} seeders on a public tracker ({release.seeders} seeders)")
            add(-20, "no seeders (private tracker, often temporary)")
        else:
            add(min(release.seeders, 20) * 2, f"{release.seeders} seeders")
    elif release.protocol == "usenet" and profile is not None:
        refusal = usenet_age_refusal(release, profile)
        if refusal:
            return Judgement(-350, verdict=refusal)

    detected_regions = detect_regions(release.title)
    pref_list = getattr(profile, "preferred_regions", None) or ["usa", "world", "europe", "japan"]
    if profile and getattr(profile, "region_mode", "prefer") == "strict":
        if detected_regions and not any(r in pref_list for r in detected_regions):
            return Judgement(-300, verdict=f"region outside allowed list ({', '.join(sorted(detected_regions))})")

    region_handled = False
    if profile and hasattr(profile, "region_scores") and profile.region_scores:
        best_score = None
        best_lbl = ""
        for r in detected_regions:
            if r in profile.region_scores:
                sc = profile.region_scores[r]
                if best_score is None or sc > best_score:
                    best_score = sc
                    best_lbl = r
        if best_score is not None:
            add(best_score, f"region {best_lbl}")
            region_handled = True

    if not region_handled:
        n = len(pref_list)
        matched_ranks = [(pref_list.index(r), r) for r in detected_regions if r in pref_list]
        if matched_ranks:
            matched_ranks.sort()
            best_rank, best_region = matched_ranks[0]
            pts = int(round(40 * (n - best_rank) / n))
            add(pts, f"region {best_region}")
        elif not detected_regions:
            region = 0
            label = ""
            for markers, value in _REGION_SCORE:
                if any(m in lowered for m in markers):
                    region, label = value, markers[0]
                    break
            for code, value in _REGION_CODES.items():
                if value > region and _mentions(lowered, code):
                    region, label = value, code
            add(region, f"region {label}" if label else "region")

    if _GOOD_DUMP_MARKER in lowered:
        add(_GOOD_DUMP_BONUS, "verified good dump [!]")

    _digital = platform is not None and platform.media == "digital"
    if packaged:
        junk = _JUNK_MARKERS_DIGITAL_PACKAGED if _digital else _JUNK_MARKERS_PACKAGED
    else:
        junk = _JUNK_MARKERS_DIGITAL if _digital else _JUNK_MARKERS
    scene_repack = _scene_repack(lowered, platform)
    hit = next((m for m in junk if _junk_beyond_title(m, lowered, wanted)
                and not (m == "repack" and scene_repack)), "")
    if hit:
        add(-120, f"looks like a hack, beta or repack ({hit!r})")

    # What language the release is in, and whether it is the game as published.
    #
    # Every marker is matched as a whole word, and that is not a nicety: "ger"
    # is inside "Trigger", "ita" inside "digital", "spa" inside "space" and
    # "por" inside "port". A substring test would penalise a large part of
    # every result set -- starting with the game that prompted this.
    is_tag_or_explicit_trans = (
        _TRANSLATION_TAG.search(lowered) is not None
        or "translated" in lowered
    )
    if profile and getattr(profile, "translation_policy", "exclude") == "exclude":
        if is_tag_or_explicit_trans:
            return Judgement(-300, verdict="translation excluded by policy")

    foreign_lang_tag = is_foreign_language_tag(release.title)
    translated = (
        any(_mentions(lowered, marker) for marker in _NON_ENGLISH_MARKERS)
        or is_tag_or_explicit_trans
        or foreign_lang_tag
        or (_MULTI_LANGUAGE.search(lowered) is not None and not _digital)
    )
    if translated:
        add(-_TRANSLATION_PENALTY, "not English, or a fan translation")

    preferred = names_group(release.title, preferred_group)
    if _CREDITED_TO_A_GROUP.search(lowered) and not _digital and not preferred:
        # On a cartridge a group credit usually means a hack; on PC it is
        # how every release is signed.
        add(-_CREDIT_PENALTY, "credited to a group, which usually means a hack")

    # Reject a release that names a system other than the one requested.
    # Evaluate own-platform phrases alongside foreign markers longest-first so
    # compound own names (e.g. "nec pc-fx", "pc engine", "xbox 360") strip only
    # their own tokens while longer foreign names (e.g. "nintendo switch 2"
    # during a Switch search, or "nintendo 64" during an NES search) still trip
    # before shorter own aliases.
    if platform is not None and not _is_dat_entry(release.title, dat_entry, platform):
        own_raw = {platform.slug, platform.name, *platform.aliases,
                   *platform.native_markers}
        own_norms = {
            norm for entry in own_raw
            if (norm := _normalise_marker(entry))
            and (platform.slug, norm) != ("switch-2", "switch")
        }
        foreign_by_norm: dict[str, str] = {}
        for marker in FOREIGN_PLATFORM_MARKERS:
            norm = _normalise_marker(marker)
            if norm and norm not in foreign_by_norm:
                foreign_by_norm[norm] = marker

        remaining = f" {_normalise_marker(lowered)} "
        # A marker the requested title carries itself is part of the name
        # being asked for, exactly as the compilation rule treats it (#328):
        # searching "... (Ninja JaJaMaru Retro Collection) (Switch)" on NES
        # asks for that No-Intro entry, not for a Switch game (#506).
        # A foreign container never borrows the asked title's markers: a
        # "(Switch).nca" on NES is a Switch file, so the marker still refuses.
        asked = ("  " if _foreign_container(release.title, platform)
                 else f" {_normalise_marker((wanted or '').lower())} ")
        combined = sorted(
            own_norms | set(foreign_by_norm),
            key=lambda norm: (len(norm), norm in own_norms),
            reverse=True,
        )
        for norm in combined:
            if f" {norm} " not in remaining:
                continue
            if (norm in own_norms or f" {norm} " in asked
                    or (norm == "repack" and _scene_repack(lowered, platform))):
                remaining = re.sub(rf" {re.escape(norm)}(?= )", "", remaining)
                continue
            return Judgement(-300,
                             verdict=f"names another platform ({foreign_by_norm[norm]})")

    # A cracked PC release, whatever it is named. Rejected rather than
    # penalised for the same reason a compilation is: there is no ROM inside
    # for the importer to file, so the grab would succeed and the import
    # could not. Unless PC is the platform being asked for -- then a scene
    # or repack name is the normal shipping form, not a wrong turn.
    #
    # A marker the requested game's own name carries is that name, not a
    # scene tag: "Ratchet & Clank Future: A Crack in Time" on PS3, "Rune
    # Factory" on DS and "Darksiders" on Xbox 360 are console games. The
    # release still counts as a crack when it says the word more often than
    # the name does, as in "A Crack in Time (Crack Fixed)".
    digital = platform is not None and platform.media == "digital"
    if not digital:
        for marker in (_PC_RELEASE_MARKERS_PACKAGED if packaged else PC_RELEASE_MARKERS):
            if _mentions_beyond_title(lowered, wanted, marker):
                return Judgement(-300, verdict=f"a PC release ({marker})")
    else:
        repacker = next((g for g in _TRUSTED_REPACKERS if g in lowered), "")
        if repacker:
            add(40, f"trusted repacker ({repacker})")

    # Base game, update or DLC: a request for the game must not settle
    # for a lone patch, and a pack holding the game with its update and DLC
    # is the better grab. A request may ask for the extras too.
    held_parts: frozenset[str] = frozenset()
    if packaged:
        refusal, package_reasons, held_parts = _package_step(release, wanted, platform, parts)
        if refusal is not None:
            return refusal
        if owned is not None and held_parts == {UPDATE}:
            useless = owned.refusal(
                update_versions.stated_version(release.title, wanted, platform.slug),
                update_versions.offered_family(release.title, platform.slug))
            if useless:
                return Judgement(-260, verdict=useless)
        for delta, text in package_reasons:
            add(delta, text)

    # A compilation is not a cartridge dump, and cannot be imported as one.
    #
    # Same class of thing as a romset: it holds the requested game, so the title
    # matches, and it frequently names the platform, so it collects the platform
    # bonus too. Live evidence -- one Genesis search for Phantasy Star IV ranked
    # "SEGA Genesis Classics Phantasy Star IV" (17.5MB, the Steam package) above
    # "Phantasy Star IV - Mega Drive - Genesis" (2.3MB, the actual dump). The
    # size ceiling could not catch it, because 17.5MB sits inside the headroom
    # deliberately left for a zipped dump carrying box art.
    #
    # Rejected rather than penalised: a PC installer or a multi-game set holds no
    # single cartridge for the importer to choose, so the grab would succeed and
    # the import could not. Whole-word matched, so "Collector" and "Classic
    # Edition" as part of a real game name are untouched.
    if platform is not None:
        native_projects = _DUMP_PROJECT_FOR_MEDIUM.get(platform.media, ())
        # A marker the wanted title carries itself is the game's own name:
        # "Halo: The Master Chief Collection" is one game, and every release
        # of it says "collection" (#328).
        wanted_lowered = (wanted or "").lower()
        # An exact DAT entry is one game by the DAT's own authority, even when
        # No-Intro names the re-release it was dumped from (#506).
        in_dat = _is_dat_entry(release.title, dat_entry, platform)
        for marker in COMPILATION_MARKERS:
            if in_dat or marker in native_projects or _mentions(wanted_lowered, marker):
                continue
            if _mentions(lowered, marker):
                return Judgement(
                    -250,
                    verdict=f"a compilation, not a single game ({marker})")
        for project in native_projects:
            if _mentions(lowered, project):
                add(_DUMP_PROJECT_BONUS, f"a {project.title()} dump")
                break

    # Positive evidence that this really is the requested system. It matters
    # more now that the search casts a wider net: a bare title search returns
    # the same game for several consoles, and most such releases name no
    # platform at all. A ROM extension is the strongest signal available --
    # ".smc" says Super Nintendo far more reliably than any title text.
    path_confirms_platform = False
    if getattr(release, "torrent_file_path", "") and platform is not None:
        parts = [p.strip() for p in re.split(r"[\/]+", release.torrent_file_path) if p.strip() and p != "."]
        folder_parts = parts[:-1] if len(parts) > 1 else parts
        found_plat = None
        for folder in reversed(folder_parts):
            p = resolve_collection_folder(folder)
            if p is not None:
                found_plat = p
                break
        if found_plat is not None:
            if same_machine(found_plat.slug, platform.slug):
                add(60, f"collection path names {platform.name}")
                path_confirms_platform = True
                if any(part.casefold() == "tosec" for part in folder_parts):
                    # TOSEC dump flags are bracketed tags, never title substrings.
                    if re.search(r"\[b[0-9]*\]", lowered):
                        add(-40, "TOSEC bad dump")
                    elif re.search(r"\[(?:h|o)[0-9]*\]", lowered):
                        add(-20, "TOSEC hack or overdump")
                    elif re.search(r"\[a[0-9]*\]", lowered):
                        add(-5, "TOSEC alternate")
            else:
                return Judgement(-300, verdict=f"collection path names another platform ({found_plat.slug})")
        else:
            has_ext = any(lowered.endswith(ext) for ext in _evidence_extensions(platform))
            if not has_ext:
                return Judgement(-300, verdict="collection path has no platform evidence")

    if (platform is not None and hint and not path_confirms_platform
            and same_machine(hint, platform.slug)):
        add(60, f"the source files it under {platform.name}")
        path_confirms_platform = True

    has_ext = False
    names_plat = False
    names_explicit_name = False
    has_native_marker = False
    if platform is not None:
        scoring_aliases = [a for a in platform.aliases
                           if a.lower() not in _NON_SCORING_ALIASES]
        has_ext = _has_extension(lowered, _evidence_extensions(platform))
        if platform.slug in ("switch", "switch-2") and any(
                _mentions(lowered, marker) for marker in ("nsp", "xci", "nsz", "xcz")):
            has_ext = True
        names_explicit_name = _mentions(lowered, platform.name.lower())
        # The display name is as plain a statement as the slug: a release
        # titled `... Xbox 360 ...` names the console as surely as `XBOX360`.
        names_plat = names_explicit_name or _mentions(lowered, platform.slug.lower()) or any(
            _mentions(lowered, alias) for alias in scoring_aliases
        )
        has_native_marker = any(_mentions(lowered, m) for m in platform.native_markers)
        if has_ext:
            add(60, f"carries a {platform.name} ROM extension")
        elif names_plat:
            add(30, f"names {platform.name}")
        if platform.is_disc and release.protocol != "hub":
            if not (has_ext or names_plat or path_confirms_platform):
                add(-40, f"no extension, platform name or path for {platform.name}")

    # Award the title-match tie-breaker when no platform was constrained, when
    # the release came from a platform-scoped ROM Hub, or when positive platform
    # evidence exists — so an unmarked indexer upload cannot qualify on title alone.
    has_platform_evidence = (
        platform is None
        or release.protocol == "hub"
        or path_confirms_platform
        or has_ext
        or names_plat
        or names_explicit_name
        or has_native_marker
    )
    if packaged and not digital and not (
            has_platform_evidence or names_platform(release.title, platform.slug)
            or set(PLATFORM_CATEGORIES.get(platform.slug, ())) & set(release.categories)):
        # Package points must never make an unmarked console release usable:
        # the grab needs the platform's name, its extension, a title ID, the
        # platform's indexer category or a path. PC releases never name their
        # platform, so PC keeps its category rules instead.
        return Judgement(-300, verdict=f"no {platform.name} evidence "
                                       "(platform name, extension, title ID, category or path)")
    if platform is not None and platform.media != "digital" and not (
            has_platform_evidence or in_dat or names_platform(release.title, platform.slug)):
        # `Bionicle Heroes (us)` names no console, and its indexer files it
        # under Nintendo DS. The category only breaks that silence: some
        # indexers file every handheld under DS, so `Trogdor GBA-MiRAGE` found
        # there is still a GBA release. A title ID or an exact DAT entry says
        # as much as the name does.
        filed = filed_under(release.categories)
        if filed and not same_machine(filed, platform.slug):
            return Judgement(-300, verdict=f"the indexer files it under another platform ({filed})")
    if has_platform_evidence:
        add(10, "title matches")
    if release.protocol == "hub":
        add(5, "ROM Hub source")

    # A cartridge ROM is small. An oversized "release" for a cartridge platform
    # is a romset, a PC port, or a disc image -- none of which this pipeline can
    # hand to a browser emulator.
    #
    # The ceiling is per platform (Platform.max_size) because one number cannot
    # describe both a 32KB Atari cartridge and a 64MB N64 one. The single 512MB
    # limit this replaces was larger than every cartridge ever made, so a 452MB
    # PC build of Final Fantasy III passed it and, being the best-seeded result,
    # was picked for a SNES request.
    ceiling = 8192 * 1024 * 1024
    if platform is not None:
        medium = "disc image" if platform.is_disc else "cartridge"
        prof_max = getattr(profile, "max_size_bytes", 0) if profile else 0
        if prof_max > 0:
            if getattr(profile, "_max_size_is_global", False):
                ceiling = min(platform.max_release_size, prof_max)
            else:
                ceiling = prof_max
        else:
            ceiling = platform.max_release_size
        if platform.max_set_size and not (
                names_plat or path_confirms_platform
                or names_platform(release.title, platform.slug)
                or set(PLATFORM_CATEGORIES.get(platform.slug, ())) & set(release.categories)):
            # More than one disc has to say which console it is for: a lone
            # ".iso" is one disc, and a bigger one is usually the PC game.
            ceiling = min(ceiling, platform.max_size)
        if release.size > ceiling:
            return Judgement(
                -400,
                verdict=f"too big for a {platform.name} {medium} "
                        f"({release.size // 1048576}MB, ceiling "
                        f"{ceiling // 1048576}MB)")
        if 0 < release.size < _size_floor(platform) and held_parts != {DLC}:
            # The floor is per medium for the same reason the ceiling is. Four
            # kilobytes is a real floor for an Atari cartridge and no floor at
            # all for a disc: a few hundred KB offered for a PlayStation
            # request is a patch, a cheat file or a lone .cue, and every one of
            # those imports cleanly and boots nothing.
            #
            # `0 <` because zero means UNKNOWN, not tiny. Sources that publish
            # no size -- an RSS feed, MiNERVA's search API -- reported 0 and
            # every one of their releases was rejected as "too small", however
            # good the title match was. Absent evidence is not evidence of
            # absence; the title and extension checks still decide those.
            # A DLC can be a license-only package of a few kilobytes,
            # so DLC asked for on its own is exempt.
            return Judgement(
                -400,
                verdict=f"too small to be a {platform.name} {medium}")

    if profile and getattr(profile, "size_weight", 0) > 0 and getattr(release, "size", 0) > 0:
        if platform is not None:
            calc_ceiling = ceiling
        else:
            prof_max = getattr(profile, "max_size_bytes", 0)
            calc_ceiling = prof_max if prof_max > 0 else ceiling
        size_adj = profile.size_score_for(release.size, calc_ceiling)
        if size_adj:
            add(*size_adj)

    if profile:
        for delta, text in profile.adjustments(lowered, platform.slug if platform else "",
                                               content_path=release.torrent_file_path,
                                               platform_evidence=has_platform_evidence):
            add(delta, text)

    if preferred:
        add(PREFERRED_GROUP_BONUS, f"preferred group ({preferred_group.strip()})")

    # Last, and never below 1: it ranks a NUP under an equal installable
    # release, but is not on its own the reason a lone NUP is refused. A title
    # tagged "(NUP)" without the extension has no +60 for it to come out of.
    if platform is not None and platform.slug in ("switch", "switch-2") and points > 1 and (
            _has_extension(lowered, (".nup",)) or _mentions(lowered, "nup")):
        add(-min(_NUP_PENALTY, points - 1),
            "NUP container: installable formats are preferred")

    # Never below 1, like the NUP rule: it ranks, and is not a refusal.
    if points > 1 and (longer_name or _reading_of(release.title, wanted, packaged) == VARIANT):
        add(-min(_VARIANT_PENALTY, points - 1),
            f"may not be exactly {wanted!r}: ranked below the exact title")

    return Judgement(points, tuple(reasons))


#: The smallest plausible download, per medium. A CD-based game can genuinely
#: be small -- some are a few megabytes of data and a lot of silence -- so this
#: is set to catch a file that is not a disc at all rather than to judge how
#: much of the disc was used.
_DISC_FLOOR = 1024 * 1024
_CARTRIDGE_FLOOR = 4 * 1024


def infer_platform(release: Release) -> Platform | None:
    """Infer the platform of a release when Interactive Search ran with Any platform.

    Checks in order of specificity:
      1. Unique physical ROM extensions in `release.title` or
         `release.torrent_file_path` (e.g. `.sfc` -> `snes`,
         `.z64` -> `n64`, `.gba` -> `gba`).
      2. Explicit platform markers/aliases in `release.title` (longest alias
         matched first so `"game boy advance"` resolves to `gba` before
         `"game boy"` resolves to `gb`).
      3. Shared Switch extensions fall back to the original Switch unless
         the title or torrent path explicitly identifies Switch 2.
      4. PC scene/repack markers (`fitgirl`, `dodi`, `elamigos`, `gog`, etc.)
         or Newznab/Torznab PC category IDs (`4050` PC/Games) -> `win`.
    """
    from .platforms import PLATFORMS, resolve

    # 0. The source said which platform it is (a Hydra row's platform code).
    hinted = resolve(release.platform_hint) if getattr(release, "platform_hint", "") else None
    if hinted is not None:
        return hinted

    text = f"{release.title or ''} {release.torrent_file_path or ''}".lower()
    # 1. Unique ROM extension
    ext_owners: dict[str, list[Platform]] = {}
    for p in PLATFORMS:
        for ext in p.extensions:
            if ext in (".zip", ".7z", ".rar", ".iso", ".bin", ".cue", ".chd",
                       ".exe", ".msi", ".pkg", ".rom"):
                continue
            ext_owners.setdefault(ext.lower(), []).append(p)
    for ext, owners in sorted(ext_owners.items(), key=lambda kv: -len(kv[0])):
        if len(owners) == 1 and _has_extension(text, (ext,)):
            return owners[0]

    # The Switch 2 collection folder can identify packages whose own names
    # omit the console. Check it before the generic Switch package fallback.
    if any(_mentions(text, name) for name in ("switch 2", "switch2")):
        return resolve("switch-2")

    # 2. Explicit platform name / alias in title (longest first)
    lowered = (release.title or "").lower()
    candidates: list[tuple[int, str, Platform]] = []
    for p in PLATFORMS:
        tokens = {p.slug.lower(), p.name.lower(), *(a.lower() for a in p.aliases)} - _NON_SCORING_ALIASES
        for tok in tokens:
            # Skip generic 2-letter tokens like "pc" or "dc" only if we handle them carefully;
            # _mentions enforces word boundaries.
            if len(tok) < 2:
                continue
            if _mentions(lowered, tok):
                candidates.append((len(tok), tok, p))
    if candidates:
        candidates.sort(key=lambda item: (-item[0], item[1]))
        return candidates[0][2]

    # Preserve inference for unlabeled Switch packages from older indexers.
    if any(_has_extension(text, (ext,)) for ext, owners in ext_owners.items()
           if {p.slug for p in owners} == {"switch", "switch-2"}):
        return resolve("switch")

    # Shared non-PC ROM extensions (e.g. `.nib` owned by C64 and Apple II)
    # are ambiguous between those systems and must not fall through to Windows
    # solely because an indexer filed them under a PC category. Generic disc
    # image extensions (`.img`, `.ccd`) stay eligible for PC fallback.
    if any(_has_extension(text, (ext,)) for ext, owners in ext_owners.items()
           if len(owners) > 1
           and ext not in _AMBIGUOUS_PC_EXTENSIONS
           and ext != ".ccd"
           and "win" not in {p.slug for p in owners}):
        return None

    # 4. PC repack / scene markers or PC Torznab category (4050)
    if any(_mentions(lowered, marker) for marker in PC_RELEASE_MARKERS):
        return resolve("win")
    cats = set(release.categories or ())
    if any(4000 <= c < 4100 for c in cats):
        return resolve("win")
    return None



def _size_floor(platform: Platform) -> int:
    if platform.slug in ("ps2", "ngc", "xbox"):
        return 8 * 1024 * 1024
    return _DISC_FLOOR if platform.is_disc else _CARTRIDGE_FLOOR


def score(release: Release, wanted: str, platform: Platform | None = None,
          *, profile=None, blocklist=None, parts=None, preferred_group: str = "",
          dat_entry=None, aliases=None, owned=None) -> int:
    """Rank a release. Higher is better; negative means "do not take this"."""
    return judge(release, wanted, platform, profile=profile, blocklist=blocklist,
                 parts=parts, preferred_group=preferred_group,
                 dat_entry=dat_entry, aliases=aliases, owned=owned).points


def explain(release: Release, wanted: str,
            platform: Platform | None = None,
            *, profile=None, blocklist=None, parts=None,
            preferred_group: str = "") -> list[str]:
    """Why this release scored what it did, worst reason first."""
    return judge(release, wanted, platform, profile=profile, blocklist=blocklist,
                 parts=parts, preferred_group=preferred_group).why()


def package_class(release: Release, wanted: str, platform: Platform | None) -> str:
    """"base game + update" style label on platforms with updates and DLC; "" elsewhere."""
    if platform is None or platform.slug not in PACKAGE_PLATFORMS:
        return ""
    return describe_parts(held_parts(release.title, wanted, platform.slug))


def protocol_rank(release: Release, profile) -> int:
    """Defer the other download protocol after normal release eligibility checks."""
    preferred = getattr(profile, "preferred_protocol", "auto")
    return int(preferred in ("torrent", "usenet")
               and release.protocol in ("torrent", "usenet")
               and release.protocol != preferred)


#: More versions of one update than this on offer at once are not real.
_MAX_OFFERED_VERSIONS = 200


def newest_first(releases: list[Release], wanted: str, platform: Platform | None, *,
                 parts=None, preferred_group: str = "", aliases=None,
                 profile=None) -> tuple[list[Release], set[int]]:
    """`releases`, best first, with each update's newest version in front of its older ones.

    Only for a request for the update without the game, and only where a newer
    update replaces the older ones. A version decides between releases that
    are otherwise the same offer: the same name, regions, title ID, parts and
    protocol, and equally from the preferred group or not. They trade the
    places the score gave them among each other, so nothing else moves up or
    down: not "Game Origins Update v9.0", and not an update that states no
    version.

    Also returns the `id()` of every release that has a newer one before it.
    """
    asked = set(normalise_parts(parts))
    if (platform is None or platform.slug not in update_versions.CUMULATIVE_PLATFORMS
            or UPDATE not in asked or BASE in asked):
        return releases, set()
    offers: dict[tuple, list[tuple[int, update_versions.Version]]] = {}
    for place, release in enumerate(releases):
        named = matched_title(release.title, wanted, aliases, packaged=True) or wanted
        held = held_parts(release.title, named, platform.slug)
        version = update_versions.stated_version(release.title, named, platform.slug)
        if UPDATE not in held or version is None:
            continue
        name = _strip_brackets(title_before_parts(
            _scene_spaced(_VERSION_STRING.sub(" ", release.title)), named))
        offer = (_normalise(name), frozenset(detect_regions(release.title)), held & asked,
                 BASE in held, update_versions.offered_family(release.title, platform.slug),
                 names_group(release.title, preferred_group), protocol_rank(release, profile))
        offers.setdefault(offer, []).append((place, version))
    ordered, older = list(releases), set()
    for offer in offers.values():
        waiting: dict[update_versions.Version, list[int]] = {}
        for place, version in offer:
            waiting.setdefault(version, []).append(place)
        versions = list(waiting)
        if not 1 < len(versions) <= _MAX_OFFERED_VERSIONS:
            continue
        for place, _ in offer:
            # The best one left, or one certainly newer than it.
            best = min(waiting, key=lambda version: waiting[version][0])
            while newer := next((v for v in waiting if update_versions.compare(v, best) == 1), None):
                best = newer
            release = releases[waiting[best].pop(0)]
            if not waiting[best]:
                del waiting[best]
            ordered[place] = release
            if any(update_versions.compare(v, best) == 1 for v in versions):
                older.add(id(release))
    return ordered, older


def best_release(releases: list[Release], wanted: str,
                 platform: Platform | None = None, *,
                 profile=None, blocklist=None, parts=None,
                 preferred_group: str = "", dat_entry=None,
                 aliases=None, owned=None) -> Release | None:
    """The highest-scoring usable release, or None if nothing qualifies.

    `aliases` are the game's other titles, and `owned` what the library has of
    its updates; see `judge`. Of the same update in several versions the newest
    goes first (`newest_first`), because an older one would only be replaced.
    A release marked `manual_only` is never the pick.
    """
    aliases = clean_aliases(wanted, aliases)
    releases = [r for r in releases if not getattr(r, "manual_only", "")]
    ranked = [(judge(r, wanted, platform, profile=profile,
                     blocklist=blocklist, parts=parts,
                     preferred_group=preferred_group,
                     dat_entry=dat_entry, aliases=aliases, owned=owned).points, r)
              for r in releases]
    ranked = [(s, r) for s, r in ranked if s > 0]
    if not ranked:
        return None
    if getattr(profile, "preferred_protocol", "auto") in ("usenet", "torrent"):
        # A release without a download link cannot prevent a usable fallback.
        ranked = [(s, r) for s, r in ranked if r.download_url] or ranked
    # Apply protocol preference, then score, then the classifier's view of
    # what each release is, then size. The classifier only orders releases
    # the rules scored the same.
    want = release_classifier.wanted_kind(wanted)
    kind = {id(r): release_classifier.tie_rank(r.title, want) for _, r in ranked}
    size_pref = (getattr(profile, "size_preference", "") or "auto").lower() if profile else "auto"
    if size_pref == "smaller":
        ranked.sort(key=lambda pair: (protocol_rank(pair[1], profile), -pair[0], kind[id(pair[1])], pair[1].size))
    elif size_pref == "larger":
        ranked.sort(key=lambda pair: (protocol_rank(pair[1], profile), -pair[0], kind[id(pair[1])], -pair[1].size))
    elif size_pref == "none":
        ranked.sort(key=lambda pair: (protocol_rank(pair[1], profile), -pair[0], kind[id(pair[1])]))
    else:
        if platform is not None and platform.is_disc:
            ranked.sort(key=lambda pair: (protocol_rank(pair[1], profile), -pair[0], kind[id(pair[1])], -pair[1].size))
        else:
            ranked.sort(key=lambda pair: (protocol_rank(pair[1], profile), -pair[0], kind[id(pair[1])], pair[1].size))
    ordered, _ = newest_first([r for _, r in ranked], wanted, platform, parts=parts,
                              preferred_group=preferred_group, aliases=aliases, profile=profile)
    return ordered[0]


_EXTRA_SUFFIXES = (
    ".nfo", ".txt", ".diz", ".sfv", ".jpg", ".jpeg", ".png",
    ".url", ".md5", ".sha1", ".par2", ".exe", ".bat",
)


def is_extra(name: str) -> bool:
    """Whether a download's file only accompanies the game."""
    return name.lower().endswith(_EXTRA_SUFFIXES)


@dataclass(frozen=True)
class RomSet:
    """Every file that has to be imported for one game to work.

    A cartridge is a set of one and always was. A disc is not, and treating it
    as one is the quietest way to break a library: a `.cue` is a few hundred
    bytes of text naming tracks, so importing it alone produces an entry with a
    title, a cover, a plausible size and no game. Nothing downstream can tell
    that apart from a working import -- not the scanner, not the player, not
    the operator until they press play.

    `primary` is the file an emulator is pointed at. `members` is everything
    that has to travel with it, `primary` included.
    """

    primary: str
    members: tuple[str, ...]
    # Where the set's directory layout starts, or None for a flat set.
    #
    # Most multi-file games are a sheet and its tracks, and those are published
    # flat into one folder. An Xbox 360 Games-on-Demand package is not: its
    # header names nothing, and the console (and Xenia) find the `Data0000...`
    # parts only by their place in `<TitleID>/00007000/<id>.data/`. Members
    # of a set with a root keep their path relative to it ("" is the top of
    # the download).
    layout_root: str | None = None

    @property
    def is_multi_file(self) -> bool:
        """Whether the set is published as a folder rather than one file.

        A set with a layout root is a folder even when it holds one file: an
        XBLA package is a single extensionless file that means nothing once
        lifted out of `<TitleID>/000D0000/`.
        """
        return len(self.members) > 1 or self.layout_root is not None


#: What a sheet names its tracks with. Read out of `SIDECAR_FOR` in
#: `RommStreamServer/archives.py` rather than derived again here: that table
#: is already proven against this library, and two copies of the same
#: knowledge would drift in opposite directions.
_SIDECAR_FOR: dict[str, tuple[str, ...]] = {
    ".cue": (".bin", ".img", ".iso"),
    ".gdi": (".bin", ".raw"),
    ".ccd": (".img", ".sub"),
    ".mds": (".mdf",),
}

#: A playlist binds the discs of one game together. RetroArch and EmulatorJS
#: both take an `.m3u` as the thing you load for a multi-disc game, so when one
#: is present it is the primary regardless of what else the release holds --
#: importing disc one of three is not importing the game.
_PLAYLIST = ".m3u"


#: Platforms whose games may arrive as a console folder layout rather than as
#: a file with a known extension. See `_xbox360_layout_sets`.
_XBOX360_LAYOUT_PLATFORMS = frozenset({"xbox360"})

#: Xbox 360 content-type folders that hold a whole game. 00007000 is Games on
#: Demand (the format an RGH/JTAG console boots a disc as from its hard
#: drive), 000D0000 is Xbox Live Arcade and 00004000 is an NXE disc install.
#: Title updates (000B0000) and DLC (00000002) only ever travel with a game.
_XBOX360_GAME_CONTENT = frozenset({"00007000", "000d0000", "00004000"})
#: Public for the library scan, which applies the same rules on disk.
XBOX360_GAME_CONTENT = _XBOX360_GAME_CONTENT
_XBOX360_TITLE_ID = re.compile(r"[0-9a-f]{8}", re.IGNORECASE)
_XBOX360_EXECUTABLE = "default.xex"
#: An STFS package's file name is its content ID: a long run of hex digits
#: (40-42 in the wild). Thirty-two or more is evidence enough on its own --
#: no readme or licence is named like that -- for an XBLA package shipped as
#: a single file with no TitleID folders and no `.data` part. Shorter hex
#: names (a 20-digit GoD header) still need their `.data` folder.
_XBOX360_CONTENT_ID = re.compile(r"[0-9a-f]{32,}", re.IGNORECASE)
#: Every Xbox 360 content-type folder is `000` and five more hex digits:
#: 00000002 marketplace (DLC), 000B0000 title update, 00009000 avatar item and
#: so on. TitleIDs carry a publisher prefix (4D53..., 4343..., 5841...) and do
#: not start that way. A package in one of these that is not a game type is
#: an add-on, whatever its name says, and never a game of its own.
_XBOX360_CONTENT_TYPE = re.compile(r"000[0-9a-f]{5}", re.IGNORECASE)


#: An STFS/SVOD package (`CON `, `LIVE` or `PIRS`) states its content type,
#: as a big-endian word, at 0x344 of its header -- the same value its
#: content-type folder is named after.
_STFS_MAGIC = (b"CON ", b"LIVE", b"PIRS")
_STFS_CONTENT_TYPE = slice(0x344, 0x348)
#: How much of a file `xbox360_package_is_game` needs.
XBOX360_HEADER_SIZE = 0x348


def xbox360_package_is_game(head: bytes | None) -> bool | None:
    """What an Xbox 360 package's own header says it is.

    True for a game content type (Games on Demand, XBLA, a disc install),
    False for anything else (DLC, a title update, or not a package at all),
    and None when the header could not be read, so the caller falls back to
    what names and folders say.
    """
    if head is None or len(head) < XBOX360_HEADER_SIZE:
        return None
    if head[:4] not in _STFS_MAGIC:
        return False
    content_type = int.from_bytes(head[_STFS_CONTENT_TYPE], "big")
    return f"{content_type:08x}" in _XBOX360_GAME_CONTENT


def _xbox360_add_on_folder(parent: str) -> bool:
    """Whether `parent` is a content-type folder that holds no game."""
    return (bool(_XBOX360_CONTENT_TYPE.fullmatch(parent))
            and parent.lower() not in _XBOX360_GAME_CONTENT)


def is_xbox360_add_on(path: str) -> bool:
    """Whether `path` is Xbox 360 add-on content picked on its own: an add-on
    content-type folder (`00000002` DLC, `000B0000` title update) or a file
    directly inside one. Such a pick has no game in it to import."""
    parts = [p for p in str(path).replace("\\", "/").rstrip("/").split("/") if p]
    return bool(parts) and (_xbox360_add_on_folder(parts[-1])
                            or (len(parts) > 1 and _xbox360_add_on_folder(parts[-2])))


#: Files a release adds about itself. They never belong to a folder-layout
#: game; everything else under a layout's root does, because an extracted
#: game's own `.txt`, `.png` or `.exe` is as much the game as its `.xex`.
_RELEASE_METADATA = (".nfo", ".sfv", ".diz", ".url", ".par2", ".md5", ".sha1")


def _under(path: str, root: str) -> bool:
    """True when `path` lies inside directory `root` ("" is the top)."""
    return not root or path.startswith(root + "/")


def _layout_set(primary: str, members, root: str) -> RomSet:
    """A layout set with `primary` first and every member once."""
    return RomSet(primary, (primary, *(m for m in members if m != primary)),
                  layout_root=root)


def _layout_member_name(name: str) -> str:
    """Strip explicit current-directory prefixes, preserving other components."""
    name = name.replace("\\", "/")
    offset = 0
    while name.startswith("./", offset):
        offset += 2
    return name[offset:]


def is_xbox360_package_header(name: str, parent: str, has_data_folder: bool) -> bool:
    """Whether a file named `name` in folder `parent` is a 360 package header.

    The library scan's half of `_xbox360_layout_sets`: an extensionless file
    that sits in a game content-type folder (`00007000`, `000D0000`,
    `00004000`), beside its own `<name>.data/` folder, or is named with a
    full-length content ID (a bare XBLA package) -- unless it sits in an
    add-on content-type folder (DLC, title update), which never holds a game.
    """
    if "." in name or not name or _xbox360_add_on_folder(parent):
        return False
    return (has_data_folder or parent.lower() in _XBOX360_GAME_CONTENT
            or bool(_XBOX360_CONTENT_ID.fullmatch(name)))


def _xbox360_layout_sets(filenames: list[str], head=None) -> list[RomSet]:
    """Xbox 360 games that are a folder layout rather than a disc image.

    Three layouts exist besides an ISO, and all are what a modded (RGH/JTAG)
    console or Xenia is pointed at:

    * a content package -- Games on Demand, XBLA, or an NXE install -- laid out
      as `<TitleID>/<content type>/<id>` with the GoD parts in `<id>.data/`;
    * the same package with those two folders stripped, as many RGH
      releases ship it: an extensionless header beside its `<id>.data/`, or
      for XBLA a single file named with its full-length content ID;
    * an extracted disc: a folder holding `default.xex` and the game files
      beside and beneath it.

    None of these has an extension to recognise, and none survives being
    flattened, so each is returned with a `layout_root`. A content package is
    grouped by its TitleID folder, so a multi-disc GoD game -- two headers in
    one `00007000` -- stays one game, and an update or DLC folder beside it
    travels with it. A bare GoD package keeps only its headers and their data
    parts, because its root is often the top of the download, where the box
    art and readme sit. Release metadata (`.nfo`, `.sfv`, ...) never travels.

    A package known only by its content-ID name is a game of its own: two
    XBLA packages side by side are two games. When `head(name, size)` can
    read it, its header must say it is a game. With an importer reader present,
    unreadable headers are not accepted for ambiguous bare packages.
    """
    normalised = {f: _layout_member_name(f) for f in filenames
                  if not f.lower().endswith(_RELEASE_METADATA)}
    sets: list[RomSet] = []
    consumed: set[str] = set()

    def under(root: str) -> list[str]:
        return [f for f, path in normalised.items()
                if _under(path, root) and f not in consumed]

    titles: dict[str, list[str]] = {}
    for original, path in normalised.items():
        parts = path.split("/")
        # <TitleID>/<content type>/<header>: the header sits directly in the
        # content-type folder; GoD data parts sit one level deeper.
        if (len(parts) >= 3 and _XBOX360_TITLE_ID.fullmatch(parts[-3])
                and parts[-2].lower() in _XBOX360_GAME_CONTENT):
            titles.setdefault("/".join(parts[:-2]), []).append(original)
    for title_dir in sorted(titles):
        headers = sorted(titles[title_dir], key=lambda f: normalised[f].lower())
        members = under(title_dir)
        consumed.update(members)
        sets.append(_layout_set(headers[0], members, _parent(title_dir)))

    # A bare header needs evidence: its `.data` folder, or -- for an XBLA
    # package shipped as one file -- a full-length content ID for a name. An
    # extensionless file alone is not enough.
    # Match the package directory nearest each data part. A parent folder
    # called Games.data is not the owner of Game/HEADER.data/Data0000.
    owners = {f: path.rsplit(".data/", 1)[0] for f, path in normalised.items()
              if ".data/" in path}
    data_owners = set(owners.values())
    bare: dict[str, list[str]] = {}
    standalone: list[str] = []
    for original, path in normalised.items():
        name = _basename(path)
        # A file directly inside a `.data` folder is a data part, never a
        # header, whatever it is called.
        parent = _parent(path)
        if (original in consumed or "." in name
                or parent.lower().endswith(".data")
                or _xbox360_add_on_folder(_basename(parent))):
            continue
        if path in data_owners:
            # Headers beside their data parts: one game, such as the discs
            # of a multi-disc GoD set.
            bare.setdefault(parent, []).append(original)
        elif (_XBOX360_CONTENT_ID.fullmatch(name)
              and (head is None or xbox360_package_is_game(
                  head(original, XBOX360_HEADER_SIZE)) is True)):
            standalone.append(original)
    for root in sorted(bare):
        headers = sorted(bare[root], key=lambda f: normalised[f].lower())
        owned = {normalised[h] for h in headers}
        members = [f for f in under(root)
                   if normalised[f] in owned
                   or owners.get(f) in owned]
        consumed.update(members)
        sets.append(_layout_set(headers[0], members, root))
    for original in sorted(standalone, key=lambda f: normalised[f].lower()):
        consumed.add(original)
        sets.append(_layout_set(original, [original], _parent(normalised[original])))

    executables = sorted(
        (f for f, path in normalised.items() if f not in consumed
         and _basename(path).lower() == _XBOX360_EXECUTABLE),
        # The shallowest first: a game folder may carry nested executables.
        key=lambda f: (normalised[f].count("/"), normalised[f].lower()))
    for primary in executables:
        if primary in consumed:
            continue
        root = _parent(normalised[primary])
        members = under(root)
        consumed.update(members)
        sets.append(_layout_set(primary, members, root))
    return sets


def _layout_sets(filenames: list[str], platform: Platform, head=None) -> list[RomSet]:
    """Folder-layout games for platforms that have them; [] for the rest.

    Takes the download's full file list, not the one with extras removed: a
    file under a layout's root belongs to the game whatever its extension.
    A disc image keeps precedence: these are only considered when the
    download holds no ISO, so a release that ships both imports as before.
    """
    if platform.slug not in _XBOX360_LAYOUT_PLATFORMS:
        return []
    if any(f.lower().endswith(".iso") for f in filenames):
        return []
    return _xbox360_layout_sets(filenames, head)


def pick_rom_file(filenames: list[str], platform: Platform) -> str | None:
    """Which file in a finished download is the ROM to import.

    Kept for callers that want a single name, and implemented on top of
    `pick_rom_set` so the two can never disagree about which file is the ROM.
    """
    chosen = pick_rom_set(filenames, platform)
    return chosen.primary if chosen else None


def _digital_set(filenames: list[str]) -> RomSet | None:
    """A PC release as one set: the installer and everything it needs.

    A FitGirl or DODI download is setup.exe plus its .bin archives plus
    whatever else the repacker shipped, and cherry-picking the .exe out of
    that is how you import an installer that cannot install. Everything is
    kept -- including the files other platforms treat as extras -- and the
    primary is the setup executable when one exists, because that is the
    file a person runs.
    """
    if not filenames:
        return None
    exes = [f for f in filenames if _basename(f).lower().endswith(".exe")]
    # Game installers outrank redistributables regardless of path depth.
    # Recognized numbered/architecture-suffixed setup names are candidates too.
    exact = [f for f in exes if _basename(f).casefold() == "setup.exe"]
    variants = [f for f in exes if f not in exact and re.search(
        r"(?<![a-z0-9])setup(?:[0-9]+|x(?:86|64))?(?![a-z0-9])",
        _stem(f).casefold())]
    candidates = exact + variants

    def setup_rank(candidate: str) -> tuple[bool, bool, int, str, str]:
        """Prefer game installers, exact setup names, then shallower paths."""
        path = candidate.replace("\\", "/")
        parents = path.split("/")[:-1]
        redistributable = any(part.casefold() in {
            "_commonredist", "redist", "redistributables", "vcredist", "directx",
        } for part in parents)
        variant = _basename(candidate).casefold() != "setup.exe"
        return redistributable, variant, len(parents), path.casefold(), path

    primary = (min(candidates, key=setup_rank) if candidates
               else exes[0] if exes else filenames[0])
    return RomSet(primary, tuple(filenames))


def _playable(filenames: list[str]) -> list[str]:
    """The files that may be a game: no extras, and no package listed twice.

    A download can hold a package and its copy with ".hdf" added.
    """
    names = set(filenames)
    return [f for f in filenames if not is_extra(f) and (real_name(f) == f or real_name(f) not in names)]


def pick_rom_set(filenames: list[str], platform: Platform, *,
                 read=None, head=None) -> RomSet | None:
    """Which files in a finished download make up the game.

    Prefers the platform's own extensions in declared order, then falls back to
    any file that is not obviously an extra. Returns None when the download
    holds nothing playable, which is a real outcome worth reporting rather than
    guessing at.

    `read(name) -> bytes | None` gives access to a sheet's contents. The caller
    owns it because only the caller knows whether a name is a path on disk or a
    member of an archive. It is optional: without it the sidecar fallback still
    produces a complete set, just a more generous one.
    """
    if not filenames:
        return None

    if platform.media == "digital":
        return _digital_set(filenames)

    playable = _playable(filenames)

    # A playlist first, and only for a platform that declares it -- an .m3u
    # beside a SNES rom is somebody else's file.
    if _PLAYLIST in platform.extensions:
        playlists = [f for f in playable if f.lower().endswith(_PLAYLIST)]
        if playlists:
            primary = sorted(playlists, key=lambda f: (-_region_rank(f), len(f)))[0]
            listed = _playlist_members(primary, playable, read)
            return RomSet(primary, (primary, *listed))

    layouts = _layout_sets(filenames, platform, head)
    if layouts:
        return layouts[0]

    for ext in platform.extensions:
        matches = [f for f in playable if real_name(f).lower().endswith(ext)]
        if not matches:
            continue
        # A multi-dump archive: prefer the region the scorer prefers too.
        matches.sort(key=lambda f: (-_region_rank(f), len(f)))
        primary = matches[0]
        sidecars = _sidecars_for(primary, playable, read)
        return RomSet(primary, (primary, *sidecars))
    return None


def pick_all_rom_sets(filenames: list[str], platform: Platform, *,
                      read=None, head=None) -> list[RomSet]:
    """Every valid ROM set the archive holds, not just the best one.

    A cartridge zip may bundle several ROMs (a 3-in-1 collection, a bundle of
    homebrew).  pick_rom_set keeps the one that ranks highest; this returns all
    of them so that importing a multi-ROM zip does not silently drop games.
    Disc releases and playlists are unchanged -- a cue with its bins is one
    game regardless.
    """
    if not filenames:
        return []

    if platform.media == "digital":
        one = _digital_set(filenames)
        return [one] if one else []

    playable = _playable(filenames)

    if _PLAYLIST in platform.extensions:
        playlists = [f for f in playable if f.lower().endswith(_PLAYLIST)]
        if playlists:
            sets = []
            for primary in sorted(playlists,
                                  key=lambda f: (-_region_rank(f), len(f))):
                listed = _playlist_members(primary, playable, read)
                sets.append(RomSet(primary, (primary, *listed)))
            return sets if sets else []

    # Extension groups in the platform's declared order, exactly as
    # `pick_rom_set` does. Flattening them into one list and sorting by name
    # loses that priority, and a track file then outranks the sheet that owns
    # it: a Dreamcast .gdi with track01.bin beside it produced "track01.bin"
    # as one game and the .gdi as another, because the track's name is
    # shorter. The descriptor has to be considered first so it can claim its
    # own tracks as sidecars before they are mistaken for games.
    sets: list[RomSet] = _layout_sets(filenames, platform, head)
    consumed: set[str] = {name for game in sets for name in game.members}

    for ext in platform.extensions:
        matches = [f for f in playable
                   if real_name(f).lower().endswith(ext) and f not in consumed]
        # A multi-dump archive: prefer the region the scorer prefers too.
        matches.sort(key=lambda f: (-_region_rank(f), len(f)))
        for primary in matches:
            if primary in consumed:
                continue
            sidecars = _sidecars_for(primary, playable, read)
            members = (primary, *sidecars)
            consumed.update(members)
            sets.append(RomSet(primary, members))

    return sets


def _sidecars_for(primary: str, filenames: list[str], read) -> tuple[str, ...]:
    """The track files `primary` cannot boot without.

    Read out of the sheet where possible. A sheet states its tracks by name,
    and that is the only source that gets a directory holding two discs right:
    both cues may say `game.bin`, and each means the one beside it.
    """
    ext = _suffix(primary)
    wanted = _SIDECAR_FOR.get(ext)
    if not wanted:
        return ()

    named = _names_in_sheet(primary, read, _cue_and_gdi_names)
    if named is not None:
        found = _resolve_beside(primary, named, filenames)
        if found:
            return found

    # The sheet could not be read, or named nothing this download holds.
    #
    # Deliberately over-inclusive from here. A file too many costs disk; a file
    # too few costs a game that imports, displays and does not boot -- and the
    # operator finds out at the point where they have already committed.
    return _companions(primary, filenames, wanted)


def _playlist_members(primary: str, filenames: list[str], read) -> tuple[str, ...]:
    """The disc images an `.m3u` lists, and their own sidecars.

    A playlist may name `.cue` files rather than whole-disc images, in which
    case each of those drags its own tracks along -- which is why this recurses
    through `_sidecars_for` rather than stopping at the names in the file.
    """
    named = _names_in_sheet(primary, read, _playlist_names)
    listed = _resolve_beside(primary, named or (), filenames)
    if not listed:
        # No readable playlist: take every disc image beside it. A playlist
        # with nothing under it is not a game.
        listed = tuple(f for f in filenames
                       if f != primary and _same_parent(primary, f)
                       and _suffix(f) != _PLAYLIST)
    out: list[str] = []
    for disc in listed:
        for name in (disc, *_sidecars_for(disc, filenames, read)):
            if name not in out:
                out.append(name)
    return tuple(out)


def _names_in_sheet(primary: str, read, parse) -> tuple[str, ...] | None:
    """Filenames a sheet refers to, or None when it could not be read.

    None and () mean different things and both are real: None is "no answer
    available, fall back", () is "the sheet was read and named nothing".
    """
    if read is None:
        return None
    try:
        raw = read(primary)
    except Exception:  # an unreadable member must not end the import
        log.warning("could not read %r to find its tracks", primary)
        return None
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    return parse(raw)


# `FILE "Track 01.bin" BINARY`, and the unquoted form some writers emit.
#
# Every gap is `[ \t]`, never `\s`. `\s` matches a newline, and a sheet is a
# line-oriented format where that is the difference between reading it and
# reading through it: a .gdi opens with a bare track count, and `\s+` let the
# first pattern start on that count, run over the line break, and capture the
# *sector size* of track one as its filename -- silently dropping track one
# from every Dreamcast import.
_CUE_FILE = re.compile(r'^[ \t]*FILE[ \t]+(?:"([^"]+)"|(\S+))',
                       re.IGNORECASE | re.MULTILINE)

# A gdi track line: index, LBA, type, sector size, filename, offset. The
# filename is the first field that is not a bare number.
_GDI_LINE = re.compile(
    r'^[ \t]*\d+[ \t]+\d+[ \t]+\d+[ \t]+\d+[ \t]+(?:"([^"]+)"|(\S+))',
    re.MULTILINE)


def _cue_and_gdi_names(text: str) -> tuple[str, ...]:
    out: list[str] = []
    for pattern in (_CUE_FILE, _GDI_LINE):
        for match in pattern.finditer(text):
            name = match.group(1) or match.group(2)
            if name and name not in out:
                out.append(name)
    return tuple(out)


def _playlist_names(text: str) -> tuple[str, ...]:
    """An m3u is one path per line; `#` is a comment."""
    return tuple(
        line.strip() for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


def _resolve_beside(primary: str, named, filenames: list[str]) -> tuple[str, ...]:
    """Match names from a sheet against what the download actually holds.

    A sheet names its tracks relative to itself, so the match is made within
    the sheet's own directory. That is the whole reason two discs in one
    download do not bleed into each other: both sheets may say `game.bin`.
    """
    parent = _parent(primary)
    by_key = {}
    by_path = {}
    for f in filenames:
        by_path.setdefault(f.replace(chr(92), "/").casefold(), f)
        if _parent(f) == parent:
            by_key.setdefault(_basename(f).lower(), f)
    out: list[str] = []
    for name in named:
        relative = name.replace(chr(92), "/")
        key = posixpath.normpath(posixpath.join(parent, relative)).casefold()
        got = by_path.get(key) if not relative.startswith("/") and not key.startswith("../") else None
        # Some existing downloads have absolute paths or misplaced sheets.
        # Keep the approximate same-folder behavior for their import preview.
        got = got or by_key.get(_basename(relative).lower())
        if got and got != primary and got not in out:
            out.append(got)
    return tuple(out)


def _companions(primary: str, filenames: list[str],
                wanted: tuple[str, ...]) -> tuple[str, ...]:
    """Track files beside `primary`, when the sheet could not name them.

    Two passes, because the two real layouts need different answers. A
    download holding several games names each game's tracks after the game
    ("Game A (Track 01).bin"), so a shared stem is the right filter. A
    download holding one game names them `track01.bin`, sharing nothing with
    the sheet -- so when nothing shares the stem, everything beside it is
    taken.
    """
    stem = _stem(primary).lower()
    beside = [f for f in filenames
              if f != primary and _same_parent(primary, f)
              and _suffix(f) in wanted]
    shared = [f for f in beside if _stem(f).lower().startswith(stem)]
    return tuple(shared or beside)


def _parent(path: str) -> str:
    normalised = path.replace("\\", "/")
    return normalised.rsplit("/", 1)[0] if "/" in normalised else ""


def _basename(path: str) -> str:
    normalised = path.replace("\\", "/")
    return normalised.rsplit("/", 1)[-1]


def _stem(path: str) -> str:
    base = _basename(path)
    return base.rsplit(".", 1)[0] if "." in base else base


def _suffix(path: str) -> str:
    base = _basename(path)
    return ("." + base.rsplit(".", 1)[-1]).lower() if "." in base else ""


def _same_parent(a: str, b: str) -> bool:
    return _parent(a) == _parent(b)


def _region_rank(name: str) -> int:
    lowered = name.lower()
    for markers, value in _REGION_SCORE:
        if any(m in lowered for m in markers):
            return value
    return 0


# What can follow an extension and still leave it an extension: nothing, or a
# delimiter. A dot cannot -- ".smd." is followed by more name, which makes it a
# token in a scene release rather than the end of a filename.
_AFTER_EXTENSION = ("", " ", ")", "]", "}", ",", ";", '"', "'", "	")


def _has_extension(lowered: str, extensions: tuple[str, ...]) -> bool:
    """Whether a real ROM extension appears, not merely those characters.

    The bonus this feeds is the strongest platform signal the scorer has, on the
    grounds that ".smc" identifies a Super Nintendo cartridge better than any
    words in a title. That is only true of an actual extension. It used to be a
    plain substring test, and scene releases are dot-separated, so
    "Phantasy.Star.IV.USA.SMD.Virtual.Console" contained ".smd" and earned the
    full bonus for being a Wii package.

    It also matched a shorter extension inside a longer one -- Genesis declares
    both .md and .smd, and ".md" is inside ".smd" -- so a genuine .smd release
    matched twice and a dotted name containing "SMD" matched at all.
    """
    for ext in extensions:
        at = lowered.find(ext)
        while at != -1:
            end = at + len(ext)
            if lowered[end:end + 1] in _AFTER_EXTENSION:
                return True
            at = lowered.find(ext, at + 1)
    return False


def _mention_count(haystack: str, marker: str) -> int:
    """How many times `marker` appears in `haystack` as a whole word or phrase."""
    norm_marker = _normalise_marker(marker)
    if not norm_marker:
        return 0
    padded = f" {_normalise_marker(haystack)} "
    return len(re.findall(rf"(?<= ){re.escape(norm_marker)}(?= )", padded))


def _mentions_beyond_title(haystack: str, wanted: str | None, marker: str) -> bool:
    """Whether `haystack` names `marker` more often than the asked title does.

    A word that is part of the game's own name ("A Crack in Time", "Rune
    Factory") says nothing about the release; one more mention than the
    name holds is a tag the uploader added.
    """
    found = _mention_count(haystack, marker)
    return found > 0 and found > _mention_count(wanted or "", marker)


def _mentions(haystack: str, marker: str) -> bool:
    """Whether `marker` appears in `haystack` as a whole word or phrase.

    Substring matching is wrong here: "ds" is inside "worlds", and "pc" is
    inside "pcb", so a naive check disqualifies half of every result set.
    """
    norm_marker = _normalise_marker(marker)
    if not norm_marker:
        return False
    return f" {norm_marker} " in f" {_normalise_marker(haystack)} "
