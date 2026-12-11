"""Title search over libraries you can already reach: your own and your friends'.

Interactive Search asks indexers for releases. Before any of that, the
quickest copy of a game is the one already on your disk, and the next
quickest is the one a linked ROMarr will hand you over the network. This
module decides which library rows answer a search, and how well.

It is deliberately forgiving in the ways people type game names and strict in
the one way that matters: a sequel number. "final fantasy 7" finds "Final
Fantasy VII (USA)", "pokemon red" finds "Pokémon Red Version", and
"Super Mario Bros 3" does not find "Super Mario Bros. 2".
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

#: The lowest score that still counts as a match.
THRESHOLD = 60

_TAGS = re.compile(r"[\(\[\{][^\)\]\}]*[\)\]\}]")
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
#: Roman numerals written as words. "I", "V" and "X" are left alone on
#: purpose: they are as often a letter ("Mega Man X") as a number.
_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7",
          "viii": "8", "ix": "9", "xi": "11", "xii": "12", "xiii": "13",
          "xiv": "14", "xv": "15", "xvi": "16"}
_DROP = {"the", "a", "an"}


def _fold(value: str) -> str:
    """Lower case, with Latin accents removed and other scripts kept."""
    out = []
    for char in unicodedata.normalize("NFKC", str(value or "")).casefold():
        if char.isascii() or not unicodedata.name(char, "").startswith("LATIN"):
            out.append(char)
        else:
            out.append(unicodedata.normalize("NFKD", char)[0])
    return "".join(out)


def tokens(title: str) -> list[str]:
    """The words of a title, compared the way people mean them.

    Region and dump tags in brackets are dropped, "&" reads as "and", and a
    Roman numeral becomes its number.
    """
    text = _TAGS.sub(" ", _fold(title)).replace("&", " and ")
    words = []
    for word in _TOKEN.findall(text):
        word = _ROMAN.get(word, word)
        if word.isdigit():
            word = str(int(word))
        words.append(word)
    kept = [w for w in words if w not in _DROP]
    return kept or words


def _numbers(words: list[str]) -> set[str]:
    return {w for w in words if w.isdigit()}


def score(query: str, title: str) -> int:
    """How well a title answers a query, from 0 to 100.

    100 is the same title. 70 to 95 means every word typed is in the title.
    Below that the title is a near spelling. Anything under THRESHOLD is not
    a match.
    """
    q, t = tokens(query), tokens(title)
    if not q or not t:
        return 0
    if q == t:
        return 100
    t_set = set(t)
    # Every word typed is in the title; the last one may still be half typed.
    whole = all(w in t_set for w in q[:-1]) and (
        q[-1] in t_set or (len(q[-1]) >= 3 and any(w.startswith(q[-1]) for w in t)))
    if whole:
        extra = max(0, len(t) - len(q))
        result = max(70, 95 - 5 * extra)
        # The query names a number the title does not have, as a prefix.
        if _numbers(q) - t_set:
            return 0
        return result
    q_join, t_join = "".join(q), "".join(t)
    # A sequel number on one side and a different one on the other is a
    # different game, however alike the rest is.
    q_nums, t_nums = _numbers(q), _numbers(t)
    if q_nums != t_nums and (q_nums or t_nums):
        return 0
    if len(q_join) >= 4 and q_join in t_join:
        return 75
    ratio = SequenceMatcher(None, q_join, t_join).ratio()
    if ratio >= 0.8:
        return int(ratio * 85)
    common = len(set(q) & t_set)
    if common and common / len(set(q)) >= 0.75 and len(q) >= 2:
        return 62
    return 0


def search(rows, query: str, *, title=lambda row: row.get("title", ""),
           platform: str = "", platform_of=None, limit: int = 20) -> list[tuple[int, object]]:
    """The rows that answer a query, best first, as (score, row) pairs.

    `platform`, when given, must already be a canonical slug, and
    `platform_of` must give each row's canonical slug.
    """
    found = []
    for row in rows or ():
        if platform and platform_of is not None and platform_of(row) != platform:
            continue
        points = score(query, title(row))
        if points >= THRESHOLD:
            found.append((points, row))
    found.sort(key=lambda pair: (-pair[0], len(str(title(pair[1])))))
    return found[:max(0, int(limit))]
