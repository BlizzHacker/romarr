"""Every library entry behind one game page, compared and ranked.

A title can match several rows: the same file seen by two libraries, a
verified dump beside an unverified one, a save file a library server
catalogued as a game, or a hack its metadata provider matched to the
original. The game page used to stop there ("matches more than one library
entry"). This module turns those rows into a comparison the page can show,
with a recommended version and the reason it was picked.

Nothing here is destructive: it only reads rows and ranks them.
"""
from __future__ import annotations

import os
import re
import unicodedata

_TAG = re.compile(r"[\(\[]([^\)\]]{1,60})[\)\]]")
_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,4}")
_STATUS = re.compile(r"(beta|proto|prototype|sample|demo|preview)(\s*\d+[\w.]*)?(\s.*)?")
_HACK = re.compile(r"hack(\s.*)?")
_BUNDLE = re.compile(r"\s[+&]\s|\b(compilation|collection|\d+\s*in\s*1)\b", re.I)
_WORD = re.compile(r"[^\W_]+")
_SUBTITLE = re.compile(r"\s+-\s+|\s*:\s*")

#: GoodTools single-letter region codes, and No-Intro region names.
_GOODTOOLS = {"u": "USA", "e": "Europe", "j": "Japan", "w": "World", "k": "Korea",
              "f": "France", "g": "Germany", "s": "Spain", "i": "Italy",
              "a": "Australia", "b": "Brazil", "c": "China", "nl": "Netherlands",
              "sw": "Sweden", "ue": "USA, Europe", "ju": "Japan, USA",
              "jue": "Japan, USA, Europe"}
_REGIONS = {"usa", "europe", "japan", "world", "korea", "france", "germany", "spain",
            "italy", "australia", "brazil", "china", "netherlands", "sweden", "asia",
            "canada", "uk", "taiwan", "hong kong", "russia"}

#: Files a library server sometimes catalogues that are not playable games.
SAVE_EXTENSIONS = {".srm", ".sav", ".state", ".sta", ".mcr", ".mcd", ".dsv", ".eep", ".fla"}
_INNER_ARCHIVES = (".zip", ".7z", ".rar", ".gz")

_ISSUES = {
    "b": "Bad dump", "o": "Overdump", "h": "Hacked dump", "t": "Translation",
    "f": "Fixed dump", "p": "Pirate", "a": "Alternate dump",
}


def _fold(value: str) -> str:
    """Lowercase words in any script; Latin letters lose their accents.

    Pokémon and Pokemon compare equal; ガ and カ stay different, and a
    Japanese title never folds to nothing.
    """
    out = []
    for ch in unicodedata.normalize("NFKC", str(value or "")).casefold():
        parts = unicodedata.normalize("NFKD", ch)
        if parts and parts[0].isascii():
            ch = "".join(c for c in parts if not unicodedata.combining(c))
        out.append(ch)
    return " ".join(_WORD.findall("".join(out)))


def inner_extension(file_name: str) -> str:
    """`.srm` for `Game (U).srm.zip`: what an archive actually holds, if it says."""
    low = str(file_name or "").lower()
    for archive in _INNER_ARCHIVES:
        if low.endswith(archive):
            inner = os.path.splitext(low[: -len(archive)])[1]
            return inner or archive
    return os.path.splitext(low)[1]


def describe(file_name: str) -> dict:
    """Region, revision, verification and warnings read from a file name."""
    stem = str(file_name or "")
    for _ in range(2):
        root, ext = os.path.splitext(stem)
        # A real extension starts with a letter and has no punctuation;
        # ".1)" in "(Rev 1.1)" is part of a tag, not an extension.
        if _EXTENSION.fullmatch(ext):
            stem = root
    tags = [t.strip() for t in _TAG.findall(stem) if t.strip()]
    regions, notes, revision = [], [], ""
    verified = False
    for tag in tags:
        low = tag.lower()
        if low == "!":
            verified = True
        elif low in _GOODTOOLS:
            regions.extend(r.strip() for r in _GOODTOOLS[low].split(","))
        elif all(part.strip() in _REGIONS for part in low.split(",")):
            regions.extend(part.strip().title().replace("Usa", "USA").replace("Uk", "UK")
                           for part in low.split(","))
        elif re.fullmatch(r"(rev\s*[\w.]+|v\d[\w.]*)", low):
            revision = tag
        elif re.fullmatch(r"([bohtfpa])\d*(\s.*|[+\-].*)?", low):
            notes.append(_ISSUES.get(low[0], tag))
        elif low in {"unl", "unlicensed"}:
            notes.append("Unlicensed")
        elif _STATUS.fullmatch(low):
            notes.append(tag.title())
        elif _HACK.fullmatch(low):
            notes.append("Hack")
    raw_title = " ".join(_TAG.sub(" ", stem).split())
    title = _fold(raw_title)
    return {"raw_title": raw_title, "tags": tags, "regions": list(dict.fromkeys(regions)), "revision": revision,
            "verified": verified, "notes": list(dict.fromkeys(notes)), "file_title": title}


def _bare(title: str) -> str:
    """Fold a title and drop a leading or trailing "the" ("Zelda, The")."""
    words = _fold(title).split()
    if words[:1] == ["the"]:
        words = words[1:]
    if words[-1:] == ["the"]:
        words = words[:-1]
    return " ".join(words)


def same_title(game_name: str, file_title: str) -> bool:
    """Whether a file's own title names the same game as the library row.

    Equal after folding, or the file adds a subtitle ("Game - Subtitle",
    "Game: Subtitle"). A bundle ("Game + Other", "Collection", "3 in 1")
    never counts: compilations are a known mis-grab.
    """
    a, b = _bare(game_name), _bare(file_title)
    if not a and not b:
        return True
    if not a or not b:
        return False                     # an empty title is no evidence of a match
    if a == b:
        return True
    if _BUNDLE.search(file_title) or _BUNDLE.search(game_name):
        return False
    # "Zelda - A Link to the Past" is Zelda with a subtitle; "Dragon Quest
    # VIII - ..." is not Dragon Quest. Compare the whole title before the
    # first subtitle delimiter.
    head_file = _bare(_SUBTITLE.split(file_title, maxsplit=1)[0])
    head_name = _bare(_SUBTITLE.split(game_name, maxsplit=1)[0])
    return head_file == a or head_name == b


def _row(game, preferred: list[str]) -> dict:
    name = str(getattr(game, "name", "") or "")
    actual_name = str(getattr(game, "file_name", "") or "")
    file_name = actual_name or name
    info = describe(file_name)
    regions = list(getattr(game, "regions", ()) or ()) or info["regions"]
    inner = inner_extension(file_name)
    warnings = list(info["notes"])
    if inner in SAVE_EXTENSIONS:
        warnings.insert(0, f"Save file ({inner}), not a playable game")
    if not same_title(name, info["raw_title"]):
        warnings.append("File name names a different game; the match may be wrong")
    local = str(getattr(game, "origin", "local") or "local").casefold() == "local"
    if not local:
        warnings.append("Catalogued only; the file is not on disk here")
    region_rank = next((i for i, r in enumerate(preferred)
                        if any(r == x.casefold() for x in regions)), len(preferred))
    score = (
        0 if inner not in SAVE_EXTENSIONS else 1,
        0 if not any("different game" in w for w in warnings) else 1,
        0 if local else 1,
        0 if not info["notes"] else 1,
        0 if info["verified"] else 1,
        region_rank,
        info["revision"] and -1 or 0,
    )
    return {"id": str(getattr(game, "id", "") or ""),
            "source": str(getattr(game, "source", "") or ""),
            "library_id": str(getattr(game, "library_id", "") or ""),
            "name": name, "file_name": file_name, "file_name_known": bool(actual_name),
            "extension": str(getattr(game, "extension", "") or "") or inner,
            "content": inner, "regions": regions, "revision": info["revision"],
            "languages": list(getattr(game, "languages", ()) or ()),
            "size_bytes": getattr(game, "size_bytes", None),
            "verified": info["verified"], "tags": info["tags"], "warnings": warnings,
            "local": local, "file_key": file_name.casefold(), "score": score}


def _reason(best: dict, preferred: list[str]) -> str:
    parts = []
    if best["verified"]:
        parts.append("the filename has a good dump tag ([!])")
    hit = next((r for r in best["regions"] if r.casefold() in preferred), "")
    if hit:
        parts.append(f"{hit} is one of your preferred regions")
    elif best["regions"]:
        parts.append("region " + ", ".join(best["regions"]))
    if best["revision"]:
        parts.append(f"revision {best['revision']}")
    if best["local"]:
        parts.append("the file is on disk")
    if not best["warnings"]:
        parts.append("no warnings")
    return "Recommended: " + ", ".join(parts or ["the best match available"]) + "."


def compare(rows: list, preferred_regions=()) -> dict:
    """Rank every entry behind one game page.

    Returns `versions` (best first, each with `recommended`, `warnings` and
    `duplicate_of` when another library holds the same file name),
    `recommended` (its index, always 0 when there are rows) and `reason`.
    """
    preferred = [str(r).casefold() for r in (preferred_regions or ())]
    versions = sorted((_row(g, preferred) for g in rows),
                      key=lambda v: (v["score"], v["source"], v["file_name"].casefold()))
    seen: dict[str, tuple[str, str]] = {}
    for v in versions:
        library = (v["library_id"], v["source"])
        first = seen.setdefault(v["file_key"], library)
        v["duplicate_of"] = first[1] if first != library else ""
        v["recommended"] = False
    for v in versions:
        del v["score"], v["file_key"]
    if not versions:
        return {"versions": [], "recommended": None, "reason": ""}
    versions[0]["recommended"] = True
    return {"versions": versions, "recommended": 0, "reason": _reason(versions[0], preferred)}
