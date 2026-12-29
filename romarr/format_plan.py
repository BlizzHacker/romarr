"""The read-only half of conversion: what *would* happen, and why.

`plan` answers, for a folder, a platform and a player: which format each
source should become, what ROMarr cannot do and the reason, which companion
files and playlists are affected, and roughly what the library would save.
It writes nothing and needs no running service; given the service's tool list
it also says which jobs could start now.

A result is never silent. Every item ends in one of:

  * ``ready``          -- ROMarr can convert it, with this mode and tool;
  * ``keep``           -- the player reads it as it is; nothing to do;
  * ``already-target`` -- it is already in a format the player reads;
  * ``restore``        -- the player needs a plain file and this one is
                          compressed: restore it (the Decompress batch);
  * ``blocked``        -- it could be converted but something in the way must
                          be fixed first (an output already exists, the tool is
                          unavailable);
  * ``unsupported``    -- ROMarr or its tools cannot do it, with a code and
                          the reason in plain words.

Sizes are real for the input and *estimated* for the output: the typical range
for the format. The real figure is known only after a conversion, and the plan
says so rather than quoting one number as if it were measured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .compressatorium import UNAVAILABLE_REASON
from .format_catalog import (
    FORMATS, Format, default_player, formats_of, output_extension, players_for,
    upstream,
)
from .format_scan import (
    KIND_3DS, KIND_CARTRIDGE, KIND_COMPRESSED, KIND_CUE, KIND_GDI, KIND_ISO, KIND_RAW_CD,
    KIND_SWITCH, KIND_UNSUPPORTED, KIND_WUD, DiscSet, ScanResult, SourceUnit,
    infer_platform, scan,
)

READY = "ready"
KEEP = "keep"
ALREADY = "already-target"
RESTORE = "restore"
BLOCKED = "blocked"
UNSUPPORTED = "unsupported"

#: A CD holds about 703 MiB; a disc image larger than this is DVD media.
CD_LIMIT_BYTES = 737_280_000

#: Which source kinds each target format can be made from.
ACCEPTS: dict[str, frozenset[str]] = {
    "chd-cd": frozenset({KIND_CUE, KIND_ISO, KIND_RAW_CD}),
    "chd-dvd": frozenset({KIND_ISO}),
    "chd-gd": frozenset({KIND_GDI}),
    "rvz": frozenset({KIND_ISO}), "wia": frozenset({KIND_ISO}),
    "gcz": frozenset({KIND_ISO}), "cso": frozenset({KIND_ISO}),
    "zso": frozenset({KIND_ISO}), "zar": frozenset({KIND_ISO}),
    "xiso": frozenset({KIND_ISO}), "wbfs": frozenset({KIND_ISO}),
    "z3ds": frozenset({KIND_3DS}), "nsz": frozenset({KIND_SWITCH}),
    "wux": frozenset({KIND_WUD}), "wua": frozenset({KIND_WUD}),
    "7z": frozenset({KIND_CARTRIDGE}), "zip": frozenset({KIND_CARTRIDGE}),
    "pbp": frozenset({KIND_CUE}),
}
#: Plain formats a source can already be: kind -> format ids.
PLAIN_OF: dict[str, frozenset[str]] = {
    KIND_SWITCH: frozenset({"nsp", "xci"}), KIND_ISO: frozenset({"iso"}),
}


@dataclass
class CompanionPlan:
    path: str
    role: str
    action: str


@dataclass
class PlanItem:
    """One source unit and what the plan says about it."""

    source: str
    platform: str
    player: str
    kind: str
    status: str
    action: str = ""
    format: str = ""
    mode: str = ""
    tool: str = ""
    tool_ready: bool | None = None
    restore_mode: str = ""
    expected_output: str = ""
    payload: list[str] = field(default_factory=list)
    input_bytes: int = 0
    estimated_output_bytes: tuple[int, int] = (0, 0)
    estimated_saving_bytes: tuple[int, int] = (0, 0)
    verification: str = ""
    cleanup_possible: bool = False
    companions: list[CompanionPlan] = field(default_factory=list)
    playlist: str = ""
    code: str = ""
    reason: str = ""
    warnings: list[str] = field(default_factory=list)
    alternatives: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "source": self.source, "platform": self.platform,
            "player": self.player, "kind": self.kind, "status": self.status,
            "action": self.action, "format": self.format, "mode": self.mode,
            "tool": self.tool, "tool_ready": self.tool_ready,
            "expected_output": self.expected_output, "payload": self.payload,
            "input_bytes": self.input_bytes,
            "estimated_output_bytes": list(self.estimated_output_bytes),
            "estimated_saving_bytes": list(self.estimated_saving_bytes),
            "verification": self.verification,
            "cleanup_possible": self.cleanup_possible,
            "companions": [vars(c) for c in self.companions],
            "playlist": self.playlist, "code": self.code, "reason": self.reason,
            "warnings": self.warnings, "alternatives": self.alternatives,
        }


@dataclass
class Plan:
    root: str
    platform: str
    player: str
    items: list[PlanItem] = field(default_factory=list)
    sets: list[dict] = field(default_factory=list)
    recommendation: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    scan: ScanResult | None = field(default=None, repr=False)
    # ``unit`` objects stay out of the report; the executor needs them.
    units: dict[str, SourceUnit] = field(default_factory=dict, repr=False)

    def totals(self) -> dict:
        by_status: dict[str, int] = {}
        by_code: dict[str, int] = {}
        low = high = total = 0
        for item in self.items:
            by_status[item.status] = by_status.get(item.status, 0) + 1
            if item.status == UNSUPPORTED:
                by_code[item.code] = by_code.get(item.code, 0) + 1
            if item.status == READY:
                total += item.input_bytes
                low += item.estimated_saving_bytes[0]
                high += item.estimated_saving_bytes[1]
        return {"items": len(self.items), "by_status": by_status,
                "unsupported_by_code": by_code, "convertible_bytes": total,
                "estimated_saving_bytes": [low, high],
                "estimate_basis": "typical range for each format; the real "
                                  "figure is known only after converting"}

    def to_dict(self) -> dict:
        return {
            "root": self.root, "platform": self.platform, "player": self.player,
            "recommendation": self.recommendation, "totals": self.totals(),
            "items": [item.to_dict() for item in self.items],
            "sets": self.sets, "notes": self.notes,
            "upstream": upstream(),
        }


# ------------------------------------------------------- recommendation --

def recommendation(platform: str, player: str = "") -> dict:
    """The format table for `platform`, for choosing a player before a scan."""
    players = players_for(platform)
    chosen = player or default_player(platform)
    table = []
    for key, spec in players.items():
        formats = []
        for fid in formats_of(spec):
            fmt = FORMATS[fid]
            formats.append({"id": fid, "label": fmt.label,
                            "recommended": fid in spec["formats"],
                            "supported": fmt.writable or fmt.plain,
                            "verifiable": not fmt.unverifiable and bool(fmt.restore_mode),
                            "why_not": fmt.unsupported or fmt.unverifiable})
        table.append({"player": key, "label": spec["label"],
                      "formats": formats, "basis": spec["basis"],
                      "note": spec["note"], "selected": key == chosen})
    return {"platform": platform, "player": chosen if chosen in players else "",
            "players": table}


# ----------------------------------------------------------------- plan --

def _new_item(unit: SourceUnit, platform: str, player: str) -> PlanItem:
    return PlanItem(str(unit.primary), platform, player, unit.kind, UNSUPPORTED,
                    payload=[str(p) for p in unit.payload],
                    input_bytes=unit.bytes, playlist=str(unit.playlist or ""))


def _unsupported(item: PlanItem, code: str, reason: str) -> PlanItem:
    item.status, item.code, item.reason = UNSUPPORTED, code, reason
    return item


def _pick_format(unit: SourceUnit, formats: list[str]) -> list[str]:
    """The player's formats that can be made from this unit, best first."""
    fits = [f for f in formats if unit.kind in ACCEPTS.get(f, frozenset())]
    # One CHD per disc type: a CD image under the size limit, otherwise DVD.
    if "chd-cd" in fits and "chd-dvd" in fits and unit.kind == KIND_ISO:
        keep = "chd-cd" if unit.bytes <= CD_LIMIT_BYTES else "chd-dvd"
        fits = [keep] + [f for f in fits if f not in ("chd-cd", "chd-dvd")]
    elif unit.kind == KIND_ISO and "chd-cd" in fits and unit.bytes > CD_LIMIT_BYTES:
        fits = [f for f in fits if f != "chd-cd"]
    return fits


def _final_path(source: Path, fmt: Format, out_dir: Path) -> Path | None:
    ext = output_extension(fmt, source)
    if not ext:
        return None
    target = out_dir / (source.stem + ext)
    if target == source:
        target = out_dir / f"{source.stem} ({fmt.label}){ext}"
    return target


def _estimate(item: PlanItem, fmt: Format) -> None:
    low, high = fmt.ratio
    size = item.input_bytes
    item.estimated_output_bytes = (int(size * low), int(size * high))
    item.estimated_saving_bytes = (size - item.estimated_output_bytes[1],
                                   size - item.estimated_output_bytes[0])


def _companions(unit: SourceUnit, spec: dict, same_dir: bool) -> list[CompanionPlan]:
    keep = set(spec.get("keep", ()))
    out = []
    for comp in unit.companions:
        if comp.role == "libcrypt":
            action = ("stays beside the output (same name)" if same_dir
                      else "copied beside the output")
            if "sbi" not in keep:
                action += "; this player does not need it, but it is harmless"
        elif comp.role in ("save", "patch", "cheat", "art", "info", "other"):
            action = "left untouched, and never deleted by cleanup"
        else:
            action = "left untouched"
        out.append(CompanionPlan(str(comp.path), comp.role, action))
    if unit.playlist:
        out.append(CompanionPlan(str(unit.playlist), "playlist",
                                 "a new playlist naming the converted files is written; "
                                 "the original is replaced only at cleanup"))
    return out


def _unit_item(unit: SourceUnit, platform: str, player: str, spec: dict,
               out_dir: Path, available: frozenset[str] | None,
               format_override: str) -> PlanItem:
    item = _new_item(unit, platform, player)
    if unit.kind == KIND_UNSUPPORTED:
        return _unsupported(item, "unsupported-image", unit.unsupported)
    if unit.problems:
        return _unsupported(item, "incomplete-set", "; ".join(unit.problems))
    formats = formats_of(spec)
    if format_override:
        if format_override not in formats:
            return _unsupported(item, "format-not-read",
                                f"{spec['label']} is not recorded as reading {format_override}")
        formats = [format_override]
    if unit.kind == KIND_COMPRESSED:
        return _compressed(item, unit, formats, spec)
    plain = PLAIN_OF.get(unit.kind, frozenset())
    if any(f in plain for f in formats):
        item.status, item.action = KEEP, "keep"
        item.reason = f"{spec['label']} reads it as it is"
        return item
    fits = _pick_format(unit, formats)
    if not fits:
        labels = ", ".join(FORMATS[f].label for f in formats)
        return _unsupported(item, "not-applicable",
                            f"{spec['label']} reads {labels}, which cannot be made "
                            f"from a {unit.kind} source")
    fmt = FORMATS[fits[0]]
    item.format, item.verification = fmt.id, _verification(fmt)
    item.alternatives = [_alt(FORMATS[f]) for f in fits[1:]]
    if not fmt.writable:
        item.alternatives = [a for a in item.alternatives if a["supported"]]
        return _unsupported(item, "no-tool", fmt.unsupported)
    return _ready(item, unit, fmt, spec, out_dir, available)


def _verification(fmt: Format) -> str:
    if fmt.unverifiable or not fmt.restore_mode:
        return "none: " + (fmt.unverifiable or "no restore path")
    return f"round trip: restore with {fmt.restore_mode} and compare every byte"


def _alt(fmt: Format) -> dict:
    return {"format": fmt.id, "label": fmt.label, "supported": fmt.writable,
            "reason": fmt.unsupported}


def _compressed(item: PlanItem, unit: SourceUnit, formats: list[str],
                spec: dict) -> PlanItem:
    families = {FORMATS[f].family for f in formats}
    plain = [f for f in formats if FORMATS[f].plain]
    if unit.family in families:
        item.status, item.action = ALREADY, "none"
        item.reason = f"already {unit.family.upper()}, which {spec['label']} reads"
        return item
    if plain:
        item.status, item.action = RESTORE, "restore"
        item.reason = (f"{spec['label']} needs a plain file and this is "
                       f"{unit.family.upper()}: restore it with Decompress")
        return item
    return _unsupported(
        item, "compressed-source",
        f"already {unit.family.upper()}; restore it first with Decompress, then "
        f"convert the plain image")


def _ready(item: PlanItem, unit: SourceUnit, fmt: Format, spec: dict,
           out_dir: Path, available: frozenset[str] | None) -> PlanItem:
    target = _final_path(unit.primary, fmt, out_dir)
    if target is None:
        return _unsupported(item, "extension",
                            f"{fmt.label} cannot be made from a "
                            f"{unit.primary.suffix} file")
    item.mode, item.tool, item.restore_mode = fmt.mode, fmt.tool, fmt.restore_mode
    item.expected_output = str(target)
    item.action = "convert"
    _estimate(item, fmt)
    if unit.kind == KIND_RAW_CD:
        item.verification = "round trip checks data bytes; original track layout is unknown"
        item.warnings.append("This is a possible single data track with no original cue sheet. "
                             "Select individually only after confirming the disc layout. "
                             "The original is kept and is not eligible for cleanup.")
        # The trial produces an additional file, not reclaimable space.
        item.estimated_saving_bytes = (0, 0)
    item.companions = _companions(unit, spec, out_dir == unit.primary.parent)
    if fmt.unverifiable or not fmt.restore_mode:
        item.warnings.append("output cannot be verified byte for byte, so cleanup "
                             "will refuse to remove the original: " +
                             (fmt.unverifiable or "no restore path"))
    if unit.kind == KIND_CUE and "MODE2/2336" in unit.track_modes:
        item.warnings.append("a MODE2/2336 track: check the CHD plays before trusting it")
    if any(c.role == "patch" for c in unit.companions):
        item.warnings.append("a patch file sits beside this ROM; it applies to the "
                             "original file, not the converted one")
    if fmt.tool == "nsz":
        item.warnings.append(UNAVAILABLE_REASON["nsz"])
    if target.exists():
        item.status, item.code = BLOCKED, "output-exists"
        item.reason = f"{target.name} already exists; nothing is overwritten"
        return item
    item.status = READY
    if available is not None:
        item.tool_ready = fmt.tool in available
        if not item.tool_ready:
            item.status, item.code = BLOCKED, "tool-unavailable"
            item.reason = (f"the {fmt.tool} tool is unavailable: " +
                           UNAVAILABLE_REASON.get(fmt.tool, "its prerequisites are missing"))
    item.cleanup_possible = unit.kind != KIND_RAW_CD and not (fmt.unverifiable or not fmt.restore_mode)
    return item


def _set_report(found: DiscSet, items: dict[str, PlanItem]) -> dict:
    problems = list(found.problems)
    members = [items[str(u.primary)] for u in found.discs if str(u.primary) in items]
    states = {m.status for m in members}
    if len(states) > 1 and states - {ALREADY, KEEP}:
        mixed = sorted(states)
        problems.append("the discs would not all convert (" + ", ".join(mixed) +
                        "); the playlist is not rewritten unless every disc is converted")
    suggestion = []
    if found.playlist is None and members:
        suggestion = [Path(m.expected_output or m.source).name for m in members]
    return {"title": found.title,
            "discs": [str(u.primary) for u in found.discs],
            "declared_total": found.declared_total,
            "playlist": str(found.playlist.path) if found.playlist else "",
            "problems": problems, "suggested_playlist": suggestion}


def plan(root: str | Path, *, platform: str = "", player: str = "",
         output_dir: str | Path | None = None,
         available_tools: frozenset[str] | None = None,
         format_override: str = "") -> Plan:
    """Preview converting `root` for `platform` and `player`. Writes nothing."""
    base = Path(root)
    found = scan(base)
    out_root = Path(output_dir) if output_dir else None
    result = Plan(str(base), platform, player, scan=found)
    if not base.is_dir():
        result.notes.append(f"{base} is not a folder")
        return result
    if platform:
        platform = infer_platform(base, base, platform)
        if not platform:
            result.notes.append("ROMarr does not know that platform")
        result.platform = platform
    result.recommendation = recommendation(platform, player) if platform else {}
    items: dict[str, PlanItem] = {}
    for unit in found.units:
        slug = platform or infer_platform(unit.primary, base)
        item = _plan_unit(unit, slug, player, out_root, available_tools,
                          format_override)
        result.items.append(item)
        result.units[str(unit.primary)] = unit
        items[item.source] = item
    result.sets = [_set_report(s, items) for s in found.sets]
    for set_info in result.sets:
        for problem in set_info["problems"]:
            result.notes.append(f"{set_info['title']}: {problem}")
    return result


def _plan_unit(unit: SourceUnit, slug: str, player: str, out_root: Path | None,
               available: frozenset[str] | None, override: str) -> PlanItem:
    out_dir = out_root or unit.primary.parent
    stub = _new_item(unit, slug, player)
    if unit.kind == KIND_UNSUPPORTED:
        return _unsupported(stub, "unsupported-image", unit.unsupported)
    if not slug:
        return _unsupported(stub, "platform-unknown",
                            "ROMarr cannot tell which platform this is; say which "
                            "(a folder named for it, or the platform field)")
    players = players_for(slug)
    if not players:
        return _unsupported(stub, "no-recommendation",
                            f"ROMarr has no recommended format for {slug}")
    chosen = player or default_player(slug)
    if chosen not in players:
        return _unsupported(stub, "unknown-player",
                            f"no recommendation for {chosen!r} on {slug}; known: "
                            + ", ".join(players))
    stub.player = chosen
    return _unit_item(unit, slug, chosen, players[chosen], out_dir, available,
                      override)
