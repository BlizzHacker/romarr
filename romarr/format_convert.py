"""Running a plan: convert, prove it, and only then (separately) clean up.

The order is the whole design.

  1. **Convert** into a hidden staging folder beside the destination. Nothing
     is written under a final name yet, and nothing is overwritten, ever.
  2. **Verify** before anything else happens. The output is restored by the
     inverse mode into a second staging folder and every restored byte is
     compared with the source's. A format with no restore path is converted
     but marked unverifiable.
  3. **Publish** the verified output under its final name, no-clobber, and
     write a manifest recording what was done: the source files' identities
     and SHA-256, the output's SHA-256, the mode, and the tool versions.
  4. **Originals are never touched by a run.** Removing them is a separate,
     explicit `cleanup` on a recorded run. It re-reads the output, checks it
     still matches the manifest, checks each original is still the file that
     was verified, and removes only those -- never a companion file.

A failure at any step leaves the originals exactly where they were.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import library
from .compressatorium import COMPLETED, CompressatoriumClient
from .decompress import _delete_if_unchanged, _identity, _output_files
from .decompress_local import STAGING_PREFIX
from .format_catalog import FORMATS, upstream
from .format_plan import ALREADY, READY, Plan, PlanItem
from .path_guard import confined
from .format_scan import (
    KIND_CUE, KIND_GDI, KIND_RAW_CD, RAW_SECTOR_BYTES, SourceUnit, _cue_unit,
    open_raw_cd, raw_cd_sidecar, raw_cd_track_mode, raw_sector_matches,
)

log = logging.getLogger(__name__)

_RUN_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{6}\Z")
CHUNK = 1024 * 1024
#: Free space kept in reserve beyond what a conversion and its check need.
SPACE_MARGIN = 64 * 1024 * 1024
DEFAULT_JOB_TIMEOUT = 3 * 3600
DEFAULT_POLL_INTERVAL = 5


def sha256_files(paths: list[Path]) -> str:
    """One SHA-256 over these files read back to back, in the order given."""
    digest = hashlib.sha256()
    for path in paths:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(CHUNK), b""):
                digest.update(block)
    return digest.hexdigest()


def _restored_order(files: list[Path]) -> list[Path]:
    """The restored files in the order their own cue sheet reads them."""
    cues = [f for f in files if f.suffix.lower() == ".cue"]
    if len(cues) == 1:
        unit, _ = _cue_unit(cues[0])
        tracks = [p for p in unit.payload if p != cues[0]]
        if tracks and not unit.problems:
            return tracks
    data = [f for f in files if f.suffix.lower() not in (".cue", ".gdi")]
    return sorted(data, key=lambda p: p.name.lower())


def _source_order(unit: SourceUnit) -> list[Path]:
    """The source's data files in reading order (sheet excluded)."""
    if unit.kind in (KIND_CUE, KIND_GDI):
        return [p for p in unit.payload if p != unit.primary]
    return list(unit.payload)


@dataclass
class RunItem:
    source: str
    status: str = "pending"   # pending|verified|unverified|failed|blocked|skipped|already-target
    format: str = ""
    mode: str = ""
    tool: str = ""
    job_id: str = ""
    output: str = ""
    output_bytes: int = 0
    output_sha256: str = ""
    payload: list[dict] = field(default_factory=list)
    payload_sha256: str = ""
    restored_sha256: str = ""
    verification: dict = field(default_factory=dict)
    cleanup: dict = field(default_factory=dict)
    error: str = ""

    def to_dict(self) -> dict:
        return dict(vars(self))


@dataclass
class RunReport:
    run_id: str
    created: str
    root: str
    platform: str
    player: str
    tools: dict = field(default_factory=dict)
    items: list[RunItem] = field(default_factory=list)
    playlists: list[dict] = field(default_factory=list)
    error: str = ""
    manifest: str = ""

    def to_dict(self) -> dict:
        counts: dict[str, int] = {}
        for item in self.items:
            counts[item.status] = counts.get(item.status, 0) + 1
        return {
            "schema": 1, "run_id": self.run_id, "created": self.created,
            "root": self.root, "platform": self.platform, "player": self.player,
            "tools": self.tools, "counts": counts, "error": self.error,
            "manifest": self.manifest, "playlists": self.playlists,
            "items": [i.to_dict() for i in self.items],
            "originals": "untouched: cleanup is a separate, explicit step",
        }


# ----------------------------------------------------------------- tools --

def tool_record(client: Any, romarr_version: str = "") -> dict:
    """What is recorded about the tools behind a run.

    Compressatorium reports its own version and which tools are ready, not the
    version of each tool inside it; that gap is recorded as such rather than
    left blank, so nobody reads a missing number as a number.
    """
    health = {}
    try:
        health = client.health() or {}
    except Exception as exc:  # a status probe must never end a run
        log.warning("format run: health check failed: %s", exc.__class__.__name__)
    available = client.available_tools()
    return {
        "romarr": romarr_version or "unknown",
        "compressatorium": {
            "version": str(health.get("version") or "unknown"),
            "ready_tools": sorted(available) if available is not None else None,
            "per_tool_versions": "not reported by the service",
        },
        "recommendations": {"source": upstream()["repo"],
                            "doc_commit": upstream()["doc_commit"],
                            "release": upstream()["release"]},
    }


# ------------------------------------------------------------------- run --

def _run_id() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:6]


def _payload_record(unit: SourceUnit) -> tuple[list[dict], str]:
    """Each payload file's identity and hash, and the digest of the data in
    reading order -- both from one read of each file."""
    data = {p for p in _source_order(unit)}
    combined = hashlib.sha256()
    rows = []
    for path in unit.payload:
        single = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(CHUNK), b""):
                single.update(block)
                if path in data:
                    combined.update(block)
        rows.append({"path": str(path), "size": path.stat().st_size,
                     "sha256": single.hexdigest(), "identity": _identity(path)})
    return rows, combined.hexdigest()


def _wait_one(client: Any, job_id: str, timeout: int, poll: int):
    return client.wait_for_jobs([job_id], timeout=timeout, poll_interval=poll).get(job_id)


def _checked_job_path(path: Path, destination: Path, root: Path, *,
                      allow_dir: bool = False) -> Path:
    """Check a service-reported path against the requested, pinned directory."""
    path = path.absolute()
    relative = next((path.relative_to(base) for base in (destination, root)
                     if path.is_relative_to(base)), None)
    if (relative is None or ".." in relative.parts
            or path.resolve(strict=True) != root / relative):
        raise ValueError("service output escapes its staging directory or traverses a link")
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) and not (allow_dir and stat.S_ISDIR(mode)):
        raise ValueError("service output is not a regular file or directory")
    return path


# The path and identity captured before the service runs, kept through restore.
_JobLocation = tuple[Path, Path, os.stat_result]


def _job_location_unchanged(location: _JobLocation) -> bool:
    """Check the originally requested directory still has its pinned identity."""
    destination, root, identity = location
    return (not destination.is_symlink() and destination.resolve(strict=True) == root
            and os.path.samestat(root.stat(), identity))


def _job(client: Any, *, source: Path, mode: str, out_dir: Path, timeout: int,
         poll: int) -> tuple[str, list[Path], str, _JobLocation | None]:
    """Run one service job: (job id, confined output files, error, location)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    destination = out_dir.absolute()
    root = destination.resolve(strict=True)
    if destination.is_symlink() or not root.is_dir():
        return "", [], "the staging destination is not a regular directory", None
    location = (destination, root, root.stat())
    submitted = client.submit_job(file_path=str(source), mode=mode,
                                  output_dir=str(out_dir), duplicate_action="skip")
    if not submitted.job_id:
        return "", [], submitted.error or "submission failed", None
    done = _wait_one(client, submitted.job_id, timeout, poll)
    if done is None or done.status != COMPLETED:
        why = (done.error if done is not None else "") or \
            f"job ended as {getattr(done, 'status', 'vanished')!r}"
        return submitted.job_id, [], why, None
    if not done.output_path:
        return submitted.job_id, [], "the job wrote no files", None
    try:
        if not _job_location_unchanged(location):
            raise ValueError("the staging destination changed")
        reported = _checked_job_path(Path(done.output_path), destination, root,
                                     allow_dir=True)
        # Validate directory entries before _output_files can read a cue sheet.
        # Its existing expansion also handles track files beside a reported cue.
        entries: list[str] = []
        if reported.is_dir():
            for child in sorted(reported.rglob("*")):
                child = _checked_job_path(child, destination, root, allow_dir=True)
                if child.is_file():
                    entries.append(str(child))
            if not entries:
                return submitted.job_id, [], "the job wrote no files", None
        files = [_checked_job_path(Path(p), destination, root)
                 for p in _output_files(str(reported), tuple(entries))]
    except (OSError, RuntimeError, ValueError):
        return submitted.job_id, [], "the service reported an invalid or unreadable output path", None
    return submitted.job_id, files, "" if files else "the job wrote no files", location


def _check_staged_output(path: Path, location: _JobLocation,
                         expected_identity: list[int]) -> None:
    """Refuse paths or files that changed since the completed create job."""
    destination, root, _ = location
    try:
        if not _job_location_unchanged(location):
            raise ValueError("the staging destination changed")
        _checked_job_path(path, destination, root)
        if _identity(path) != expected_identity:
            raise ValueError("the staged file changed")
    except (OSError, RuntimeError, ValueError) as exc:
        raise OSError("the staged conversion output changed; it was not published") from exc


def _space_error(out_dir: Path, needed: int) -> str:
    try:
        free = shutil.disk_usage(out_dir).free
    except OSError as exc:
        return f"cannot check free space in {out_dir}: {exc}"
    if free < needed + SPACE_MARGIN:
        return (f"not enough free space in {out_dir}: need about {needed} bytes "
                f"for the output and its check, {free} free")
    return ""


def _explain(message: str) -> str:
    """Add the usual cause when a service could not write where it was told to."""
    lowered = message.lower()
    if "permission denied" in lowered or "could not open output file" in lowered:
        return (message + " -- the service could not write beside the source. "
                "Run it as the same user as ROMarr (its PUID and PGID) so it can "
                "write into the folders ROMarr creates.")
    return message


def _stage_raw_cd(unit: SourceUnit, staging: Path) -> tuple[Path, list[dict], str]:
    """Copy a coherent raw data track and make a temporary one-track cue.

    Nothing is written beside the original. The generated cue is an assumption
    for a trial, not the missing original TOC. Check the entire copied track
    before submitting it, and preserve the source identity and exact digest.
    """
    path = unit.primary
    identity = _identity(path)
    if identity is None or identity[2] != unit.bytes or raw_cd_sidecar(path):
        raise OSError("raw CD image or its associated files changed; preview again")
    folder = staging / "source"
    folder.mkdir(mode=0o700)
    data = folder / "track.bin"
    cue = folder / "track.cue"
    digest = hashlib.sha256()
    with open_raw_cd(path) as original:
        st = os.fstat(original.fileno())
        actual = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
        if actual != identity:
            raise OSError("raw CD image changed; preview again")

        def read_at(offset, length):
            original.seek(offset)
            return original.read(length)

        mode = raw_cd_track_mode(path.suffix, st.st_size, read_at)
        if not mode or (mode,) != unit.track_modes:
            raise OSError("raw CD data layout changed or is no longer supported")
        original.seek(0)
        with data.open("xb") as copy:
            for index in range(st.st_size // RAW_SECTOR_BYTES):
                sector = original.read(RAW_SECTOR_BYTES)
                if not raw_sector_matches(sector, index, mode):
                    raise OSError("raw CD has mixed, missing or noncontiguous data sectors; "
                                  "the original cue sheet is required")
                digest.update(sector)
                copy.write(sector)
        if original.read(1) or _identity(path) != identity or raw_cd_sidecar(path):
            raise OSError("raw CD image or its associated files changed; preview again")
    cue.write_text(f'FILE "track.bin" BINARY\n  TRACK 01 {mode}\n'
                   "    INDEX 01 00:00:00\n", encoding="ascii")
    checksum = digest.hexdigest()
    return cue, [{"path": str(path), "size": identity[2], "identity": identity,
                  "sha256": checksum}], checksum


def _convert_item(item: PlanItem, unit: SourceUnit, client: Any, timeout: int,
                  poll: int) -> RunItem:
    fmt = FORMATS[item.format]
    run = RunItem(item.source, format=fmt.id, mode=item.mode, tool=item.tool)
    final = Path(item.expected_output)
    out_dir = final.parent
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        run.status, run.error = "failed", str(exc)
        return run
    problem = _space_error(out_dir, (3 if unit.kind == KIND_RAW_CD else 2) * item.input_bytes)
    if problem:
        run.status, run.error = "blocked", problem
        return run
    staging = out_dir / f"{STAGING_PREFIX}convert-{uuid.uuid4().hex[:8]}"
    staging_created = unit.kind != KIND_RAW_CD
    try:
        if unit.kind == KIND_RAW_CD:
            staging.mkdir(mode=0o700)
            staging_created = True
            source, run.payload, run.payload_sha256 = _stage_raw_cd(unit, staging)
        else:
            source = unit.primary
            run.payload, run.payload_sha256 = _payload_record(unit)
        run.job_id, files, error, location = _job(
            client, source=source, mode=item.mode, out_dir=staging / "out",
            timeout=timeout, poll=poll)
        if error or len(files) != 1 or location is None:
            run.status = "failed"
            run.error = _explain(error or f"expected one output file, got {len(files)}")
            return run
        output = files[0]
        output_identity = _identity(output)
        if output_identity is None:
            raise OSError("the staged conversion output disappeared")
        _check_staged_output(output, location, output_identity)
        # Only modes that make a second service call need a pre-restore hash.
        # The output hash already recorded at publication doubles as its
        # post-restore comparison, so unverifiable formats are not rehashed.
        before_restore = (sha256_files([output])
                          if fmt.restore_mode and not fmt.unverifiable else None)
        _check_staged_output(output, location, output_identity)
        _verify(run, fmt, output, staging / "check", client, timeout, poll)
        if run.status == "failed":
            return run
        try:
            _check_staged_output(output, location, output_identity)
            output_sha256 = sha256_files([output])
            if before_restore is not None and output_sha256 != before_restore:
                raise OSError("the staged conversion output changed during restoration; "
                              "it was not published")
            _check_staged_output(output, location, output_identity)
        except OSError as exc:
            run.status, run.error = "failed", str(exc)
            run.verification.update({"ok": False, "detail": str(exc)})
            return run
        if unit.kind == KIND_RAW_CD:
            # Byte-for-byte restoration cannot prove the assumed missing TOC.
            run.status = "unverified"
            run.verification["data_bytes_match"] = run.verification["ok"]
            run.verification["ok"] = False
            run.verification["detail"] = ("restored data bytes match; original disc layout "
                                          "is unknown, so cleanup must retain the image")
        _publish(run, output, final, output_identity[2], output_sha256)
    except OSError as exc:
        run.status, run.error = "failed", str(exc)
    finally:
        if staging_created:
            shutil.rmtree(staging, ignore_errors=True)
    return run


def _verify(run: RunItem, fmt, output: Path, check_dir: Path, client: Any,
            timeout: int, poll: int) -> None:
    """Restore `output` and compare it with the source, byte for byte."""
    if fmt.unverifiable or not fmt.restore_mode:
        run.status = "unverified"
        run.verification = {"method": "none", "ok": False,
                            "detail": fmt.unverifiable or "no restore path"}
        return
    _, restored, error, _ = _job(client, source=output, mode=fmt.restore_mode,
                                 out_dir=check_dir, timeout=timeout, poll=poll)
    if error:
        run.status, run.error = "failed", f"verification could not restore it: {_explain(error)}"
        run.verification = {"method": "round-trip", "ok": False, "detail": error}
        return
    run.restored_sha256 = sha256_files(_restored_order(restored))
    ok = run.restored_sha256 == run.payload_sha256
    run.verification = {"method": "round-trip", "ok": ok,
                        "detail": "restored bytes match the source" if ok else
                                  "restored bytes differ from the source"}
    run.status = "verified" if ok else "failed"
    if not ok:
        run.error = "the output does not restore to the original; it was discarded"


def _publish(run: RunItem, staged: Path, final: Path,
             output_bytes: int, output_sha256: str) -> None:
    """Publish a checked output under its final name without overwriting."""
    try:
        library.publish_staged(staged, final, overwrite=False)
    except FileExistsError:
        run.status, run.error = "failed", f"{final.name} appeared while converting; nothing overwritten"
        return
    run.output = str(final)
    run.output_bytes = output_bytes
    run.output_sha256 = output_sha256
    run.cleanup = {"eligible": run.status == "verified",
                   "reason": "" if run.status == "verified" else
                             "verification did not pass: " + run.verification.get("detail", "")}


def run_plan(plan: Plan, client: CompressatoriumClient, manifest_dir: str | Path, *,
             only: list[str] | None = None, romarr_version: str = "",
             create_playlists: bool = False,
             job_timeout: int = DEFAULT_JOB_TIMEOUT,
             poll_interval: int = DEFAULT_POLL_INTERVAL) -> RunReport:
    """Convert and verify every ready item in `plan`. Originals stay put."""
    report = RunReport(_run_id(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       plan.root, plan.platform, plan.player)
    if not client.reachable():
        report.error = "the conversion service is not reachable; nothing was converted"
        return report
    report.tools = tool_record(client, romarr_version)
    wanted = set(only) if only is not None else None
    for item in plan.items:
        if wanted is not None and item.source not in wanted:
            continue
        if item.status == ALREADY:
            report.items.append(RunItem(item.source, status="already-target"))
        elif item.status != READY:
            report.items.append(RunItem(item.source, status="skipped",
                                        error=f"{item.status}: {item.reason}"))
        elif item.kind == KIND_RAW_CD and wanted is None:
            report.items.append(RunItem(item.source, status="skipped",
                                        error="raw CD trial requires explicit source selection"))
        else:
            report.items.append(_convert_item(item, plan.units[item.source], client,
                                              job_timeout, poll_interval))
    report.playlists = _write_playlists(plan, report, create_playlists)
    report.manifest = _save(report, Path(manifest_dir))
    return report


# ------------------------------------------------------------- playlists --

def _write_playlists(plan: Plan, report: RunReport, create_missing: bool) -> list[dict]:
    by_source = {i.source: i for i in report.items}
    written = []
    for info in plan.sets:
        members = [by_source.get(d) for d in info["discs"]]
        if not members or any(m is None for m in members):
            continue
        if info.get("playlist") and info.get("problems"):
            written.append({"set": info["title"], "written": "",
                            "reason": "original playlist has unresolved entries"})
            continue
        if any(m.status not in ("verified", "already-target") for m in members):
            written.append({"set": info["title"], "written": "",
                            "reason": "not every disc converted and verified"})
            continue
        original = Path(info["playlist"]) if info["playlist"] else None
        if original is None and not create_missing:
            continue
        outputs = [Path(m.output or m.source) for m in members]
        base = original or Path(info["discs"][0]).parent / f"{info['title']}.m3u"
        target = base.with_name(f"{base.stem}{outputs[0].suffix}.m3u")
        written.append(_write_one(info, original, target, outputs))
    return written


def _write_one(info: dict, original: Path | None, target: Path,
               outputs: list[Path]) -> dict:
    lines = [os.path.relpath(p, target.parent).replace(os.sep, "/") for p in outputs]
    staged = target.with_name(f".{target.name}.{uuid.uuid4().hex[:6]}.part")
    try:
        staged.write_text("\n".join(lines) + "\n", encoding="utf-8")
        library.publish_staged(staged, target, overwrite=False)
    except FileExistsError:
        return {"set": info["title"], "written": "", "reason": f"{target.name} exists"}
    except OSError as exc:
        return {"set": info["title"], "written": "", "reason": str(exc)}
    finally:
        staged.unlink(missing_ok=True)
    return {"set": info["title"], "written": str(target),
            "replaces": str(original) if original else "",
            "members": list(info["discs"]),
            "original_identity": _identity(original) if original else None,
            "entries": lines}


# ------------------------------------------------------------- manifests --

def _save(report: RunReport, directory: Path) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{report.run_id}.json"
    _write_json(path, report.to_dict())
    return str(path)


def _write_json(path: Path, data: dict) -> None:
    part = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.part")
    part.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(part, path)


def _manifest_path(manifest_dir: str | Path, run_id: str) -> Path | None:
    """The manifest file for `run_id`, kept inside `manifest_dir`, or None.

    A run id names a file, so it must look like one ROMarr issued and, once
    joined to the folder, still resolve inside it.
    """
    if not _RUN_ID.fullmatch(str(run_id or "")):
        return None
    folder = str(manifest_dir)
    try:
        return Path(confined(os.path.join(folder, f"{run_id}.json"), [folder]))
    except ValueError:
        return None


def load_run(manifest_dir: str | Path, run_id: str) -> dict | None:
    """A recorded run, or None."""
    path = _manifest_path(manifest_dir, run_id)
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def list_runs(manifest_dir: str | Path) -> list[dict]:
    """Summaries of recorded runs, newest first."""
    out = []
    for path in sorted(Path(manifest_dir).glob("*.json"), reverse=True):
        data = load_run(manifest_dir, path.stem)
        if data:
            out.append({k: data.get(k) for k in ("run_id", "created", "root",
                                                 "platform", "player", "counts")})
    return out


# --------------------------------------------------------------- cleanup --

def cleanup(manifest_dir: str | Path, run_id: str, *, authorize: bool = False,
            only: list[str] | None = None, roots: list[str] | None = None) -> dict:
    """Remove the originals of a run's verified items. Needs `authorize=True`.

    Nothing is removed unless the operator says so in so many words. Even then
    each item is checked again: the output must still be the file that was
    verified, and every original must still be the file that was converted. A
    companion file is never removed. With `roots`, a file outside those folders
    is never removed either, whatever a manifest says.
    """
    if authorize is not True:
        return {"ok": False, "error": "cleanup removes original files and needs "
                                      "explicit authorization (authorize: true)"}
    data = load_run(manifest_dir, run_id)
    if data is None:
        return {"ok": False, "error": "no such run"}
    wanted = set(only) if only is not None else None
    results = []
    for item in data["items"]:
        if wanted is not None and item["source"] not in wanted:
            continue
        results.append(_cleanup_item(item, roots))
    playlists = _replace_playlists(data, roots)
    data["cleanup_log"] = data.get("cleanup_log", []) + [
        {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
         "results": results, "playlists": playlists}]
    _write_json(_manifest_path(manifest_dir, run_id), data)
    return {"ok": True, "run_id": run_id, "results": results, "playlists": playlists}


def _inside(path: str, roots: list[str] | None) -> bool:
    if roots is None:
        return True
    try:
        confined(path, roots)
    except ValueError:
        return False
    return True


def _cleanup_item(item: dict, roots: list[str] | None = None) -> dict:
    source = item["source"]
    if item.get("status") != "verified" or not item.get("cleanup", {}).get("eligible"):
        why = item.get("cleanup", {}).get("reason") or f"status is {item.get('status')}"
        return {"source": source, "status": "kept", "reason": why}
    if item.get("cleanup", {}).get("done"):
        return {"source": source, "status": "kept", "reason": "already cleaned up"}
    output = Path(item["output"])
    outside = [r["path"] for r in item["payload"] if not _inside(r["path"], roots)]
    if outside or not _inside(item["output"], roots):
        return {"source": source, "status": "kept",
                "reason": "a file in the manifest is outside the configured folders"}
    try:
        if sha256_files([output]) != item["output_sha256"]:
            return {"source": source, "status": "kept",
                    "reason": "the output has changed since it was verified"}
    except OSError as exc:
        return {"source": source, "status": "kept", "reason": f"output unreadable: {exc}"}
    removed, problems = [], []
    for row in item["payload"]:
        path = Path(row["path"])
        outcome = _delete_if_unchanged(path, row["identity"])
        if outcome == "":
            removed.append(str(path))
        elif outcome != "missing":
            problems.append(outcome)
            break
    if problems:
        return {"source": source, "status": "partial" if removed else "kept",
                "removed": removed, "reason": "; ".join(problems)}
    item["cleanup"].update({"done": True, "removed": removed})
    return {"source": source, "status": "removed", "removed": removed}


def _replace_playlists(data: dict, roots: list[str] | None = None) -> list[dict]:
    """Point an original playlist at the converted files once every disc is done."""
    items = {i["source"]: i for i in data["items"]}
    out = []
    for pl in data.get("playlists", []):
        original = pl.get("replaces")
        if not pl.get("written") or not original:
            continue
        if not (_inside(original, roots) and _inside(pl["written"], roots)):
            out.append({"playlist": original, "status": "kept",
                        "reason": "outside the allowed library roots"})
            continue
        pending = [m for m in pl.get("members", [])
                   if items.get(m, {}).get("status") != "already-target"
                   and not items.get(m, {}).get("cleanup", {}).get("done")]
        written, target = Path(pl["written"]), Path(original)
        if pending:
            out.append({"playlist": original, "status": "kept",
                        "reason": "not every disc has been cleaned up yet"})
        elif _identity(target) != pl.get("original_identity") or not written.is_file():
            out.append({"playlist": original, "status": "kept",
                        "reason": "changed since the run, or the new playlist is gone"})
        else:
            os.replace(written, target)
            out.append({"playlist": original, "status": "replaced"})
    return out
