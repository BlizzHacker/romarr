"""Small helpers the send-to targets share: folder tables, INI/JSON merging.

Everything here is a pure function of text, so every target's settings files
are tested the same way on every platform. A merge keeps the operator's file
as it is except for the keys the target owns: comments, order, unknown keys
and other sections are left exactly where they were.
"""

from __future__ import annotations

import json
import posixpath
import re
from typing import Callable

from ..base import Placed, canon, safe_component


def _esde_table() -> dict[str, str]:
    """ES-DE's system folder per ROMarr platform slug.

    Handheld Sync's ES-DE table is the checked one; its keys are RomM's slugs,
    so they are mapped onto ROMarr's here. Folders RetroArch-based systems,
    Recalbox, RetroBat and many others share start from this table.
    """
    from ...handheld_profiles import _ESDE

    table: dict[str, str] = {}
    for key, folder in _ESDE.items():
        if "/" in key:
            continue
        table.setdefault(canon(key), folder)
    table.setdefault("apple2", "apple2")
    table.setdefault("ps4", "ps4")
    return table


#: ROMarr slug -> ES-DE folder name (the de-facto names most frontends use).
ESDE_STYLE_FOLDERS: dict[str, str] = _esde_table()


def group_by_folder(placed: list[Placed]) -> dict[str, list[Placed]]:
    """Placed games grouped by the folder they land in, folders sorted."""
    out: dict[str, list[Placed]] = {}
    for game in placed:
        out.setdefault(game.folder, []).append(game)
    return dict(sorted(out.items()))


_TAG_DELIMITERS = re.compile(r"[\[\]()]")


def clean_title(name: str) -> str:
    """A title without No-Intro tags: ``Zelda (USA) (Rev 1)`` -> ``Zelda``."""
    raw = str(name or "")
    pieces = []
    start = 0
    opening = None
    for match in _TAG_DELIMITERS.finditer(raw):
        if match[0] in "([":
            if opening is None:
                opening = match.start()
        elif opening is not None:
            while opening > start and raw[opening - 1].isspace():
                opening -= 1
            pieces.append(raw[start:opening])
            start = match.end()
            opening = None
    pieces.append(raw[start:])
    return "".join(pieces).strip() or raw.strip()


def alpha_bucket(title: str) -> str:
    """``A``..``Z`` by the first letter, ``#`` for anything else.

    Flash carts and FPGA menus list a folder of thousands of files slowly or
    not at all; most guides split each system by first letter.
    """
    text = clean_title(title).lstrip("'\"([ ")
    if text[:4].casefold() == "the ":
        text = text[4:]
    first = text[:1].upper()
    return first if "A" <= first <= "Z" else "#"


# ---------------------------------------------------------------- INI files

_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")


# ------------------------------------------------------------ disc games

_DISC_TAG = re.compile(
    r"\s*\((?:disc|disk|cd|gd)\s*[0-9a-z]{1,2}(?:\s*of\s*\d+)?\)"
    r"|\s*(?:-\s*)?\b(?:disc|disk|cd)\s*\d{1,2}(?:\s*of\s*\d+)?\s*$",
    re.IGNORECASE)

#: Cue sheets and the like name their track files, and every disc's tracks
#: are often called the same (``Track 01.bin``), so each disc keeps a folder.
SHEET_SUFFIXES = (".cue", ".gdi", ".ccd", ".toc", ".mds")


def disc_folder_name(filename: str) -> str:
    """The folder for one CD game file.

    A self-contained image (CHD, ISO, PBP) loses its disc tag, so every disc
    of a game shares one folder: ``Final Fantasy VII (USA) (Disc 2).chd`` and
    ``Game - Disc 2.chd`` go to ``Final Fantasy VII (USA)`` and ``Game``. A cue
    sheet keeps its whole name, so two discs' same-named tracks never meet.
    """
    base = posixpath.basename(str(filename or ""))
    stem = base.rsplit(".", 1)[0] if "." in base else base
    if not base.lower().endswith(SHEET_SUFFIXES):
        stem = _DISC_TAG.sub("", stem).strip()
    return safe_component(stem, fallback="game")


def ini_merge(existing: str, updates: dict, *, sep: str = " = ",
              ignore_case: bool = True, comment_chars: str = ";#") -> str:
    """`existing` INI text with `updates` set: {section or None: {key: value}}.

    A key already present is changed in place (its first occurrence; later
    duplicates are left alone, which is what the programs that read them do);
    a missing key is added at the end of its section; a missing section is
    added at the end of the file. ``None`` is the part before any section.
    Values are written as given: the caller quotes when the program wants it.
    """
    lines = existing.splitlines()
    newline = "\r\n" if "\r\n" in existing else "\n"
    fold = (lambda k: k.casefold()) if ignore_case else (lambda k: k)
    pending = {sec: dict(values) for sec, values in updates.items()}
    done: set[tuple] = set()
    out: list[str] = []
    current = None

    def flush(section):
        wanted = pending.get(section) or {}
        for key, value in wanted.items():
            if (fold(section or ""), fold(key)) not in done:
                out.append(f"{key}{sep}{value}")
                done.add((fold(section or ""), fold(key)))

    def same(a, b):
        if a is None or b is None:
            return a is b
        return fold(a) == fold(b)

    for line in lines:
        match = _SECTION.match(line)
        if match:
            # Before leaving a section, add what it was missing, above any
            # trailing blank lines so the file keeps its shape.
            trailing = []
            while out and not out[-1].strip():
                trailing.append(out.pop())
            flush(next((s for s in pending if same(s, current)), current))
            out.extend(trailing)
            current = match.group(1).strip()
            out.append(line)
            continue
        stripped = line.strip()
        if stripped and stripped[0] not in comment_chars and ("=" in stripped):
            key = stripped.split("=", 1)[0].strip()
            section_key = next((s for s in pending if same(s, current)), None)
            if section_key is not None or (current is None and None in pending):
                wanted = pending.get(section_key if section_key is not None else None) or {}
                match_key = next((k for k in wanted if fold(k) == fold(key)), None)
                marker = (fold(current or ""), fold(key))
                if match_key is not None and marker not in done:
                    indent = line[:len(line) - len(line.lstrip())]
                    out.append(f"{indent}{match_key}{sep}{wanted[match_key]}")
                    done.add(marker)
                    continue
        out.append(line)
    trailing = []
    while out and not out[-1].strip():
        trailing.append(out.pop())
    flush(next((s for s in pending if same(s, current)), current))
    out.extend(trailing)
    for section, values in pending.items():
        missing = {k: v for k, v in values.items()
                   if (fold(section or ""), fold(k)) not in done}
        if not missing:
            continue
        if section is None:
            out[0:0] = [f"{k}{sep}{v}" for k, v in missing.items()]
            continue
        if out and out[-1].strip():
            out.append("")
        out.append(f"[{section}]")
        for key, value in missing.items():
            out.append(f"{key}{sep}{value}")
            done.add((fold(section), fold(key)))
    return newline.join(out) + newline


def ini_get(existing: str, section: str | None, key: str, *,
            ignore_case: bool = True, comment_chars: str = ";#") -> str | None:
    """The value of `key` in `section` of INI text, or None when it is not there.

    The first occurrence wins, as in :func:`ini_merge`. ``None`` is the part
    before any section.
    """
    fold = (lambda k: k.casefold()) if ignore_case else (lambda k: k)
    current = None
    for line in existing.splitlines():
        match = _SECTION.match(line)
        if match:
            current = match.group(1).strip()
            continue
        stripped = line.strip()
        if not stripped or stripped[0] in comment_chars or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        same_section = (current is None and section is None) or (
            current is not None and section is not None and fold(current) == fold(section))
        if same_section and fold(name.strip()) == fold(key):
            return value.strip()
    return None


def ini_merger(updates: dict, **kwargs) -> Callable[[str], str]:
    """A Generated.merge that sets `updates` in the file already on the device."""
    return lambda existing: ini_merge(existing, updates, **kwargs)


# --------------------------------------------------------------- JSON files

def json_merger(change: Callable[[dict], dict], *, indent: int = 2) -> Callable[[str], str]:
    """A Generated.merge for a JSON object file.

    `change` receives the parsed object and returns it changed. A file that
    is not a JSON object is refused (ValueError) rather than replaced, so a
    send never destroys settings it could not read.
    """
    def merge(existing: str) -> str:
        try:
            data = json.loads(existing) if existing.strip() else {}
        except ValueError as err:
            raise ValueError(f"the existing file is not valid JSON ({err}); left as it is") from err
        if not isinstance(data, dict):
            raise ValueError("the existing file is not a JSON object; left as it is")
        return json.dumps(change(data), indent=indent, ensure_ascii=False) + "\n"
    return merge


def add_unique(items: list, value, key=None) -> list:
    """`items` with `value` appended unless an equal one is there already."""
    key = key or (lambda v: v)
    if any(key(v) == key(value) for v in items):
        return items
    return [*items, value]
