"""Watching rom-converto's recommendations without adopting them blindly.

ROMarr's per-player format table (``format_recommendations.json``) was written
with reference to the "Recommended formats" section of rom-converto's
``docs/formats.md`` (DevYukine/rom-converto, MIT). That document changes when
a new emulator learns a format or an old one drops it. A recommendation that
changes upstream must not silently change what ROMarr tells an operator to do
to a library, because the result is a conversion that cannot be undone
cheaply. So the flow is:

  1. `parse_table` reads a copy of the upstream section;
  2. `diff` compares it with what ROMarr currently recommends;
  3. `validate` checks every change against what ROMarr can actually do: does
     the format exist here, can ROMarr write it, has a round trip been shown
     for it. A change with blockers is reported and goes nowhere.
  4. Promotion is a reviewed edit to the JSON file, naming the new upstream
     commit. Runtime never reads the network and never edits the table.

The checker (``scripts/check_format_recommendations.py``) runs steps 1-3 and
exits non-zero when upstream has moved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .format_catalog import FORMATS, load

#: What a recommendation cell may name, as ROMarr's format families.
FAMILIES = frozenset({
    "z3ds", "rvz", "wia", "gcz", "wua", "wux", "wbfs", "nsp", "xci", "nsz",
    "chd", "cso", "zso", "xiso", "zar", "pbp",
})
_FILLER = frozenset({
    "for", "emulation", "hardware", "playback", "storage", "and", "or", "the",
    "a", "iso", "with", "on", "real", "console", "use",
})
_ROWS = {
    "nintendo 3ds": "3ds", "gamecube / wii": "gc-wii", "wii u": "wiiu",
    "switch": "switch", "playstation": "psx", "playstation 2": "ps2",
    "psp": "psp", "saturn": "saturn", "dreamcast": "dc", "xbox": "xbox",
    "xbox 360": "xbox360", "laserdisc": "laserdisc",
}


@dataclass(frozen=True)
class Row:
    row: str
    console: str
    families: frozenset[str]
    unknown: frozenset[str] = frozenset()


@dataclass
class Change:
    row: str
    kind: str                 # added-row | removed-row | formats-changed
    detail: str
    added: frozenset[str] = frozenset()
    removed: frozenset[str] = frozenset()
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def promotable(self) -> bool:
        return not self.blockers

    def to_dict(self) -> dict:
        return {"row": self.row, "kind": self.kind, "detail": self.detail,
                "added": sorted(self.added), "removed": sorted(self.removed),
                "blockers": self.blockers, "warnings": self.warnings,
                "promotable": self.promotable}


def parse_table(markdown: str) -> dict[str, Row]:
    """The upstream "Recommended formats" table, keyed by row id."""
    section = re.split(r"^##\s+Recommended formats\s*$", markdown, maxsplit=1,
                       flags=re.MULTILINE | re.IGNORECASE)
    if len(section) < 2:
        return {}
    body = re.split(r"^##\s", section[1], maxsplit=1, flags=re.MULTILINE)[0]
    rows: dict[str, Row] = {}
    for line in body.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or not line.lstrip().startswith("|"):
            continue
        console = cells[0]
        if console.lower().startswith(("console", "---")) or set(console) <= {"-", ":", " "}:
            continue
        tokens = re.findall(r"[a-z0-9]+", re.sub(r"`[^`]*`", " ", cells[1].lower()))
        families = frozenset(t for t in tokens if t in FAMILIES)
        unknown = frozenset(t for t in tokens if t not in FAMILIES and t not in _FILLER)
        row = _ROWS.get(console.lower(), re.sub(r"[^a-z0-9]+", "-", console.lower()).strip("-"))
        rows[row] = Row(row, console, families, unknown)
    return rows


def current_rows() -> dict[str, frozenset[str]]:
    """What ROMarr recommends now, per upstream row (rom-converto-based entries only)."""
    rows: dict[str, set[str]] = {}
    for entry in load()["platforms"].values():
        for spec in entry["players"].values():
            if spec.get("basis") == "rom-converto" and spec.get("upstream_row"):
                rows.setdefault(spec["upstream_row"], set()).update(
                    FORMATS[f].family for f in spec["formats"])
    return {row: frozenset(f) for row, f in rows.items()}


def diff(candidate: dict[str, Row]) -> list[Change]:
    """Every difference between upstream's table and ROMarr's, unvalidated."""
    current = current_rows()
    declined = set(load().get("declined_rows", {}))
    changes: list[Change] = []
    for name, row in sorted(candidate.items()):
        if name in declined:
            continue
        if name not in current:
            changes.append(Change(name, "added-row",
                                  f"upstream recommends formats for {row.console}",
                                  added=row.families))
        elif row.families != current[name] or row.unknown:
            changes.append(Change(
                name, "formats-changed",
                f"{row.console}: {sorted(current[name])} -> {sorted(row.families)}",
                added=row.families - current[name],
                removed=current[name] - row.families))
    for name in sorted(set(current) - set(candidate)):
        changes.append(Change(name, "removed-row",
                              "upstream no longer lists this console",
                              removed=current[name]))
    return changes


def _validate_family(family: str) -> tuple[list[str], list[str]]:
    blockers: list[str] = []
    warnings: list[str] = []
    formats = [f for f in FORMATS.values() if f.family == family]
    if not formats:
        return [f"ROMarr has no {family} format"], warnings
    if not any(f.writable or f.plain for f in formats):
        blockers.append(f"ROMarr cannot write {family}: {formats[0].unsupported}")
    elif all(f.unverifiable or not f.restore_mode for f in formats if f.writable):
        if any(f.writable for f in formats):
            warnings.append(f"{family} output cannot be verified byte for byte, "
                            "so cleanup would refuse it")
    if family not in load().get("validated", {}):
        blockers.append(f"no round-trip evidence is recorded for {family}")
    return blockers, warnings


def validate(changes: list[Change], candidate: dict[str, Row] | None = None) -> list[Change]:
    """Fill in blockers: what stops each change from becoming a default."""
    for change in changes:
        for family in sorted(change.added):
            blockers, warnings = _validate_family(family)
            change.blockers.extend(blockers)
            change.warnings.extend(warnings)
        if change.removed:
            change.warnings.append(
                "upstream dropped " + ", ".join(sorted(change.removed)) +
                "; review before removing it from ROMarr's table")
        row = (candidate or {}).get(change.row)
        if row and row.unknown:
            change.blockers.append("unrecognised format words: " +
                                   ", ".join(sorted(row.unknown)))
    return changes


def check(markdown: str, commit: str = "") -> dict:
    """The whole check for one copy of upstream's document."""
    candidate = parse_table(markdown)
    recorded = load()["upstream"]["doc_commit"]
    changes = validate(diff(candidate), candidate)
    return {"recorded_commit": recorded, "checked_commit": commit,
            "rows_seen": len(candidate),
            "drift": bool(changes) or (bool(commit) and commit != recorded),
            "table_found": bool(candidate), "changes": [c.to_dict() for c in changes]}
