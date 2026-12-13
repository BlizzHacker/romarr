"""Curation tools for a RomM catalogue: lists, set maths, collections, audits.

These work on plain data -- RomM's ROM list and its collections -- so they
are easy to test and never touch the library. The only writes are the two
that make a RomM collection, and those go through ``handheld_romm``.

Two ways of saying "the same game" are offered wherever lists are compared:

* **strict**: the same RomM ROM (same id).
* **editorial**: what a person would call the same game. An arcade romset is
  the same game whichever emulator family files it (``fbneo/sf2.zip`` and
  ``mame/sf2.zip``), and anything else is the same game when its file name,
  without region, language and revision tags, matches on the same platform.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from .handheld_projection import (ARCADE_PLATFORMS, arcade_source, membership,
                                  platform_keys, rom_source_path)

_DISC = re.compile(r"\((?:disc|disk|cd)\s*\d[^)]*\)", re.I)
#: A translation tag is ``T``, an optional ``-``/``+``, a 2-3 letter language
#: code and then a delimiter, a version digit or the closing bracket:
#: ``[T-En]``, ``(T+Eng v1.1)``, ``[T+Ger1.0]``.
#: ``(Taiwan)`` and ``(Turkey)`` are regions, not translations.
_HACK = re.compile(r"[\(\[](t[-+ ]?[a-z]{2,3}(?:[ ,_+\-\d][^\)\]]*)?|hack[^\)\]]*|translat[^\)\]]*)"
                   r"[\)\]]", re.I)


def _strip_tags(name: str) -> str:
    """Drop every "(...)" and "[...]" group and the spaces before it, in one pass."""
    closer = [-1] * (len(name) + 1)
    for index in range(len(name) - 1, -1, -1):
        closer[index] = index if name[index] in ")]" else closer[index + 1]
    out: list[str] = []
    index = 0
    while index < len(name):
        end = closer[index + 1] if name[index] in "([" else -1
        if end != -1:
            while out and out[-1].isspace():
                out.pop()
            index = end + 1
            continue
        out.append(name[index])
        index += 1
    return "".join(out)
_REV = re.compile(r"\((rev|v)\s*[\w.]+\)", re.I)
_PAL_ONLY = {"europe", "eu", "eur", "pal", "uk", "germany", "france", "spain", "italy",
             "australia", "sweden", "netherlands", "scandinavia"}
_NTSC = {"usa", "us", "japan", "jp", "world", "ntsc", "korea", "brazil", "asia", "canada"}
#: Home consoles that ran at 50 Hz in PAL lands: a PAL-only copy plays slow.
HOME_50_60 = frozenset({"nes", "snes", "genesis", "genesis-slash-megadrive", "megadrive",
                        "sms", "mastersystem", "n64", "psx", "ps2", "saturn", "dc",
                        "dreamcast", "segacd", "sega32", "sega-32x", "tg16", "pce",
                        "turbografx16--1", "neogeocd", "3do", "jaguar", "atari2600",
                        "atari7800", "colecovision", "intellivision", "ngc", "gamecube"})


# -- naming -------------------------------------------------------------------


def fold(text: str) -> str:
    """Lower case, accents off, punctuation to single spaces.

    Letters and digits of every script stay, so 将棋 and 囲碁 are two titles.
    """
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[\W_]+", " ", text).strip()


def base_title(rom: dict) -> str:
    name = str(rom.get("fs_name_no_ext") or rom.get("fs_name") or rom.get("name") or "")
    if not rom.get("fs_name_no_ext"):
        name = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name)
    return fold(_strip_tags(name))


def is_arcade(rom: dict) -> bool:
    keys = platform_keys(rom)
    return bool(keys) and (keys[0] in ARCADE_PLATFORMS or keys[-1] in ARCADE_PLATFORMS)


def subfolder(rom: dict) -> str:
    source = arcade_source(rom) if is_arcade(rom) else ""
    return source.split("/", 1)[1] if "/" in source else ""


def platform_of(rom: dict) -> str:
    keys = platform_keys(rom)
    return keys[-1] if len(keys) > 1 else (keys[0] if keys else "")


def key(rom: dict, mode: str = "strict"):
    if mode != "editorial":
        return int(rom.get("id") or 0)
    if is_arcade(rom):
        stem = re.sub(r"\.(zip|7z)$", "", str(rom.get("fs_name") or "").lower())
        return ("arcade", stem)
    title = base_title(rom)
    if not title:
        # Nothing left once tags are gone: fall back to the file itself, so two
        # such games never become one.
        return (platform_of(rom), "", str(rom.get("fs_name") or rom.get("id") or "").lower())
    return (platform_of(rom), title)


# -- lists --------------------------------------------------------------------


def list_line(rom: dict) -> str:
    where = platform_of(rom)
    sub = subfolder(rom)
    if sub:
        where += "/" + sub
    return f"[{where}] {rom.get('fs_name')} | {rom.get('name') or rom.get('fs_name_no_tags') or ''}"


def export(roms: list[dict], fmt: str = "txt") -> str:
    ordered = sorted(roms, key=lambda r: (platform_of(r), subfolder(r),
                                          str(r.get("fs_name") or "").lower()))
    if fmt == "tsv":
        out = io.StringIO()
        writer = csv.writer(out, delimiter="\t", lineterminator="\n")
        writer.writerow(["platform", "subfolder", "file", "title"])
        for rom in ordered:
            writer.writerow([platform_of(rom), subfolder(rom), rom.get("fs_name") or "",
                             rom.get("name") or ""])
        return out.getvalue()
    return "\n".join(list_line(r) for r in ordered) + ("\n" if ordered else "")


def set_op(a: list[dict], b: list[dict], op: str, mode: str = "strict") -> list[dict]:
    """``a-b``, ``b-a``, ``and`` or ``or``; editorial mode matches games, not ids."""
    ka = {key(r, mode): r for r in a}
    kb = {key(r, mode): r for r in b}
    if op == "a-b":
        keys = [k for k in ka if k not in kb]
        return [ka[k] for k in keys]
    if op == "b-a":
        return [kb[k] for k in kb if k not in ka]
    if op == "and":
        return [ka[k] for k in ka if k in kb]
    if op == "or":
        merged = dict(ka)
        for k, r in kb.items():
            merged.setdefault(k, r)
        return list(merged.values())
    raise ValueError("op must be a-b, b-a, and or or")


# -- set-based collection builder ---------------------------------------------

TEMPLATES = {
    "in-both": {"op": "and", "of": [{"collection": "A"}, {"collection": "B"}]},
    "in-a-not-b": {"op": "and", "of": [{"collection": "A"}, {"op": "not", "of": [{"collection": "B"}]}]},
    "either": {"op": "or", "of": [{"collection": "A"}, {"collection": "B"}]},
    "favourites-on-platform": {"op": "and", "of": [{"collection": "A"}, {"platform": "gba"}]},
}


def evaluate(node: dict, roms: list[dict], collections: list[dict], *, mode: str = "strict",
             depth: int = 0) -> set:
    """The keys of the ROMs an expression selects."""
    if depth > 12:
        raise ValueError("The expression is nested too deeply")
    if not isinstance(node, dict):
        raise ValueError("Each part of the expression must be an object")
    universe = {key(r, mode) for r in roms}
    if "collection" in node:
        wanted = str(node["collection"])
        cols = [c for c in collections if wanted in (c.get("key"), str(c.get("id")), c.get("name"))]
        if not cols:
            raise ValueError(f"No collection called {wanted!r}")
        ids = {int(i) for c in cols for i in c.get("rom_ids") or []}
        return {key(r, mode) for r in roms if int(r.get("id") or 0) in ids}
    if "platform" in node:
        slug = str(node["platform"]).lower()
        return {key(r, mode) for r in roms if slug in platform_keys(r)}
    op = node.get("op")
    parts = node.get("of") or []
    if op == "not":
        if len(parts) != 1:
            raise ValueError("not takes exactly one part")
        return universe - evaluate(parts[0], roms, collections, mode=mode, depth=depth + 1)
    if op in ("and", "or"):
        if not parts:
            raise ValueError(f"{op} needs at least one part")
        sets = [evaluate(p, roms, collections, mode=mode, depth=depth + 1) for p in parts]
        out = set(sets[0])
        for other in sets[1:]:
            out = out & other if op == "and" else out | other
        return out
    raise ValueError("Use collection, platform, or op and/or/not")


def build(expression: dict, roms: list[dict], collections: list[dict], *, mode: str = "strict",
          platforms: list[str] | None = None) -> list[dict]:
    """ROMs (one per key) an expression selects, optionally only on some platforms."""
    keys = evaluate(expression, roms, collections, mode=mode)
    wanted = {str(p).lower() for p in platforms or []}
    chosen: dict = {}
    for rom in roms:
        k = key(rom, mode)
        if k in keys and (not wanted or wanted.intersection(platform_keys(rom))):
            chosen.setdefault(k, rom)
    return list(chosen.values())


# -- list import ----------------------------------------------------------------



def _list_line(line: str) -> tuple[str, str, str] | None:
    """Split "[platform/sub] file | title" into its parts; None when it isn't one."""
    close = line.find("]")
    if not line.startswith("[") or close < 2:
        return None
    where, rest = line[1:close], line[close + 1:].strip()
    file, title = rest, ""
    for index, char in enumerate(rest):
        if char == "|" and index and rest[index - 1].isspace():
            file, title = rest[:index].strip(), rest[index + 1:].strip()
            break
    return (where, file, title) if file else None


def _cue_files(text: str) -> list[str]:
    """The file names a cue sheet's FILE lines point at."""
    names = []
    for raw in text.splitlines():
        line = raw.strip()
        if len(line) < 6 or line[:4].upper() != "FILE" or not line[4].isspace():
            continue
        parts = line[4:].strip().rsplit(None, 1)
        if len(parts) == 2 and parts[1].replace("_", "").isalnum():
            name = parts[0].strip().removeprefix('"').removesuffix('"')
            if name:
                names.append(name)
    return names


def parse_list(text: str) -> tuple[list[dict], list[str]]:
    """Entries of a txt list or a TSV with a platform column; plus line errors."""
    entries, errors = [], []
    lines = [ln for ln in str(text or "").splitlines()]
    records = [(n, ln) for n, ln in enumerate(lines, start=1)
               if ln.strip() and not ln.lstrip().startswith("#")]
    first = records[0][1] if records else ""
    if "\t" in first and "platform" in [c.strip().lower() for c in first.split("\t")]:
        # Records are read one at a time, so a blank or comment line between
        # records is skipped before it is parsed, while a quoted title that
        # runs over several lines (export() writes those) stays one record.
        # Each error names the line its record starts on.
        header = [c.strip().lower() for c in next(csv.reader([first], delimiter="\t"))]
        for number, cells in _tsv_records(lines, records[0][0]):
            if cells is None:
                errors.append(f"line {number}: a quoted field is never closed")
                continue
            row = {name: (cells[i] if i < len(cells) else "").strip()
                   for i, name in enumerate(header)}
            if not row.get("platform") or not (row.get("file") or row.get("title")):
                errors.append(f"line {number}: needs a platform and a file or title")
                continue
            entries.append({"platform": row["platform"].lower(), "subfolder": row.get("subfolder", ""),
                            "file": row.get("file", ""), "title": row.get("title", "")})
        return entries, errors
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = _list_line(line)
        if parts is None:
            errors.append(f"line {number}: start it with [platform]")
            continue
        where = parts[0].strip().lower()
        platform, _, sub = where.partition("/")
        entries.append({"platform": platform, "subfolder": sub, "file": parts[1],
                        "title": parts[2]})
    return entries, errors


#: The most physical lines one quoted TSV record may span.
TSV_RECORD_LINES = 50


def _tsv_records(lines: list[str], header_line: int):
    """(line number, cells) for each TSV record after the header line."""
    buf: list[str] = []
    start = 0
    for number, line in enumerate(lines[header_line:], start=header_line + 1):
        if not buf and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if not buf:
            start = number
        buf.append(line)
        text = "\n".join(buf)
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter="\t", strict=True))
        except csv.Error as exc:
            if "end of data" in str(exc):
                if len(buf) < TSV_RECORD_LINES:
                    continue  # a quoted field is still open
                yield start, None  # never closed: report it, read on from here
                buf = []
                continue
            rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
        buf = []
        yield start, (rows[0] if rows else [])
    if buf:
        yield start, None


def match_list(entries: list[dict], roms: list[dict], *, strict: bool = False) -> dict:
    """Find each entry in the catalogue: found, not found and ambiguous."""
    by_file: dict = defaultdict(list)
    by_title: dict = defaultdict(list)
    for rom in roms:
        for slug in platform_keys(rom):
            by_file[(slug, str(rom.get("fs_name") or "").lower())].append(rom)
            if not strict:
                by_title[(slug, base_title(rom))].append(rom)
                if rom.get("name"):
                    by_title[(slug, fold(rom["name"]))].append(rom)
    found, missing, ambiguous = [], [], []
    for entry in entries:
        want = str(entry.get("subfolder") or "").lower()

        def in_place(found, want=want):
            # A named source ([fbneo/cps2]) is a requirement, not a preference.
            return [r for r in found if subfolder(r).lower() == want] if want else found

        hits = in_place(by_file.get((entry["platform"], entry["file"].lower()), []))
        if not hits and not strict:
            for probe in (base_title({"fs_name": entry["file"]}), fold(entry["title"])):
                if probe:
                    hits = in_place(by_title.get((entry["platform"], probe), []))
                    if hits:
                        break
        unique = {int(r["id"]): r for r in hits}
        label = f"[{entry['platform']}] {entry['file'] or entry['title']}"
        if len(unique) == 1:
            found.append(next(iter(unique.values())))
        elif not unique:
            missing.append(label)
        else:
            ambiguous.append({"entry": label, "candidates": [list_line(r) for r in unique.values()][:5]})
    return {"found": found, "not_found": missing, "ambiguous": ambiguous}


# -- audits ---------------------------------------------------------------------


def audit_coverage(roms: list[dict], collections: list[dict], *, library_root: Path | None,
                   projected_ids: set[int] | None = None, limit: int = 500) -> dict:
    """Uncollected ROMs, ROMs no projection picks, RomM ghosts and unindexed files."""
    member = membership(collections)
    uncollected = [list_line(r) for r in roms if int(r.get("id") or 0) not in member]
    unprojected = ([list_line(r) for r in roms if int(r.get("id") or 0) not in projected_ids]
                   if projected_ids is not None else None)
    ghosts, known = [], set()
    if library_root is not None:
        root = Path(library_root)
        for rom in roms:
            src = rom_source_path(root, rom)
            if src is None or rom.get("missing_from_fs"):
                ghosts.append(list_line(rom))
            else:
                known.add(src.resolve())
        unindexed = []
        for top in (root / "roms", root):
            if not top.is_dir():
                continue
            for platform_dir in sorted(p for p in top.iterdir() if p.is_dir() and not p.name.startswith(".")):
                if top == root and platform_dir.name in ("roms", "bios", "firmware", "assets"):
                    continue
                for entry in sorted(platform_dir.rglob("*")):
                    if len(unindexed) >= limit:
                        break
                    if entry.name.startswith(".") or entry.is_dir():
                        continue
                    resolved = entry.resolve()
                    if resolved in known or any(parent in known for parent in resolved.parents):
                        continue
                    unindexed.append(entry.relative_to(root).as_posix())
            if (root / "roms").is_dir():
                break
    else:
        ghosts = [list_line(r) for r in roms if r.get("missing_from_fs")]
        unindexed = None
    return {"uncollected": {"count": len(uncollected), "items": uncollected[:limit]},
            "unprojected": None if unprojected is None else
            {"count": len(unprojected), "items": unprojected[:limit]},
            "romm_ghosts": {"count": len(ghosts), "items": ghosts[:limit]},
            "unindexed_files": None if unindexed is None else
            {"count": len(unindexed), "items": unindexed[:limit]}}


_ARCADE_BIOS = {"neogeo.zip", "pgm.zip", "qsound.zip", "decocass.zip", "skns.zip", "stvbios.zip",
                "cpzn1.zip", "cpzn2.zip", "naomi.zip", "awbios.zip", "hng64.zip", "nmk004.zip",
                "isgsm.zip", "ym2608.zip", "konamigx.zip", "megaplay.zip", "playch10.zip"}


def audit_arcade(roms: list[dict], source_a: str, source_b: str, *, library_root: Path | None,
                 limit: int = 500) -> dict:
    """Compare two arcade sources: what each has, renames, subfolders, file health."""
    def pick(source):
        return [r for r in roms if is_arcade(r) and (arcade_source(r) == source
                                                     or arcade_source(r).startswith(source + "/"))]
    a, b = pick(source_a), pick(source_b)
    name = lambda r: str(r.get("fs_name") or "").lower()  # noqa: E731
    fa, fb = {name(r): r for r in a}, {name(r): r for r in b}
    only_a = sorted(set(fa) - set(fb))
    only_b = sorted(set(fb) - set(fa))
    both = sorted(set(fa) & set(fb))
    titles_b = defaultdict(list)
    for n in only_b:
        titles_b[fold(fb[n].get("name") or "")].append(n)
    renames = [{"a": n, "b": titles_b[fold(fa[n].get("name") or "")][0]}
               for n in only_a if fa[n].get("name") and titles_b.get(fold(fa[n].get("name") or ""))]
    mismatched = [{"file": n, "a": subfolder(fa[n]), "b": subfolder(fb[n])}
                  for n in both if subfolder(fa[n]) and subfolder(fb[n])
                  and subfolder(fa[n]) != subfolder(fb[n])]
    stray_bios = sorted(n for n in set(fa) | set(fb) if n in _ARCADE_BIOS)
    bad_headers = []
    if library_root is not None:
        for rom in a + b:
            path = rom_source_path(Path(library_root), rom)
            if path is None or not path.is_file():
                continue
            try:
                with path.open("rb") as handle:
                    head = handle.read(6)
            except OSError:
                continue
            if path.suffix.lower() == ".zip" and not head.startswith(b"PK"):
                bad_headers.append(list_line(rom))
            elif path.suffix.lower() == ".7z" and not head.startswith(b"7z\xbc\xaf\x27\x1c"):
                bad_headers.append(list_line(rom))
    return {"a": source_a, "b": source_b, "count_a": len(fa), "count_b": len(fb),
            "only_a": only_a[:limit], "only_b": only_b[:limit], "both": len(both),
            "probable_renames": renames[:limit], "subfolder_mismatches": mismatched[:limit],
            "stray_bios": stray_bios, "bad_headers": bad_headers[:limit]}


def audit_duplicates(roms: list[dict], limit: int = 500) -> dict:
    """Variants of one game, translations/hacks beside originals, arcade and port dupes."""
    groups: dict = defaultdict(list)
    for rom in roms:
        if not is_arcade(rom):
            groups[(platform_of(rom), base_title(rom))].append(rom)
    variants, patched = [], []
    for (platform, title), members in sorted(groups.items()):
        if len(members) < 2 or not title:
            continue
        hacks = [m for m in members if _HACK.search(str(m.get("fs_name") or ""))]
        plain = [m for m in members if m not in hacks]
        if hacks and plain:
            patched.append({"game": f"[{platform}] {title}",
                            "original": [m.get("fs_name") for m in plain],
                            "patched": [m.get("fs_name") for m in hacks]})
        if len(plain) > 1:
            variants.append({"game": f"[{platform}] {title}",
                             "files": [m.get("fs_name") for m in plain]})
    internal = defaultdict(set)
    for rom in roms:
        if is_arcade(rom):
            internal[(platform_of(rom), str(rom.get("fs_name") or "").lower())].add(subfolder(rom))
    arcade_dupes = [{"file": f"[{p}] {n}", "subfolders": sorted(s)}
                    for (p, n), s in sorted(internal.items()) if len(s) > 1]
    by_title = defaultdict(set)
    for rom in roms:
        if not is_arcade(rom):
            by_title[fold(rom.get("name") or base_title(rom))].add(platform_of(rom))
    ports = [{"title": t, "platforms": sorted(p)} for t, p in sorted(by_title.items())
             if t and len(p) > 1]
    return {"variants": {"count": len(variants), "items": variants[:limit]},
            "translations_and_hacks": {"count": len(patched), "items": patched[:limit]},
            "arcade_internal": {"count": len(arcade_dupes), "items": arcade_dupes[:limit]},
            "cross_platform": {"count": len(ports), "items": ports[:limit]}}


def _regions(rom: dict) -> set[str]:
    found = {fold(r) for r in rom.get("regions") or []}
    for tag in re.findall(r"\(([^)]*)\)", str(rom.get("fs_name") or "")):
        found.update(fold(part) for part in tag.split(","))
    return found


def audit_hygiene(roms: list[dict], *, library_root: Path | None, limit: int = 500) -> dict:
    """PAL-only home console games, multi-disc problems and unidentified entries."""
    pal = []
    for rom in roms:
        if not HOME_50_60.intersection(platform_keys(rom)):
            continue
        regions = _regions(rom)
        if regions & _PAL_ONLY and not regions & _NTSC:
            pal.append(list_line(rom))
    flat_discs, broken = [], []
    for rom in roms:
        name = str(rom.get("fs_name") or "")
        if _DISC.search(name) and not rom.get("has_multiple_files"):
            flat_discs.append(list_line(rom))
        if library_root is None or not rom.get("has_multiple_files"):
            continue
        folder = rom_source_path(Path(library_root), rom)
        if folder is None or not folder.is_dir():
            continue
        for sheet in list(folder.rglob("*.m3u")) + list(folder.rglob("*.cue")):
            try:
                text = sheet.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            refs = ([ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
                    if sheet.suffix.lower() == ".m3u" else
                    _cue_files(text))
            gone = [r for r in refs if not (sheet.parent / r).exists()]
            if gone:
                broken.append({"file": sheet.relative_to(library_root).as_posix(), "missing": gone[:10]})
    unidentified = [list_line(r) for r in roms
                    if r.get("is_unidentified") or r.get("is_identified") is False]
    return {"pal_only": {"count": len(pal), "items": pal[:limit]},
            "loose_disc_files": {"count": len(flat_discs), "items": flat_discs[:limit]},
            "broken_playlists": {"count": len(broken), "items": broken[:limit]},
            "unidentified": {"count": len(unidentified), "items": unidentified[:limit]}}
