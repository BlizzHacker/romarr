"""Turn a staged cue/bin set or ISO into a CHD or RVZ before a repair publishes it.

A repair replaces one disc image with a verified release. When the file it
replaces is a CHD and the release arrived as a cue sheet with its tracks, or
as an ISO, the library should keep its format: the set is converted to CHD
where it was staged (a cue sheet to a CD CHD; an ISO to a DVD CHD when it
replaces one or is too large for a CD, otherwise to a CD CHD), by the
operator's Compressatorium (chdman), through the same plan and run the
Conversion page uses. A GameCube ISO replacing an RVZ becomes an RVZ the same
way, by Compressatorium's dolphin-tool. That run restores the converted file
and compares every byte with the download before it publishes anything. The
caller then checks the file's RetroAchievements hash again, and publishes it
alone.

When nothing can convert it (no Compressatorium, its tool unavailable, a set
the planner will not take, or a run that fails), the set is filed as it was
delivered and the reason is kept, so History can say so. Nothing here deletes
or overwrites a file outside the staging folder it is given.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import format_convert, format_plan
from .format_scan import KIND_CUE, KIND_ISO

#: The CD and DVD formats the planner makes with chdman's createcd and createdvd.
CHD_CD = "chd-cd"
CHD_DVD = "chd-dvd"
#: Dolphin's GameCube format, which the planner makes with dolphin-tool.
RVZ = "rvz"
#: Each target's Compressatorium tool, and what History calls the result and the tool.
_TOOLS = {CHD_CD: ("chdman", "CHD", "chdman"), CHD_DVD: ("chdman", "CHD", "chdman"),
          RVZ: ("dolphin", "RVZ", "dolphin-tool")}
#: The platforms whose library format a replacement keeps, by the replaced file's suffix.
_KEPT = {".chd": "chd", ".rvz": "rvz"}
_KEPT_PLATFORMS = {"rvz": frozenset({"ngc"})}
#: Where the converted file is written, inside the staged set's folder.
OUTPUT_FOLDER = ".romarr-chd"


@dataclass(frozen=True)
class Converted:
    """What a conversion did: the CHD to publish, or None and why not."""

    path: Path | None
    detail: str
    manifest: str = ""


def kept_format(platform: str, replaces: str, discs: frozenset[str] | set[str]) -> str:
    """The format ("chd" or "rvz") a release for `platform` replacing `replaces` should become, or ""."""
    kept = _KEPT.get(Path(str(replaces or "")).suffix.lower(), "")
    if platform not in discs or not kept or platform not in _KEPT_PLATFORMS.get(kept, {platform}):
        return ""
    return kept


def wants_chd(platform: str, replaces: str, discs: frozenset[str] | set[str]) -> bool:
    """Whether a release for `platform` replacing `replaces` should become a CHD."""
    return kept_format(platform, replaces, discs) == "chd"


def convert_set(folder: Path, platform: str, client: Any, manifest_dir: Path | str, *,
                target: str = CHD_CD, romarr_version: str = "",
                job_timeout: int = format_convert.DEFAULT_JOB_TIMEOUT,
                poll_interval: int = format_convert.DEFAULT_POLL_INTERVAL) -> Converted:
    """Convert the one cue/bin set or ISO staged in `folder` to a CHD or RVZ inside it, of `target` format."""
    tool, label, program = _TOOLS[target]
    if client is None:
        return Converted(None, "no Compressatorium is configured")
    # None is an unknown list (a service older than /api/tools, or one that
    # refused it): the job is submitted anyway, and the service answers it.
    tools = client.available_tools()
    if tools is not None and tool not in tools:
        return Converted(None, f"Compressatorium's {program} is unavailable")
    folder = Path(folder)
    plan = format_plan.plan(folder, platform=platform, output_dir=folder / OUTPUT_FOLDER,
                            available_tools=tools, format_override=target)
    images = [item for item in plan.items if item.kind in (KIND_CUE, KIND_ISO)]
    if len(plan.items) != 1 or len(images) != 1:
        return Converted(None, f"expected one cue sheet and its tracks, or one ISO, found "
                               f"{len(plan.items)} image(s)")
    item = images[0]
    if item.status != format_plan.READY:
        return Converted(None, f"the set cannot be converted: {item.reason or item.status}")
    try:
        report = format_convert.run_plan(plan, client, manifest_dir, only=[item.source],
                                         romarr_version=romarr_version,
                                         job_timeout=job_timeout, poll_interval=poll_interval)
    except (OSError, RuntimeError, ValueError) as exc:
        # The service or the run's own bookkeeping (its manifest) failed; the
        # checked set is filed as delivered instead.
        return Converted(None, f"the conversion failed: {exc}")
    if report.error:
        return Converted(None, report.error, report.manifest)
    done = next((run for run in report.items if run.source == item.source), None)
    if done is None or done.status != "verified" or not done.output:
        why = (done.error or done.status) if done is not None else "no result"
        return Converted(None, f"the conversion failed: {why}", report.manifest)
    output = Path(done.output)
    try:
        inside = output.resolve(strict=True).is_relative_to(folder.resolve(strict=True))
    except OSError:
        inside = False
    if not inside or not output.is_file() or output.is_symlink():
        return Converted(None, "the converted file is not where it was written", report.manifest)
    source = "cue/bin" if item.kind == KIND_CUE else "ISO"
    return Converted(output, f"converted to {label} by {program} ({done.mode}); "
                             f"restored, it matches the {source} byte for byte", report.manifest)
