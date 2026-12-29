"""Repair cases: library files RetroAchievements does not support, and the releases that would fix them.

Cases come from ROMarr's own check of the library and from a RAChecker handoff
(version 1 JSON). A handoff file is matched to ROMarr's library by its
RetroAchievements hash, never by path. A case's state is derived from what the
library holds and which replacements are on Wanted; nothing here is stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Container, Iterable, Mapping

#: How many handoff items and candidates per item are read; the rest is ignored.
MAX_ITEMS = 5000
MAX_CANDIDATES = 64

#: A case's states, in the order a repair moves through them.
STATES = ("open", "requested", "both-present", "confirmed", "missing")

_TEXT_LIMIT = 300
_PATH_LIMIT = 4096
_HASH = re.compile("[0-9a-f]{32}")
_HANDOFF_ENGLISH = {"explicit": "explicit", "inferred": "region"}
_SCAN_ENGLISH = ("explicit", "region")
_RANK = {"": 0, "region": 1, "explicit": 2}


@dataclass(frozen=True)
class Candidate:
    """A supported release that would replace the file."""

    name: str
    hash: str
    #: As `retroachievements.rank_releases` reads it: "explicit", "region", or "".
    english: str = ""
    patch_url: str = ""
    patch_base_hash: str = ""


@dataclass(frozen=True)
class Case:
    """One library file to repair."""

    platform: str
    game_id: int
    title: str
    current_hash: str
    #: The file in ROMarr's library, or "" when ROMarr's library has no file with this hash.
    current_file: str
    current_name: str
    candidates: tuple[Candidate, ...]
    #: Where the case came from: a sorted subset of ("handoff", "romarr").
    sources: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.current_hash}"

    def to_dict(self) -> dict:
        """Plain JSON-ready data for the case."""
        return {
            "key": self.key,
            "platform": self.platform,
            "game_id": self.game_id,
            "title": self.title,
            "current_hash": self.current_hash,
            "current_file": self.current_file,
            "current_name": self.current_name,
            "candidates": [
                {"name": c.name, "hash": c.hash, "english": c.english,
                 "patch_url": c.patch_url, "patch_base_hash": c.patch_base_hash}
                for c in self.candidates
            ],
            "sources": list(self.sources),
        }


def _hash(value: object) -> str:
    """A 32-character hash, lowercased, or '' when it is not one."""
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if _HASH.fullmatch(text) else ""


def _text(value: object, limit: int = _TEXT_LIMIT) -> str:
    """Trimmed, capped text, or '' when the value is not a non-empty string."""
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def _patch(value: object) -> str:
    """An https link, kept as given; anything else is dropped."""
    return value if isinstance(value, str) and value.startswith("https://") else ""


def _is_id(value: object) -> bool:
    """Whether the value is a positive integer id (not a bool)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _basename(path: str) -> str:
    """The last part of a path, whichever separator it uses."""
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _stem(name: str) -> str:
    """A file name without its extension."""
    base, dot, _ = name.rpartition(".")
    return base if dot and base else name


def _candidates(raw: list, convert) -> tuple[Candidate, ...]:
    """Converted candidates from the first MAX_CANDIDATES entries, one per hash."""
    out: dict[str, Candidate] = {}
    for item in raw[:MAX_CANDIDATES]:
        candidate = convert(item)
        if candidate is not None:
            out.setdefault(candidate.hash, candidate)
    return tuple(out.values())


def _scan_candidate(release: object) -> Candidate | None:
    """A release from ROMarr's own check, or None when it is malformed."""
    if not isinstance(release, Mapping):
        return None
    name = _text(release.get("name"))
    digest = _hash(release.get("hash"))
    if not name or not digest:
        return None
    english = release.get("english")
    return Candidate(
        name, digest,
        english if isinstance(english, str) and english in _SCAN_ENGLISH else "",
        _patch(release.get("patch_url")),
        _hash(release.get("patch_base_hash")),
    )


def _handoff_candidate(raw: object) -> Candidate | None:
    """A handoff candidate, or None when it is malformed."""
    if not isinstance(raw, Mapping):
        return None
    name = _text(raw.get("name"))
    digest = _hash(raw.get("expected_hash"))
    if not name or not digest:
        return None
    # `english` is the evidence enum; `english_detail` is prose for people.
    evidence = raw.get("english")
    english = _HANDOFF_ENGLISH.get(evidence, "") if isinstance(evidence, str) else ""
    return Candidate(name, digest, english, _patch(raw.get("patch_url")),
                     _hash(raw.get("patch_base_hash")))


def _handoff_case(item: object, library: Mapping) -> Case | None:
    """One handoff item as a case, or None when it is malformed."""
    if not isinstance(item, Mapping):
        return None
    platform = _text(item.get("platform"))
    game_id = item.get("game_id")
    source = item.get("current_file")
    if not platform or not _is_id(game_id) or not isinstance(source, Mapping):
        return None
    path = _text(source.get("path"), _PATH_LIMIT)
    digest = _hash(source.get("hash"))
    raw = item.get("candidates")
    if (not path or not digest or not isinstance(source.get("archive_member"), str)
            or not isinstance(raw, list)):
        return None
    candidates = _candidates(raw, _handoff_candidate)
    if not candidates:
        return None
    found = library.get((platform, digest))
    if found:
        current_file, current_name = found[0], found[1]
    else:
        current_file, current_name = "", _basename(path)
    return Case(platform, game_id, _stem(current_name), digest, current_file,
                current_name, candidates, ("handoff",))


def cases_from_scan(entries: Iterable[Mapping[str, object]]) -> list[Case]:
    """Cases for the unsupported files ROMarr's own check found a supported release for."""
    cases: list[Case] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or entry.get("supported") is not False:
            continue
        platform = _text(entry.get("platform"))
        digest = _hash(entry.get("hash"))
        path = _text(entry.get("path"), _PATH_LIMIT)
        releases = entry.get("releases")
        if (not platform or not digest or not path or not _is_id(entry.get("game_id"))
                or not isinstance(releases, list)):
            continue
        candidates = _candidates(releases, _scan_candidate)
        if not candidates:
            continue
        cases.append(Case(platform, entry["game_id"], _text(entry.get("title")), digest,
                          path, _text(entry.get("name")) or _basename(path),
                          candidates, ("romarr",)))
    return cases


def cases_from_handoff(data: object, library: Mapping[tuple[str, str], tuple[str, str]]) -> tuple[list[Case], int]:
    """Cases from a version 1 handoff, and how many items were skipped as malformed.

    `library` maps (platform, RetroAchievements hash) to (path, file name) for
    ROMarr's library files. Raises ValueError for anything but a version 1 handoff.
    """
    if (not isinstance(data, Mapping) or type(data.get("schema_version")) is not int
            or data.get("schema_version") != 1):
        raise ValueError("a RAChecker handoff must be version 1 JSON")
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError("a RAChecker handoff needs a list of items")
    cases: list[Case] = []
    skipped = 0
    for item in items[:MAX_ITEMS]:
        case = _handoff_case(item, library)
        if case is None:
            skipped += 1
        else:
            cases.append(case)
    return cases, skipped


def _merge_candidate(first: Candidate, second: Candidate) -> Candidate:
    """One release seen twice: the stronger English evidence, and gaps filled."""
    english = first.english if _RANK.get(first.english, 0) >= _RANK.get(second.english, 0) else second.english
    return Candidate(first.name or second.name, first.hash, english,
                     first.patch_url or second.patch_url,
                     first.patch_base_hash or second.patch_base_hash)


def _merge_candidates(first: Iterable[Candidate], second: Iterable[Candidate]) -> tuple[Candidate, ...]:
    """Candidates in first-seen order, one per hash."""
    by_hash: dict[str, Candidate] = {}
    for candidate in (*first, *second):
        if candidate.hash in by_hash:
            by_hash[candidate.hash] = _merge_candidate(by_hash[candidate.hash], candidate)
        else:
            by_hash[candidate.hash] = candidate
    return tuple(by_hash.values())


def _combine(first: Case, second: Case) -> Case:
    """Two cases for one file: the first non-empty value of each field wins."""
    return Case(
        first.platform,
        first.game_id or second.game_id,
        first.title or second.title,
        first.current_hash,
        first.current_file or second.current_file,
        first.current_name or second.current_name,
        _merge_candidates(first.candidates, second.candidates),
        tuple(sorted(set(first.sources) | set(second.sources))),
    )


def merge_cases(*groups: Iterable[Case]) -> list[Case]:
    """One case per platform and hash, keeping first-seen order."""
    order: list[tuple[str, str]] = []
    merged: dict[tuple[str, str], Case] = {}
    for group in groups:
        for case in group:
            key = (case.platform, case.current_hash)
            if key in merged:
                merged[key] = _combine(merged[key], case)
            else:
                merged[key] = case
                order.append(key)
    return [merged[key] for key in order]


def case_state(case: Case, *, library_hashes: Container[str], requested: Container[str]) -> str:
    """Where the repair stands, from the library's hashes on the case's platform and
    the files Wanted replacement requests point at."""
    supported = any(c.hash in library_hashes for c in case.candidates)
    if case.current_hash in library_hashes:
        if supported:
            return "both-present"
        if case.current_file and case.current_file in requested:
            return "requested"
        return "open"
    return "confirmed" if supported else "missing"


def patch_bases(case: Case, candidate: Candidate) -> tuple[Candidate, ...]:
    """The clean releases a patched candidate may be built from, or () for an unpatched one.

    The base the handoff names when it names one; otherwise every unpatched
    release of the case, since the patch's output hash decides which base works.
    """
    if not candidate.patch_url:
        return ()
    if candidate.patch_base_hash:
        named = tuple(c for c in case.candidates if c.hash == candidate.patch_base_hash)
        return named or (Candidate("", candidate.patch_base_hash),)
    return tuple(c for c in case.candidates if not c.patch_url and c.hash != candidate.hash)


def bases_for(case: Case, digest: str) -> tuple[Candidate, ...]:
    """The clean releases the case's candidate with this hash may be built from."""
    candidate = next((c for c in case.candidates if c.hash == digest), None)
    return patch_bases(case, candidate) if candidate is not None else ()
