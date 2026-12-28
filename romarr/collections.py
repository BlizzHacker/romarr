"""Whole sets, rather than one title at a time.

Two questions people actually ask that ROMarr could not answer:

  "Can I tell it I want a full set?"        -- and it had no notion of a set.
  "Why did it pick that dump?"              -- and 1G1R ran with no way to look.

Both are already answerable from what is loaded: a DAT lists every title a
system ever had, and `Dat.one_game_one_rom` already decides which dump of a
title wins. What was missing is the layer that compares that list against what
is on the shelf and says what to do about the difference.

Nothing here re-implements 1G1R. `Dat.one_game_one_rom` stays the only
selector, so a set built for cleaning and a grab made while acquiring cannot
disagree about which region wins -- they read the same ladder out of
`store.settings["preferred_regions"]`. `explain` exists to *show* that
decision, not to make a second one.

The plan is a report, not an action. Acquiring is a separate step that works
through it in batches and can be stopped and resumed, because a 3,000-title
set is not something to start as one all-or-nothing operation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .dat import BAD_DUMP, UNKNOWN, VERIFIED, Dat, Game

#: A title present on disk, and how much we trust it.
PRESENT_VERIFIED = "verified"
PRESENT_UNKNOWN = "unknown"
PRESENT_BAD = "bad"
MISSING = "missing"

#: Categories a DAT marks in the name. Kept as words rather than a regex per
#: category so the reason shown to the operator is the word that matched.
#:
#: `translation` is its own category, split out from `hack` on purpose: a
#: fan translation of a Japan-only game is the thing that MAKES that game
#: playable, not a novelty to exclude. The default set still leaves it out
#: (a translation is not the published dump), but the operator can now say
#: "fill the gaps with translations" without also un-excluding trainers and
#: pirate carts.
_FLAGS = {
    "proto": ("proto", "prototype"),
    "beta": ("beta",),
    "debug": ("debug",),
    "promo": ("promo",),
    "demo": ("demo", "sample", "kiosk"),
    "hack": ("hack", "trainer"),
    "translation": ("translation", "translated"),
    "unlicensed": ("unl", "unlicensed", "pirate", "aftermarket"),
}

_PAREN = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")

#: The scene's translation markers, which are not plain words: `[T-En]`,
#: `[T+Eng]`, `[T-De by Foo]`. Matched on the bracket group as a whole
#: because the `T-` / `T+` prefix is the signal, not a standalone token.
#: The language code after the marker is captured so the planner can honour
#: a configured language list instead of assuming English.
_TRANSLATION_MARK = re.compile(r"\bt[+-]\s*([a-z]{2,10})\b", re.IGNORECASE)

from .dat import Dat, Game, game_languages, normalise_lang

#: Three-letter and spelled-out language codes are normalised by
#: `dat.normalise_lang` so `[T-En]`, `[T+Eng]`, `[T-English]`, and DAT
#: `language "English"` fields all share one vocabulary.


def translation_langs_in(name: str) -> set[str]:
    """The fan-translation language codes a DAT/release name declares.

    Empty when the name carries a bare `(Translation)` word with no language
    marker -- the No-Intro convention does not record one. Callers decide what
    that means (`_langs_of` assumes English, preserving the behaviour from
    before languages were configurable).
    """
    return {normalise_lang(m.group(1))
            for m in _TRANSLATION_MARK.finditer(name or "")}


def _langs_of(name: str) -> set[str]:
    """The languages a translation name counts as, for policy matching.

    A name with an explicit marker yields those codes. A name that only says
    `(Translation)` / `(Translated)` yields `en`: the scene overwhelmingly
    translates into English, and assuming English for unmarked translations is
    exactly what the planner did before languages became configurable -- the
    default must not surprise existing users.
    """
    langs = translation_langs_in(name)
    if langs:
        return langs
    return {"en"}


def is_translation(name: str) -> bool:
    """Whether a DAT/release name is a fan translation, any language.

    Both conventions: the No-Intro `(Translation)` word and the scene's
    `[T-En]` / `[T+Eng]` / `[T-De]` marker.
    """
    if _TRANSLATION_MARK.search(name or ""):
        return True
    return "translation" in flags_in(name)


#: Bracketed DAT tags that mark a set of non-game media. Redump publishes
#: "Sony - PlayStation Portable (UMD Video)" and "(UMD Music)": films and
#: albums on PSP discs. Defaulting them to the PSP platform would plan a set
#: of PSP "games" that are not games, so they get no default platform.
_NON_GAME_DAT_TAGS = frozenset({"umd video", "umd music"})


def platform_for_dat(dat_name: str, catalog: dict | None = None) -> str:
    """The ROMarr platform a No-Intro or Redump DAT most likely describes.

    Only a default for the Collections page, never a decision: the operator
    can pick any platform. Without one the plan compared a DAT against the
    first page of the whole library and every request had nowhere to go, which
    is the most common way a first set "did nothing".

    `catalog` is the operator's own `dat_catalog_platforms` mapping and wins
    when it names this DAT. Otherwise the DAT's name is matched with
    `platforms.resolve`, which only accepts exact names and aliases: first the
    whole name without its bracketed tags, then the name without its vendor
    ("Nintendo - Game Boy Advance" -> "Game Boy Advance"), then each remaining
    part on its own ("Sega - Master System - Mark III" -> "Master System").
    The vendor part is never tried alone: "Nintendo" is an NES alias, and a
    Game Boy DAT must not default to the NES. Returns "" when nothing matches.
    """
    from .platforms import resolve

    name = str(dat_name or "").strip()
    if not name:
        return ""
    for key, slug in (catalog or {}).items():
        if str(key).strip().casefold() == name.casefold():
            chosen = resolve(str(slug or ""))
            if chosen is not None:
                return chosen.slug
    tags = {t.strip().casefold() for t in _PAREN.findall(name)}
    if tags & _NON_GAME_DAT_TAGS:
        return ""
    base = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", name).strip()
    candidates = [base]
    parts = [p.strip() for p in base.split(" - ") if p.strip()]
    if len(parts) > 1:
        candidates.append(" - ".join(parts[1:]))
        candidates.extend(parts[1:])
    for text in candidates:
        platform = resolve(text) if text else None
        if platform is not None:
            return platform.slug
    return ""


def flags_in(name: str) -> set[str]:
    """Which categories a DAT name declares.

    Read from the bracketed groups only. A game genuinely called "Beta Blocker"
    is not a beta, and matching the bare word anywhere in the name would drop
    it from every set the operator asked to exclude betas from.
    """
    words = set()
    for group in _PAREN.findall(name or ""):
        for part in re.split(r"[,\s]+", group.lower()):
            words.add(part.strip())
    flags = {flag for flag, terms in _FLAGS.items() if words & set(terms)}
    if _TRANSLATION_MARK.search(name or ""):
        flags.add("translation")
    return flags


def game_flags(game: Game) -> set[str]:
    """Categories declared by a DAT game name or any of its ROM filenames (#842)."""
    flags = flags_in(game.name)
    for rom in getattr(game, "roms", ()) or ():
        if rom.name:
            flags |= flags_in(rom.name)
    return flags


#: What to do with an English fan translation in a 1G1R set. The whole point
#: of the split from `hack`: a Japan-only game's translation is often the
#: only way to actually play it, so "exclude everything that is not the
#: published dump" is the wrong default for exactly this case.
#:
#:   exclude   -- translations are not in the set (the safe default)
#:   fill      -- when a title has NO dump in your preferred regions, use a
#:                translation instead of leaving it Japanese-only
#:   prefer    -- use a translation over the region winner whenever one exists
#:   keep_both -- like fill, but keep the original dump too; the translation
#:                is filed in the platform's Translations subfolder so RomM
#:                shows it as a variant rather than a second game
TRANSLATION_POLICIES = ("exclude", "fill", "prefer", "keep_both")

#: How the configured region list is applied in a 1G1R set.
#:
#:   prefer -- a preference order: the best matching region wins, but when no
#:             dump matches, the title is kept anyway rather than lost
#:             (the historical behaviour, and the default)
#:   strict -- an allowlist: when no dump matches a configured region, the
#:             title is omitted from the set entirely. The summary counts the
#:             omissions so "why did my set shrink" has an answer.
REGION_MODES = ("prefer", "strict")


@dataclass(frozen=True)
class Policy:
    """What the operator asked for."""

    regions: tuple[str, ...] = ("usa", "world", "europe", "japan")
    one_game_one_rom: bool = True
    #: Categories to leave out. Everything not listed is included.
    #: `translation` is here by default and lifted when the translation
    #: policy asks for it, so turning on "fill" does not also re-admit
    #: trainers and pirate carts.
    exclude: frozenset[str] = frozenset({"proto", "beta", "demo", "hack",
                                         "translation", "unlicensed"})
    #: Only count a file as present when a DAT verified it.
    verified_only: bool = False
    #: How translations are treated. See TRANSLATION_POLICIES.
    translation_policy: str = "exclude"
    #: Which fan-translation languages the policy accepts, normalised
    #: two-letter codes (see normalise_lang). The historical behaviour was
    #: English-only, so that stays the default.
    translation_langs: tuple[str, ...] = ("en",)
    #: How the region list is applied. See REGION_MODES.
    region_mode: str = "prefer"
    #: Ordered preferred game languages (normalised two-letter codes, e.g.
    #: `("fr", "en")`). Empty disables language filtering and preserves the
    #: historical region-only 1G1R behaviour.
    preferred_languages: tuple[str, ...] = ()

    @property
    def uses_translations(self) -> bool:
        return self.translation_policy in ("fill", "prefer", "keep_both")

    def wants(self, target: str | Game) -> tuple[bool, str]:
        """Whether this title belongs in the set, and why not if it does not."""
        got = (game_flags(target) if isinstance(target, Game) else flags_in(target)) & self.exclude
        # A translation the policy actively uses is not "excluded" -- the
        # planner decides per group whether to take it, below.
        if self.uses_translations:
            got = got - {"translation"}
        if got:
            return False, "excluded: " + ", ".join(sorted(got))
        return True, ""


@dataclass
class Title:
    """One row of the plan."""

    name: str
    parent: str
    status: str = MISSING
    #: Why this dump won its group, in the operator's words.
    chosen_because: str = ""
    #: (name, why it lost) for every other dump of the same game.
    discarded: list[tuple[str, str]] = field(default_factory=list)
    #: Present but outside the preferred regions -- worth surfacing, because
    #: "missing" and "only available in Japanese" are different problems.
    outside_preference: bool = False
    #: This row is an English fan translation. Acquisition files it in the
    #: platform's Translations subfolder under the keep_both policy.
    is_translation: bool = False


@dataclass
class Plan:
    """What a set would take, before anything is acquired."""

    dat: str = ""
    dat_version: str = ""
    policy: Policy = field(default_factory=Policy)
    titles: list[Title] = field(default_factory=list)
    #: Titles the policy excluded, kept as a count so the total still adds up.
    excluded: int = 0
    #: Titles omitted because no dump matched a configured region and the
    #: operator chose strict region mode. Reported separately from `excluded`
    #: because "excluded: proto/demo" and "omitted: wrong region" are
    #: different decisions with different fixes.
    region_omitted: int = 0
    #: Titles omitted because all wanted dumps had known languages outside
    #: `policy.preferred_languages` and no eligible translation existed.
    language_omitted: int = 0
    #: Representative titles whose language metadata is unknown when
    #: `policy.preferred_languages` is active. Surfaced separately without
    #: counting toward `expected` or `missing`.
    unknown_language_titles: list[Title] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {PRESENT_VERIFIED: 0, PRESENT_UNKNOWN: 0, PRESENT_BAD: 0,
               MISSING: 0}
        for title in self.titles:
            out[title.status] = out.get(title.status, 0) + 1
        out["expected"] = len(self.titles)
        out["excluded"] = self.excluded
        out["region_omitted"] = self.region_omitted
        out["language_omitted"] = self.language_omitted
        out["unknown_language"] = len(self.unknown_language_titles)
        out["have"] = out["expected"] - out[MISSING]
        return out

    def missing(self) -> list[Title]:
        return [t for t in self.titles if t.status == MISSING]


def _region_rank(name: str, order: tuple[str, ...]) -> int:
    from .dat import _regions_in
    found = _regions_in(name)
    return min((order.index(r) for r in found if r in order), default=len(order))


_ENGLISH_DEFAULT_REGIONS = frozenset({
    "usa", "world", "uk", "united kingdom", "australia", "aus",
    "canada", "new zealand", "ireland",
    # No-Intro leaves the language tag off when a dump has the one language
    # its region implies, and for Europe that is English: "ACME Animation
    # Factory (Europe)" is English. Without this an untagged Europe dump read
    # as "language unknown" and lost to the USA dump (Discord, Dec 2026).
    "europe",
})

#: The language No-Intro implies for an untagged single-language dump from
#: one of these regions, beside the English-default regions above.
_REGION_DEFAULT_LANGUAGES = {
    "germany": "de", "austria": "de", "france": "fr", "spain": "es",
    "italy": "it", "netherlands": "nl", "sweden": "sv", "norway": "no",
    "denmark": "da", "finland": "fi", "portugal": "pt", "brazil": "pt",
    "russia": "ru", "poland": "pl", "japan": "ja", "korea": "ko",
    "china": "zh", "taiwan": "zh", "hong kong": "zh",
}


def _effective_languages(game: Game, *, infer_from_region: bool = False) -> tuple[str, ...]:
    """Return known language codes for `game`.

    When a DAT carries no authoritative `<language>` metadata (e.g. standard
    No-Intro Logiqx DATs) and a title has no explicit `(En,Fr)` tag, treat
    untagged English-default regions (`USA`, `World`, `UK`, `Australia`,
    `Canada`, `New Zealand`, `Ireland`) as English per No-Intro conventions.
    """
    langs = game_languages(game)
    if langs or not infer_from_region:
        return langs
    from .dat import _regions_in
    found: list[str] = []
    for region in sorted(_regions_in(game.name)):
        code = "en" if region in _ENGLISH_DEFAULT_REGIONS else _REGION_DEFAULT_LANGUAGES.get(region)
        if code and code not in found:
            found.append(code)
    return tuple(found)


def _language_rank(game: Game, lang_order: tuple[str, ...], *, infer_from_region: bool = False) -> int:
    if not lang_order:
        return 0
    langs = _effective_languages(game, infer_from_region=infer_from_region)
    return min((lang_order.index(l) for l in langs if l in lang_order),
               default=len(lang_order))


def _is_variant(name: str) -> bool:
    return bool(re.search(r"[\(\[][^)\]]*\b(debug|promo)\b",
                          name, re.IGNORECASE))


def _game_translation_langs(game: Game) -> set[str]:
    langs = translation_langs_in(game.name)
    if langs:
        return langs
    if game.languages:
        return set(game.languages)
    return {"en"}


def _best_translation(members: list[Game], order: tuple[str, ...],
                      langs: tuple[str, ...] = ("en",),
                      pref_langs: tuple[str, ...] = ()) -> "Game | None":
    """The translation in a group most worth taking, or None.

    Only translations into one of the configured languages are candidates --
    the policy says which languages the operator reads, and a set that asked
    for T-De should not quietly take a T-En because it sorted first.

    When `pref_langs` is configured, translations are ranked by preferred
    language priority first, then region, then parent-over-clone, then name.
    """
    lang_order = tuple(normalise_lang(c) for c in pref_langs if str(c).strip())
    wanted = {normalise_lang(c) for c in langs}
    if lang_order:
        wanted = wanted & set(lang_order)
    if not wanted:
        return None
    translations = [g for g in members
                    if is_translation(g.name) and (_game_translation_langs(g) & wanted)]
    if not translations:
        return None

    def trans_key(g: Game) -> tuple[int, int, int, str]:
        if lang_order:
            t_langs = _game_translation_langs(g) & wanted
            l_rank = min((lang_order.index(l) for l in t_langs if l in lang_order),
                         default=len(lang_order))
        else:
            l_rank = 0
        return (l_rank, _region_rank(g.name, order), 0 if not g.cloneof else 1, g.name)

    return min(translations, key=trans_key)


#: Full language names for the plan's explanation strings. Anything not
#: listed is shown as its normalised code, upper-cased -- accurate beats
#: pretty, and inventing names for every ISO 639 code is how wrong labels
#: end up in a report.
_LANG_LABELS = {
    "en": "English", "de": "German", "fr": "French", "es": "Spanish",
    "it": "Italian", "pt": "Portuguese", "nl": "Dutch", "sv": "Swedish",
    "ru": "Russian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
    "pl": "Polish",
}


def _lang_label(name: str) -> str:
    """The display name for the first configured language a translation
    declares, for the plan's 'why' column."""
    langs = sorted(_langs_of(name))
    if not langs:
        return "Fan"
    return _LANG_LABELS.get(langs[0], langs[0].upper())


def explain(dat: Dat, winner: Game, group: list[Game],
            regions: tuple[str, ...],
            preferred_languages: tuple[str, ...] = (), *,
            infer_from_region: bool = False) -> tuple[str, list[tuple[str, str]]]:
    """Why `winner` won, and why each of the others did not.

    Phrased from the same inputs `one_game_one_rom` ranks on -- optional
    language priority, then region position, then parent-over-clone, then
    name -- so the explanation cannot drift from the decision.
    """
    order = tuple(r.lower() for r in regions)
    lang_order = tuple(normalise_lang(l) for l in preferred_languages
                       if str(l).strip())
    l_rank = _language_rank(winner, lang_order, infer_from_region=infer_from_region)
    rank = _region_rank(winner.name, order)
    parts: list[str] = []
    if lang_order and l_rank < len(lang_order):
        code = lang_order[l_rank]
        label = _LANG_LABELS.get(code, code.upper())
        parts.append(f"language {label} is {l_rank + 1} of "
                     f"{len(lang_order)} in your preference")
    if rank < len(order):
        parts.append(f"region {order[rank].upper()} is {rank + 1} of "
                     f"{len(order)} in your preference")
    else:
        parts.append("no dump matched your preferred regions, so the set "
                     "keeps this one rather than losing the game")
    because = "; ".join(parts)
    if not winner.cloneof:
        because += "; it is the parent dump"

    lost = []
    for other in group:
        if other.name == winner.name:
            continue
        other_l_rank = _language_rank(other, lang_order, infer_from_region=infer_from_region)
        other_rank = _region_rank(other.name, order)
        if lang_order and other_l_rank > l_rank:
            why = ("language not in your preference"
                   if other_l_rank >= len(lang_order)
                   else f"language ranks lower ({_LANG_LABELS.get(lang_order[other_l_rank], lang_order[other_l_rank].upper())})")
        elif other_rank > rank:
            why = (f"region ranks lower ({order[other_rank].upper()})"
                   if other_rank < len(order)
                   else "region not in your preference")
        elif (other_rank == rank and not _is_variant(winner.name)
              and _is_variant(other.name)):
            why = "same region rank; retail dump preferred over debug/promo"
        elif other_rank == rank and not winner.cloneof and other.cloneof:
            why = "clone of the chosen dump, same region rank"
        elif other_rank < rank:
            # Never call a better region "the same": say what the winner had.
            why = (f"region ranks higher ({order[other_rank].upper()}), but this set's "
                   "filters or language preference rule it out")
        else:
            why = "same region rank; the chosen name sorts first"
        lost.append((other.name, why))
    return because, lost


def _plan_language_group(
    dat: Dat,
    parent: str,
    members: list[Game],
    present: dict[str, str],
    policy: Policy,
    order: tuple[str, ...],
    pref_langs: tuple[str, ...],
    plan: Plan,
    *,
    infer_from_region: bool = False,
) -> None:
    """Resolve one 1G1R group when `policy.preferred_languages` is active."""
    strict = policy.region_mode == "strict"
    wanted_real = [g for g in members
                   if policy.wants(g)[0] and not is_translation(g.name)]
    trans_members = (
        [g for g in members if _region_rank(g.name, order) < len(order)]
        if strict else members
    )
    translation = (
        _best_translation(trans_members, order, policy.translation_langs,
                          pref_langs=pref_langs)
        if policy.uses_translations else None
    )
    if not wanted_real and translation is None:
        plan.excluded += 1
        return

    pref_set = set(pref_langs)
    eligible = [g for g in wanted_real if set(_effective_languages(g, infer_from_region=infer_from_region)) & pref_set]
    unknown = [g for g in wanted_real if not _effective_languages(g, infer_from_region=infer_from_region)]

    if eligible:
        pool = ([g for g in eligible if _region_rank(g.name, order) < len(order)]
                if strict else eligible)
        if not pool:
            if policy.uses_translations and translation is not None and _region_rank(translation.name, order) < len(order):
                plan.titles.append(Title(
                    name=translation.name, parent=parent,
                    status=present.get(translation.name, MISSING),
                    chosen_because=(
                        f"{_lang_label(translation.name)} translation "
                        "used because no dump exists in your preferred regions"),
                    outside_preference=False, is_translation=True))
                return
            plan.region_omitted += 1
            return
        winner = min(
            pool,
            key=lambda g: (
                _language_rank(g, pref_langs, infer_from_region=infer_from_region),
                _region_rank(g.name, order),
                int(_is_variant(g.name)),
                0 if not g.cloneof else 1,
                g.name,
            ),
        )
        winner_outside = _region_rank(winner.name, order) >= len(order)
        if policy.uses_translations and translation is not None:
            take_it = (policy.translation_policy == "prefer"
                       or winner_outside)
            if take_it and policy.translation_policy == "keep_both":
                if not (strict and winner_outside):
                    because, lost = explain(
                        dat, winner, members, policy.regions,
                        preferred_languages=pref_langs,
                        infer_from_region=infer_from_region)
                    plan.titles.append(Title(
                        name=winner.name, parent=parent,
                        status=present.get(winner.name, MISSING),
                        chosen_because=because, discarded=lost,
                        outside_preference=winner_outside))
                if strict and _region_rank(translation.name, order) >= len(order):
                    if winner_outside:
                        plan.region_omitted += 1
                    return
                plan.titles.append(Title(
                    name=translation.name, parent=parent,
                    status=present.get(translation.name, MISSING),
                    chosen_because=(
                        f"{_lang_label(translation.name)} translation, "
                        "kept as a variant"),
                    outside_preference=False, is_translation=True))
                return
            if take_it:
                if strict and _region_rank(translation.name, order) >= len(order):
                    plan.region_omitted += 1
                    return
                plan.titles.append(Title(
                    name=translation.name, parent=parent,
                    status=present.get(translation.name, MISSING),
                    chosen_because=(
                        f"{_lang_label(translation.name)} translation "
                        "used because no dump exists in your preferred "
                        "regions" if winner_outside
                        else f"{_lang_label(translation.name)} "
                             f"translation preferred over {winner.name}"),
                    outside_preference=False, is_translation=True))
                return

        if strict and winner_outside:
            plan.region_omitted += 1
            return
        because, lost = explain(
            dat, winner, members, policy.regions,
            preferred_languages=pref_langs,
                        infer_from_region=infer_from_region)
        plan.titles.append(Title(
            name=winner.name, parent=parent,
            status=present.get(winner.name, MISSING),
            chosen_because=because, discarded=lost,
            outside_preference=winner_outside))
        return

    if policy.uses_translations and translation is not None:
        if strict and _region_rank(translation.name, order) >= len(order):
            plan.region_omitted += 1
            return
        plan.titles.append(Title(
            name=translation.name, parent=parent,
            status=present.get(translation.name, MISSING),
            chosen_because=(
                f"{_lang_label(translation.name)} translation used because "
                "no dump exists in your preferred languages"),
            outside_preference=False, is_translation=True))
        return

    if unknown:
        rep = min(
            unknown,
            key=lambda g: (_region_rank(g.name, order),
                           int(_is_variant(g.name)),
                           0 if not g.cloneof else 1, g.name),
        )
        plan.unknown_language_titles.append(Title(
            name=rep.name, parent=parent,
            status=present.get(rep.name, MISSING),
            chosen_because=("unknown language metadata "
                            "(not counted in expected/missing)"),
            outside_preference=_region_rank(rep.name, order) >= len(order)))
        return

    plan.language_omitted += 1


def _use_owned_sibling(
    row: Title, members: list[Game], present: dict[str, str],
    policy: Policy, order: tuple[str, ...],
    pref_langs: tuple[str, ...] = (), *, infer_from_region: bool = False,
) -> None:
    """Let an owned revision of the winner satisfy a missing 1G1R row (#501).

    Only a sibling the policy wants and that ranks no worse by region counts,
    so owning the Europe dump never satisfies a USA row. A translation never
    stands in for an original, and with preferred languages set a sibling must
    be as eligible as the winner: an English row is not satisfied by an owned
    French-only clone, exactly as `_plan_language_group` would choose.
    """
    if row.status != MISSING or row.is_translation:
        return
    ranks = {PRESENT_VERIFIED: 0, PRESENT_UNKNOWN: 1, PRESENT_BAD: 2}
    best = _region_rank(row.name, order)
    pref_set = set(pref_langs)
    winner = next((g for g in members if g.name == row.name), None)

    def langs(game: Game) -> set[str]:
        """The languages the planner would read for `game`."""
        return set(_effective_languages(game, infer_from_region=infer_from_region))

    winner_eligible = bool(pref_set and winner is not None and langs(winner) & pref_set)

    def language_ok(game: Game) -> bool:
        """Whether `game` is as eligible by language as the winner."""
        if not pref_set:
            return True
        found = langs(game)
        if winner_eligible:
            return bool(found & pref_set)
        return bool(found & pref_set) or not found

    owned = [(ranks[present[g.name]], g.name) for g in members
             if g.name != row.name and present.get(g.name) in ranks
             and not is_translation(g.name)
             and policy.wants(g)[0]
             and _region_rank(g.name, order) <= best
             and language_ok(g)]
    if not owned:
        return
    _, name = min(owned)
    row.discarded = [(n, why) for n, why in row.discarded if n != name]
    row.discarded.append((row.name, f"owned dump of this game is {name}"))
    row.name = name
    row.status = present[name]
    row.outside_preference = _region_rank(name, order) >= len(order)
    row.chosen_because += f"; owned: {name}"


def build_plan(dat: Dat, present: dict[str, str], policy: Policy) -> Plan:
    """Compare a DAT against what is on the shelf.

    `present` maps a DAT game name to one of the PRESENT_* verdicts. The caller
    owns that mapping because only it knows whether a library is a folder it
    can hash or a server it can only ask.
    """
    plan = Plan(dat=dat.name, dat_version=dat.version, policy=policy)

    groups: dict[str, list[Game]] = {}
    for game in dat.games.values():
        groups.setdefault(dat.group_key(game.name), []).append(game)

    pref_langs = tuple(dict.fromkeys(
        normalise_lang(c) for c in policy.preferred_languages if str(c).strip()
    ))
    chosen: dict[str, Game] = (
        dat.one_game_one_rom(list(policy.regions), languages=list(pref_langs))
        if (policy.one_game_one_rom and not pref_langs) else {}
    )
    order = tuple(r.lower() for r in policy.regions)
    infer_from_region = not any(g.languages for g in dat.games.values())

    for parent, members in sorted(groups.items()):
        if policy.one_game_one_rom and pref_langs:
            _plan_language_group(
                dat, parent, members, present, policy, order, pref_langs, plan,
                infer_from_region=infer_from_region)
            continue
        if policy.one_game_one_rom:
            winner = next((g for g in members if g.name in chosen), None)
            if winner is None:
                continue
            wanted, _ = policy.wants(winner)
            if not wanted:
                # The chosen dump is excluded, but a sibling may not be -- a
                # set that excludes prototypes should still contain the game
                # when a real release exists.
                alternatives = [g for g in members if policy.wants(g)[0]]
                if not alternatives:
                    plan.excluded += 1
                    continue
                winner = min(alternatives,
                             key=lambda g: (_region_rank(g.name, order),
                                            0 if not g.cloneof else 1, g.name))

            # Translation policy. A group may hold a fan translation of a
            # title whose only real dump is in a language the operator does
            # not read; whether to reach for it -- into which languages --
            # and whether to keep the original alongside is the operator's
            # call, not a guess.
            winner_outside = _region_rank(winner.name, order) >= len(order)
            translation = _best_translation(members, order,
                                            policy.translation_langs)
            strict = policy.region_mode == "strict"
            if policy.uses_translations and translation is not None:
                take_it = (policy.translation_policy == "prefer"
                           or winner_outside)  # fill / keep_both: gap only
                if take_it and policy.translation_policy == "keep_both":
                    # Both: the original winner stays, and the translation is
                    # a second row filed under Translations/. In strict mode
                    # the original only stays if it is inside the allowed
                    # regions -- strict means strict, variants included.
                    if not (strict and winner_outside):
                        because, lost = explain(dat, winner, members,
                                                policy.regions)
                        plan.titles.append(Title(
                            name=winner.name, parent=parent,
                            status=present.get(winner.name, MISSING),
                            chosen_because=because, discarded=lost,
                            outside_preference=winner_outside))
                    if strict and _region_rank(translation.name, order) \
                            >= len(order):
                        # Neither half of the group is inside the allowlist.
                        if strict and winner_outside:
                            plan.region_omitted += 1
                        continue
                    plan.titles.append(Title(
                        name=translation.name, parent=parent,
                        status=present.get(translation.name, MISSING),
                        chosen_because=(
                            f"{_lang_label(translation.name)} translation, "
                            "kept as a variant"),
                        outside_preference=False, is_translation=True))
                    continue
                if take_it:
                    # fill / prefer: the translation replaces the winner.
                    if strict and _region_rank(translation.name, order) \
                            >= len(order):
                        plan.region_omitted += 1
                        continue
                    plan.titles.append(Title(
                        name=translation.name, parent=parent,
                        status=present.get(translation.name, MISSING),
                        chosen_because=(
                            f"{_lang_label(translation.name)} translation "
                            "used because no dump exists in your preferred "
                            "regions" if winner_outside
                            else f"{_lang_label(translation.name)} "
                                 f"translation preferred over {winner.name}"),
                        outside_preference=False, is_translation=True))
                    continue

            if strict and winner_outside:
                # Strict region mode: the configured regions are an allowlist,
                # not a preference. Losing the title is the operator's explicit
                # choice, so it is counted rather than silently kept.
                plan.region_omitted += 1
                continue

            because, lost = explain(dat, winner, members, policy.regions)
            plan.titles.append(Title(
                name=winner.name, parent=parent,
                status=present.get(winner.name, MISSING),
                chosen_because=because, discarded=lost,
                outside_preference=winner_outside,
            ))
        else:
            for game in sorted(members, key=lambda g: g.name):
                wanted, why = policy.wants(game)
                if not wanted:
                    plan.excluded += 1
                    continue
                if pref_langs:
                    if is_translation(game.name):
                        t_wanted = {normalise_lang(c) for c in policy.translation_langs}
                        if not (_langs_of(game.name) & t_wanted):
                            plan.language_omitted += 1
                            continue
                    else:
                        g_langs = game_languages(game)
                        if not g_langs:
                            plan.unknown_language_titles.append(Title(
                                name=game.name, parent=parent,
                                status=present.get(game.name, MISSING),
                                chosen_because=("unknown language metadata "
                                                "(not counted in expected/missing)"),
                                outside_preference=_region_rank(game.name, order) >= len(order)))
                            continue
                        if not (set(g_langs) & set(pref_langs)):
                            plan.language_omitted += 1
                            continue
                outside = _region_rank(game.name, order) >= len(order)
                if policy.region_mode == "strict" and outside:
                    plan.region_omitted += 1
                    continue
                plan.titles.append(Title(
                    name=game.name, parent=parent,
                    status=present.get(game.name, MISSING),
                    chosen_because="every dump kept (1G1R off)",
                    outside_preference=outside,
                ))
    if policy.one_game_one_rom:
        for row in plan.titles:
            _use_owned_sibling(row, groups[row.parent], present, policy, order,
                               pref_langs, infer_from_region=infer_from_region)
    return plan


# ------------------------------------------------------------- acquisition --
#
# A 3,000-title set is not one operation. It is 3,000 of them, most of which
# will succeed, some of which will not, and all of which have to survive the
# service being restarted halfway through. So the batch is state in the store
# rather than a loop holding everything in memory: what was asked for, what has
# been done, and what failed and why.

BATCH_PENDING = "pending"
BATCH_RUNNING = "running"
BATCH_PAUSED = "paused"
BATCH_DONE = "done"


@dataclass
class Batch:
    """A set acquisition, resumable."""

    id: str = ""
    platform: str = ""
    dat: str = ""
    status: str = BATCH_PENDING
    #: Titles still to request, in order.
    queue: list[str] = field(default_factory=list)
    done: list[str] = field(default_factory=list)
    #: name -> why it failed. Kept so a retry can target only these.
    failed: dict[str, str] = field(default_factory=dict)
    #: Requests to make per pass. Indexers and download clients are shared with
    #: whatever else the operator runs, and a set is not more important than
    #: their other traffic.
    per_pass: int = 5
    #: Why the last pass requested nothing, when it waited (a full queue).
    #: Shown on the set so a paused-looking set is never a silent backlog.
    waiting: str = ""

    def progress(self) -> dict:
        total = len(self.queue) + len(self.done) + len(self.failed)
        return {
            "id": self.id, "platform": self.platform, "dat": self.dat,
            "status": self.status, "total": total,
            "done": len(self.done), "failed": len(self.failed),
            "remaining": len(self.queue),
            "percent": round(100 * (len(self.done) + len(self.failed))
                             / total, 1) if total else 0.0,
            "waiting": self.waiting,
        }

    def take(self, count: int | None = None) -> list[str]:
        """The next slice to work on, removed from the queue."""
        size = count if count is not None else self.per_pass
        slice_, self.queue = self.queue[:size], self.queue[size:]
        return slice_

    def record(self, name: str, ok: bool, reason: str = "") -> None:
        if ok:
            self.done.append(name)
            self.failed.pop(name, None)
        else:
            self.failed[name] = reason or "no release found"
        if not self.queue:
            self.status = BATCH_DONE

    def retry_failed(self) -> int:
        """Put the failures back in the queue. Returns how many."""
        names = list(self.failed)
        self.queue.extend(names)
        self.failed.clear()
        if names:
            self.status = BATCH_PENDING
        return len(names)

    def to_dict(self) -> dict:
        return {"id": self.id, "platform": self.platform, "dat": self.dat,
                "status": self.status, "queue": list(self.queue),
                "done": list(self.done), "failed": dict(self.failed),
                "per_pass": self.per_pass, "waiting": self.waiting}

    @classmethod
    def from_dict(cls, raw: dict) -> "Batch":
        return cls(
            id=str(raw.get("id") or ""),
            platform=str(raw.get("platform") or ""),
            dat=str(raw.get("dat") or ""),
            status=str(raw.get("status") or BATCH_PENDING),
            queue=list(raw.get("queue") or []),
            done=list(raw.get("done") or []),
            failed=dict(raw.get("failed") or {}),
            per_pass=int(raw.get("per_pass") or 5),
            waiting=str(raw.get("waiting") or ""),
        )
