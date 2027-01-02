"""Repair cases: library files RetroAchievements does not support, and the releases that would fix them.

Cases come from ROMarr's own check of the library and from a RAChecker handoff
(version 1 JSON). A handoff file is matched to ROMarr's library by its
RetroAchievements hash, never by path. A case's state is derived from what the
library holds and which replacements are on Wanted; nothing here is stored.
"""

from __future__ import annotations

import hashlib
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
    #: A multi-disc set's discs in order, as (release name, hash); () for one release.
    #: `hash` is then disc 1's, which identifies the set among the game's releases.
    discs: tuple[tuple[str, str], ...] = ()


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
    #: A multi-disc game's discs in order, as (file name, hash); () for one file.
    #: `current_file` is then the game's folder and `current_hash` disc 1's hash.
    discs: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> str:
        """The case's name on the page and in the API: its platform and `identity`.

        A set's every disc counts, as a short digest after disc 1's hash, so
        two folders sharing disc 1 are two cases and a long set stays short.
        """
        if not self.discs:
            return f"{self.platform}:{self.current_hash}"
        whole = hashlib.blake2b(identity(self).encode(), digest_size=8).hexdigest()
        return f"{self.platform}:{self.current_hash}+{whole}"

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
                 "patch_url": c.patch_url, "patch_base_hash": c.patch_base_hash,
                 **({"discs": _disc_rows(c.discs)} if c.discs else {})}
                for c in self.candidates
            ],
            "sources": list(self.sources),
            **({"discs": _disc_rows(self.discs)} if self.discs else {}),
        }


def _disc_rows(discs: tuple[tuple[str, str], ...]) -> list[dict]:
    return [{"disc": n, "name": name, "hash": digest} for n, (name, digest) in enumerate(discs, 1)]


def _discs(raw: object) -> tuple[tuple[str, str], ...] | None:
    """A set's discs, from rows with a name and a hash, in order; () for none, None when malformed."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_CANDIDATES:
        return None
    out = []
    for row in raw:
        name = _text(row.get("name")) if isinstance(row, Mapping) else ""
        digest = _hash(row.get("hash")) if isinstance(row, Mapping) else ""
        if not name or not digest:
            return None
        out.append((name, digest))
    return tuple(out) if len(out) >= 2 else None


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
    discs = _discs(release.get("discs"))
    if discs is None or (discs and discs[0][1] != digest):
        return None
    return Candidate(
        name, digest,
        english if isinstance(english, str) and english in _SCAN_ENGLISH else "",
        "" if discs else _patch(release.get("patch_url")),
        "" if discs else _hash(release.get("patch_base_hash")),
        discs,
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
        discs = _discs(entry.get("discs"))
        if discs is None or (discs and discs[0][1] != digest):
            continue
        candidates = _candidates(releases, _scan_candidate)
        if discs:
            # A set is replaced only by a whole set.
            candidates = tuple(c for c in candidates if c.discs)
        if not candidates:
            continue
        cases.append(Case(platform, entry["game_id"], _text(entry.get("title")), digest,
                          path, _text(entry.get("name")) or _basename(path),
                          candidates, ("romarr",), discs))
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
                     first.patch_base_hash or second.patch_base_hash,
                     first.discs or second.discs)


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
        first.discs or second.discs,
    )


def merge_cases(*groups: Iterable[Case]) -> list[Case]:
    """One case per platform and `identity`, keeping first-seen order.

    Two sets sharing disc 1 stay two cases. A single file's case naming a
    set's disc 1, as a handoff may, joins the first set seen with it.
    """
    order: list[tuple[str, str]] = []
    merged: dict[tuple[str, str], Case] = {}
    first_discs: dict[tuple[str, str], tuple[str, str]] = {}
    for group in groups:
        for case in group:
            key = (case.platform, identity(case))
            if case.discs:
                first_discs.setdefault((case.platform, case.current_hash), key)
            elif key not in merged:
                key = first_discs.get(key, key)
            if key in merged:
                merged[key] = _combine(merged[key], case)
            else:
                merged[key] = case
                order.append(key)
    return [merged[key] for key in order]


def identity(item: Case | Candidate) -> str:
    """What the library knows a file or release by: its hash, or a set's disc hashes in order.

    A set's `hash` is only disc 1's; two sets sharing it are not the same set.
    """
    if item.discs:
        return "+".join(digest for _, digest in item.discs)
    return item.hash if isinstance(item, Candidate) else item.current_hash


def case_state(case: Case, *, library_hashes: Container[str], requested: Container[str],
               supported_games: Container[int] = ()) -> str:
    """Where the repair stands, from the library's identities on the case's platform
    (see `identity`) and the files Wanted replacement requests point at.

    `supported_games` are the RetroAchievements games a single file on the
    platform is a supported release of. Once the old file is gone, any of them
    repairs a single-file case, not only its own candidates: a handoff lists the
    releases RAChecker knew, and a repair may bring in one it did not, such as a
    patched translation. A disc set is repaired only by a whole supported set.
    """
    # A set is replaced only by a whole set: a loose disc a handoff named beside it counts for nothing.
    candidates = [c for c in case.candidates if c.discs] if case.discs else case.candidates
    supported = any(identity(c) in library_hashes for c in candidates)
    if identity(case) in library_hashes:
        if supported:
            return "both-present"
        if case.current_file and case.current_file in requested:
            return "requested"
        return "open"
    if not supported and not case.discs and case.game_id in supported_games:
        supported = True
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



#: The steps of a repair, in order, as the repairs page shows them.
STAGES = ("request", "find", "download", "verify", "replace")
_LABELS = {"request": "Request", "find": "Find", "download": "Download",
           "verify": "Verify", "replace": "Replace"}
#: What each step does, shown with it before it has happened.
_PURPOSE = {
    "request": "Choose a release and select Repair With This Release.",
    "find": "ROMarr searches your indexers and sources for the release, "
            "or for the clean base a patched release is built from.",
    "download": "The download client fetches what the search found.",
    "verify": "The file must have the release's exact RetroAchievements hash, "
              "or it is refused.",
    "replace": "The verified file goes into the library, the old file is deleted, "
               "and the library is rescanned.",
}
_PATCH_PURPOSE = ("The clean base is patched with the patch RetroAchievements lists, and the "
                  "output must have the release's exact hash, or it is refused.")
#: A step behind the repair that recorded nothing of its own.
_PASSED = {"request": ("Approved", "Approved on the repairs page."),
           "find": ("Found", "The search found a release."),
           "download": ("Downloaded", "The download finished."),
           "verify": ("Checked", "The file had the release's exact hash."),
           "replace": ("Replaced", "The old file was replaced.")}
#: A step's status: not reached, running, finished, stopped, needing a look
#: (a retry under way, or a choice to make), or not needed on this route.
STATUSES = ("pending", "active", "done", "failed", "warn", "skipped")

#: A set that could not be filed: nothing new is in the library, and its discs stay held.
_UNFILED = "set was not filed"
# Which step a failure belongs to, read from its History text. The first
# group with a matching phrase wins; the step after the last finished one
# takes anything unrecognised.
_FAILURE_STEPS = (
    ("replace", ("was not retired", "old file was kept", "could not be retired", "could not delete",
                 _UNFILED, "old folder was kept")),
    ("verify", ("retroachievements", "patch", "already in the library", "clean base",
                "crc32", "criteria", "hash")),
    ("find", ("no usable release", "nothing matched", "search")),
    ("download", ("download", "could not preview import", "zip", "archive", "http",
                  "stalled", "timed out")),
)
#: Failures ROMarr recovers from by itself: the download is fetched again.
_RETRYING = ("fetching it again",)
#: Failures that keep the download, for Queue's Retry once the cause is fixed.
_KEPT = ("kept for a retry",)
#: What to do next when a step stops, or needs a look.
_ON_WANTED = "While the request is on Wanted, ROMarr searches again on its schedule."
_HINTS = {
    "find": "Show Releases lists what your sources return for this game. " + _ON_WANTED,
    "download": "Activity → Queue shows the download and its client's error.",
    "verify": "Only a file with the release's exact hash is filed. Another release, "
              "or Show Releases, may find one that fits.",
    "replace": "The new file is in the library and the old one was kept. "
               "Activity → History has the details.",
}
_RETRY_HINT = "Nothing to do: ROMarr tries again by itself."
_UNFILED_HINT = ("Nothing was filed: the old folder was kept and the discs stay held. Once the cause "
                 "is fixed, select Repair With This Release to file them.")
_KEPT_HINT = ("The download is kept, but not imported again by itself: once the cause is fixed, "
              "Activity → Queue → Retry imports it.")
_FILE = re.compile(r"(/[^\n]+?\.[A-Za-z0-9]{2,4})(?=\s|;|$)")
class _SetRequest:
    """Reads "replacement for OLD with the N-disc set TITLE; required RetroAchievements hashes".

    The old folder and the set's title are free text, so they are found by
    position rather than by a pattern that could backtrack over them. `search`
    answers like a pattern's: None, or the groups indexed from 1.
    """

    _START, _SET, _DISCS, _END = ("replacement for ", " with the ", "-disc set ",
                                  "; required retroachievements hashes")

    #: Lowers only ASCII letters, so every offset in the result still addresses `text`
    #: (`"İ".lower()` is two characters).
    _FOLD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")

    def search(self, text: str):
        lower = text.translate(self._FOLD)
        end = lower.find(self._END)
        if not lower.startswith(self._START) or end < 0:
            return None
        at = lower.find(self._SET, len(self._START) + 1, end)
        while at >= 0:
            middle = at + len(self._SET)
            count, discs, title = lower[middle:end].partition(self._DISCS)
            if discs and title and count.isascii() and count.isdigit():
                return (text, text[len(self._START):at], text[middle:middle + len(count)],
                        text[end - len(title):end])
            at = lower.find(self._SET, at + 1, end)
        return None


# History's wording, and the page's, for what happened at each step.
_PLAIN = (
    (_SetRequest(),
     lambda m: (f"Requested {m[3]} to replace {_basename(m[1])}. Each of its {m[2]} discs must have "
                "its own RetroAchievements hash, and the set is filed only once every disc has arrived.")),
    (re.compile(r"^replacement for (.+?); required RetroAchievements hashes: ([0-9a-f, ]+)", re.I),
     lambda m: (f"Requested a replacement for {_basename(m[1])}. Only a file with the "
                f"RetroAchievements hash {m[2].strip(' ,')} is accepted.")),
    (re.compile(r"^no usable release among (\d+) result\(s\)(?:; (\d+) (?:is|are) on the blocklist)?", re.I),
     lambda m: ("The search returned no results." if m[1] == "0" else
                f"The search returned {m[1]} result(s), but none is a release this repair can use"
                + (f"; {m[2]} of them on the blocklist." if m[2] else "."))),
    (re.compile(r"already in the library \((.+)\)", re.I),
     lambda m: ("The download is a copy of a file the library already has "
                f"({_basename(m[1])}), so it was refused.")),
    (re.compile(r"RetroAchievements hash ([0-9a-f]{32}) is not one this request requires", re.I),
     lambda m: f"The file's RetroAchievements hash, {m[1]}, is not the release's, so it was refused."),
    (re.compile(r"RetroAchievements hash ([0-9a-f]{32}) is not a supported release", re.I),
     lambda m: f"The file's RetroAchievements hash, {m[1]}, is not one RetroAchievements supports, so it was refused."),
    (re.compile(r"^the download arrived damaged \((.+?)\); fetching it again(?: \((.+?)\))?", re.I),
     lambda m: (f"The download arrived damaged ({m[1]}). ROMarr is fetching it again"
                + (f" ({m[2]})." if m[2] else "."))),
    (re.compile(r"^could not preview import: (.+)", re.I),
     lambda m: f"The download could not be opened: {m[1].rstrip('.')}."),
    (re.compile(r"^(.+?) patched with (.+?) from ", re.I),
     lambda m: (f"{m[1][0].upper() + m[1][1:]} was patched with {m[2]}, from RetroAchievements' "
                "patch list. The output has the release's exact hash.")),
    (re.compile(r"^removed RomM's entry for ", re.I),
     lambda m: "RomM's entry for the old file was removed."),
    (re.compile(r"^(/.+?)/ filed with (\d+) discs", re.I),
     lambda m: (f"Filed {_basename(m[1])} with its {m[2]} discs and a playlist. Every disc has "
                "the release's RetroAchievements hash.")),
    (re.compile(r"^(/.+?) replaced by (/.+?)\.?$", re.I),
     lambda m: f"Deleted {_basename(m[1])}. The library now has {_basename(m[2])}."),
)


def _sentence(text: str) -> str:
    """History text as a sentence: no internal prefix, capitalised, with a full stop."""
    text = text.strip()
    prefix = "copy/extraction or publication failed: "
    if text.lower().startswith(prefix):
        text = text[len(prefix):].strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?)" else text + "."


def _plain(kind: str, detail: str) -> str:
    """What a History event says, in the page's words."""
    text = _sentence(detail)
    for pattern, say in _PLAIN:
        found = pattern.search(text)
        if found:
            return say(found)
    if kind == "imported":
        found = _FILE.search(detail)
        return (f"Filed {_basename(found[1])}. Its RetroAchievements hash is the release's."
                if found else "Filed the file. Its RetroAchievements hash is the release's.")
    return text


def _failure_step(detail: str, reached: str) -> str:
    """The step a failure's text belongs to, or `reached` when the text says nothing known."""
    low = detail.lower()
    for step, phrases in _FAILURE_STEPS:
        if any(p in low for p in phrases):
            return step
    return reached


def progress(events: Iterable[Mapping[str, object]], *, state: str, patched: bool = False) -> dict:
    """A repair's steps and where it stopped, read from its case's History.

    `events` are the case's History, newest first, as `ROMarr._repair_history`
    gives them. Only the newest attempt counts: the events since the last
    Wanted request, or all of them when none was recorded (a repair that
    patched a file already in the library, or a staged import).

    Each step has a status from STATUSES, a short `summary`, a plain `detail`,
    and `raw`, the History text it came from. The result's `outcome` names
    the step that stopped or needs a look, in plain words, with what to do
    next; it is None while nothing is wrong. `current` is the step to show
    first: the one that stopped, needs a look, or is running.
    """
    rows = [e for e in events if isinstance(e, Mapping)][::-1]
    starts = [i for i, e in enumerate(rows) if e.get("kind") == "wanted"]
    if starts:
        rows = rows[starts[-1]:]
    elif not any(e.get("kind") in ("patched", "replaced") for e in rows):
        # No request and no repair: an ordinary download or import of this
        # game (before compatibility was on, say) proves nothing about a repair.
        rows = []
    # Patch mode is the attempt's own; `patched` only labels a case nothing has been asked of.
    patched = patched and not rows
    steps = {s: {"id": s, "label": _LABELS[s], "status": "pending", "summary": "",
                 "detail": _PURPOSE[s], "raw": "", "at": ""} for s in STAGES}
    outcome: dict | None = None
    blocked: list[str] = []
    tidied: list[str] = []  # RomM's tidy-up, which History may record just before the replacement
    converted: list[str] = []  # a disc's conversion to the library's format, recorded before it is filed

    def passed(step: str) -> None:
        row = steps[step]
        summary, detail = _PASSED[step]
        if row["status"] == "warn":
            # A retry that went through: keep what happened, say how it ended.
            row.update(status="done", summary=f"{summary} after a retry",
                       detail=f"{row['detail']} The retry went through.")
        else:
            row.update(status="done", summary=summary, detail=detail)

    def mark(step: str, status: str, summary: str, detail: str, raw: str = "", at: object = "") -> None:
        # Reaching a step means every step before it is behind the repair,
        # apart from one this route never needed.
        for earlier in STAGES[:STAGES.index(step)]:
            if steps[earlier]["status"] in ("pending", "active", "warn"):
                passed(earlier)
        steps[step].update(status=status, summary=summary, detail=detail, raw=raw, at=str(at or ""))

    def restart(after: str) -> None:
        for later in STAGES[STAGES.index(after) + 1:]:
            steps[later].update(status="pending", summary="", detail=_PURPOSE[later], raw="", at="")

    def reached() -> str:
        return next((s for s in STAGES if steps[s]["status"] not in ("done", "skipped")), STAGES[-1])

    def skip_search() -> None:
        for step in ("find", "download"):
            if steps[step]["status"] == "pending":
                steps[step].update(status="skipped", summary="Not needed",
                                   detail="Not needed: this repair downloaded nothing.")

    for e in rows:
        kind = str(e.get("kind") or "")
        detail = str(e.get("detail") or "")
        release = str(e.get("release") or "")
        at = e.get("at") or ""
        if kind == "wanted":
            patched = "patched from" in detail
            outcome, blocked, converted = None, [], []
            restart("request")
            mark("request", "done", "On Wanted", _plain(kind, detail) or "The replacement is on Wanted.",
                 detail, at)
            steps["find"].update(status="active", summary="Searching")
        elif kind == "grabbed":
            # A new release: a conversion noted for an earlier one is not this one's.
            outcome, blocked, converted = None, [], []
            restart("find")
            indexer = str(e.get("indexer") or "")
            mark("find", "done", release or "Found a release",
                 f"Found {release or 'a release'}" + (f" on {indexer}." if indexer else "."), "", at)
            steps["download"].update(status="active", summary="Downloading")
        elif kind == "failed":
            step = _failure_step(detail, reached())
            low = detail.lower()
            status = "warn" if any(p in low for p in _RETRYING) else "failed"
            text = _plain(kind, detail) or "This step failed, and History gives no reason."
            restart(step)
            mark(step, status, "Retrying" if status == "warn" else "Failed", text, detail, at)
            blocked, converted = [], []
            hint = (_RETRY_HINT if status == "warn" else
                    _KEPT_HINT if any(p in low for p in _KEPT) else
                    _UNFILED_HINT if _UNFILED in low else _HINTS.get(step, ""))
            outcome = {"stage": step, "status": status, "message": text, "hint": hint}
        elif kind == "ignored":
            if "blocklist" in detail.lower() and outcome is not None:
                note = (f"{release} was blocklisted, so later searches skip it."
                        if release else "The release was blocklisted, so later searches skip it.")
                if note not in blocked:
                    blocked.append(note)
                    steps[outcome["stage"]]["detail"] += " " + note
                    outcome["message"] += " " + note
        elif kind == "patched":
            # A file that patched and verified settles any failure before it (a retry went through).
            patched, outcome, blocked = True, None, []
            skip_search()
            mark("verify", "done", "Patched", _plain(kind, detail), detail, at)
            if steps["replace"]["status"] == "pending":
                steps["replace"].update(status="active", summary="Replacing")
        elif kind == "convert":
            converted.append(_plain(kind, detail))
        elif kind == "held":
            # One disc of a set, verified and held outside the library.
            outcome, blocked = None, []
            found = re.search(r"(\d{1,4}) of (\d{1,4}) held", detail)
            count = f"{found[1]} of {found[2]} discs held" if found else "Disc held"
            mark("verify", "done", count, " ".join([_plain(kind, detail), *converted]), detail, at)
            converted = []
            if found and found[1] != found[2]:
                steps["replace"].update(
                    status="active", summary="Waiting for the rest of the set", raw="", at="",
                    detail=("The set is filed once every disc has arrived with its hash. Until then the "
                            "library is unchanged, and ROMarr searches for the next disc."))
            else:
                steps["replace"].update(status="active", summary="Filing the set", raw="", at="",
                                        detail=_PURPOSE["replace"])
        elif kind == "imported":
            outcome, blocked = None, []
            skip_search()
            if steps["verify"]["status"] != "done":
                mark("verify", "done", "Exact hash", _plain(kind, detail), detail, at)
            if converted:
                steps["verify"]["detail"] = " ".join([steps["verify"]["detail"], *converted])
                converted = []
            if steps["replace"]["status"] == "pending":
                steps["replace"].update(status="active", summary="Replacing")
        elif kind == "replaced":
            skip_search()
            outcome = None
            mark("replace", "done", "Old file removed",
                 " ".join([_plain(kind, detail), *tidied]), detail, at)
        elif kind == "cleaned":
            if steps["replace"]["status"] == "done":
                steps["replace"]["detail"] += " " + _plain(kind, detail)
            else:
                tidied.append(_plain(kind, detail))

    if patched:
        steps["verify"]["label"] = "Patch and Verify"
        if steps["verify"]["detail"] == _PURPOSE["verify"]:
            steps["verify"]["detail"] = _PATCH_PURPOSE
    if state == "confirmed":
        for step in STAGES:
            if not rows:
                # Repaired before History's window: nothing is known of the route.
                steps[step].update(status="done", summary="Done",
                                   detail="Done. History no longer has this repair's details.")
            elif steps[step]["status"] not in ("done", "skipped"):
                passed(step)
        if not rows:
            steps["replace"]["summary"] = "Repaired"
        outcome = None
    elif state == "both-present":
        # Whatever an earlier attempt left, the supported copy settles it.
        for step in STAGES[:-1]:
            if steps[step]["status"] != "done":
                steps[step].update(status="skipped", summary="Not needed",
                                   detail="Not needed: the supported release is already in the library.")
        text = ("A release RetroAchievements supports is already in this library, beside this file. "
                "Remove the Unsupported Copy to finish.")
        steps["replace"].update(status="warn", summary="Your choice", detail=text)
        outcome = {"stage": "replace", "status": "warn", "message": text, "hint": ""}
    elif state == "requested" and steps["request"]["status"] == "pending":
        steps["request"].update(status="done", summary="On Wanted",
                                detail="The replacement is on Wanted.")
        steps["find"].update(status="active", summary="Waiting for a search")
    elif state == "open" and not rows:
        steps["request"]["summary"] = "Choose a release"
    elif state == "open" and starts and steps["replace"]["status"] != "done":
        # The attempt ended without a replacement and its request is gone from Wanted.
        steps["request"].update(summary="No longer on Wanted",
                                detail=steps["request"]["detail"] + " The request is no longer on Wanted.")
        for row in steps.values():
            if row["status"] == "active":
                row.update(status="pending", summary="")
        if outcome is not None and outcome["status"] == "failed" and outcome["hint"] != _UNFILED_HINT:
            outcome["hint"] = " ".join((_HINTS.get(outcome["stage"], "").replace(_ON_WANTED, "")
                                        + " Select Repair With This Release to try again.").split())
    # What needs a look now comes first; otherwise the first step stopped or running.
    current = (outcome["stage"] if outcome is not None else
               next((s for s in STAGES if steps[s]["status"] in ("failed", "warn", "active")), ""))
    return {"stages": [steps[s] for s in STAGES], "current": current, "outcome": outcome}
