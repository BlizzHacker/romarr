"""Read-only Igir arcade preview, followed by an opt-in rebuild to a new folder."""
from __future__ import annotations

import csv
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from xml.etree import ElementTree

from .hub import IGIR_VERSION
from .path_guard import usable_root

LAYOUTS = {
    "merged": "Merged",
    "split": "Split",
    "nonmerged": "Non-merged",
    "fullnonmerged": "Full non-merged",
}
PLATFORMS = frozenset({"arcade", "neogeoaes", "neogeomvs"})
_GLOB_META = frozenset("*?[]{}!")
MAX_DAT_BYTES = 256 * 1024 * 1024
MAX_INPUT_ENTRIES = 120_000
PREVIEW_SECONDS = 900
SLOT = threading.BoundedSemaphore(1)
_SECRET = secrets.token_bytes(32)


class RebuildError(ValueError):
    pass


def _literal(path: Path) -> str:
    value = str(path)
    if any(char in _GLOB_META or ord(char) < 32 for char in value):
        raise RebuildError("Igir paths must not contain glob characters or control characters.")
    return value


def _path(value: object) -> Path:
    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        raise RebuildError("Enter an absolute path on the ROMarr server.")
    p = Path(value)
    if not p.is_absolute() or ".." in p.parts:
        raise RebuildError("Enter an absolute path without parent-directory components.")
    _literal(p)
    return p


def _has_link(root: Path, leaf: Path) -> bool:
    current = root
    for component in leaf.relative_to(root).parts:
        current = current / component
        if current.is_symlink():
            return True
    return False


def _library_input(value: object, roots: list[str]) -> Path:
    requested = _path(value)
    for raw in roots:
        if not usable_root(raw):
            continue
        configured = Path(raw).absolute()
        root = configured.resolve()
        # A configured volume alias is valid, but a caller cannot introduce
        # a symlink after the library root.
        for alias in dict.fromkeys((configured, root)):
            if not requested.is_relative_to(alias):
                continue
            candidate = root / requested.relative_to(alias)
            if _has_link(root, candidate) or candidate.resolve() != candidate:
                raise RebuildError("Choose a library folder without symlink descendants in its path.")
            if candidate.is_dir():
                _literal(candidate)
                return candidate
    raise RebuildError("Choose a directory inside a configured ROM library.")


def _dat(value: object, dat_root: str) -> Path:
    if not dat_root:
        raise RebuildError("Configure a DAT folder before rebuilding an arcade set.")
    root = Path(dat_root).resolve()
    raw = _path(value)
    if raw.suffix.lower() not in {".dat", ".xml"} or raw.is_symlink():
        raise RebuildError("Choose a local uncompressed .dat or .xml file.")
    if raw.resolve() != raw or not raw.is_relative_to(root) or not raw.is_file():
        raise RebuildError("The DAT must be an existing file inside the configured DAT folder.")
    if not 0 < raw.stat().st_size <= MAX_DAT_BYTES:
        raise RebuildError("The DAT exceeds the 256 MiB size limit or is empty.")
    return raw


def _mame_relationships(dat: Path) -> None:
    names, parents = set(), set()
    try:
        for _, element in ElementTree.iterparse(dat, events=("end",)):
            tag = element.tag
            if tag in {"game", "machine"}:
                name = element.get("name", "")
                if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,127}", name)
                        or name.endswith(".")):
                    raise RebuildError("DAT contains a game name unsuitable for an output archive.")
                names.add(name)
                parent = element.get("cloneof")
                if parent:
                    parents.add(parent)
            elif tag in {"rom", "disk"}:
                for field in ("name", "merge"):
                    name = element.get(field)
                    if name and (any(ch in name for ch in "/\\:\x00")
                                 or name in {".", ".."} or len(name) > 255
                                 or any(ord(ch) < 32 for ch in name)):
                        raise RebuildError("DAT contains an unsafe ROM member name.")
            element.clear()
    except ElementTree.ParseError as exc:
        raise RebuildError("Couldn't read the DAT as Logiqx or MAME XML.") from exc
    if not names.intersection(parents):
        raise RebuildError("Use an arcade DAT that includes at least one parent and its clone.")


def _signature(source: Path, dat: Path, platform: str, layout: str, binary: str) -> str:
    digest = hashlib.sha256(json.dumps(
        [str(source), str(dat), platform, layout, binary, IGIR_VERSION],
        ensure_ascii=False).encode("utf-8"))

    def entry(name: str, info: os.stat_result):
        digest.update(json.dumps([name, info.st_dev, info.st_ino, info.st_mode,
                                  info.st_size, info.st_mtime_ns]).encode("utf-8"))

    entry("DAT", dat.stat())
    count = 0

    def bad_read(err):
        raise err

    for current, directories, files in os.walk(source, followlinks=False, onerror=bad_read):
        parent = Path(current)
        directories.sort()
        for name in sorted(directories + files):
            count += 1
            if count > MAX_INPUT_ENTRIES:
                raise RebuildError("Choose a smaller arcade source directory (maximum 120,000 entries).")
            path = parent / name
            info = path.lstat()
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise RebuildError("The arcade source contains a symlink or other non-regular entry.")
            entry(str(path.relative_to(source)), info)
    if not count:
        raise RebuildError("The arcade source directory is empty.")
    return digest.hexdigest()


def _token(signature: str, expires: int) -> str:
    digest = hmac.new(_SECRET, f"{expires}:{signature}".encode(), hashlib.sha256).hexdigest()
    return f"{expires}.{digest}"


def _confirmed(token: object, signature: str) -> bool:
    if not isinstance(token, str) or not re.fullmatch(r"[0-9]{1,12}\.[a-f0-9]{64}", token):
        return False
    expires = int(token.split(".", 1)[0])
    return time.time() <= expires and hmac.compare_digest(token, _token(signature, expires))


def _binary() -> str:
    binary = shutil.which("igir")
    if not binary:
        raise RebuildError(f"Install Igir {IGIR_VERSION} in the ROMarr runtime.")
    proc = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=10)
    version = re.search(r"\bv(\d+\.\d+\.\d+)\b", proc.stdout or "")
    if proc.returncode or not version or version[1] != IGIR_VERSION or "--merge-roms" not in proc.stdout:
        raise RebuildError(f"This rebuild workflow is tested with Igir {IGIR_VERSION}. Install that version to continue.")
    return binary


def _run(binary: str, source: Path, dat: Path, layout: str, out: Path,
         scratch: Path, *, build: bool) -> dict:
    report = scratch / "report.csv"
    commands = ["copy", "zip", "test", "report"] if build else ["report"]
    command = [binary, *commands, "--dat", _literal(dat), "--input", _literal(source),
               "--output", _literal(out), "--merge-roms", layout, "--report-output", str(report),
               "--cache-path", str(scratch / "cache.json"), "--temp-dir", str(scratch / "igir-temp")]
    from .hub import igir_timeout

    proc = subprocess.run(command, capture_output=True, text=True, timeout=igir_timeout())
    if proc.returncode or not report.is_file():
        msg = (proc.stderr or proc.stdout or "").strip()[-2000:]
        raise RebuildError("Igir could not complete the rebuild." if build else
                           "Igir could not generate the preview.", msg)
    counts: dict[str, int] = {}
    rows = []
    with report.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            status = str(row.get("Status") or "").upper()
            if status not in {"FOUND", "MISSING", "UNUSED"}:
                continue
            counts[status] = counts.get(status, 0) + 1
            if len(rows) < 100:
                rows.append({"set": str(row.get("Game Name") or ""),
                             "status": status, "files": str(row.get("ROM Files") or "")[:4096]})
    return {"counts": counts, "rows": rows, "truncated": sum(counts.values()) > len(rows)}


def run(body: dict, allowed_roots: list[str], dat_root: str, data_root: Path) -> dict:
    """Run official Igir in two phases; never move, clean or write to the inputs."""
    if not isinstance(body, dict):
        return {"ok": False, "error": "Expected an arcade rebuild request."}
    platform, layout = body.get("platform"), body.get("layout")
    if not isinstance(platform, str) or platform not in PLATFORMS:
        return {"ok": False, "error": "Choose Arcade, Neo Geo AES or Neo Geo MVS."}
    if not isinstance(layout, str) or layout not in LAYOUTS:
        return {"ok": False, "error": "Choose a supported MAME set layout."}
    build = body.get("apply") is True
    if not SLOT.acquire(blocking=False):
        return {"ok": False, "error": "Another arcade preview or rebuild is running."}
    try:
        source = _library_input(body.get("source"), allowed_roots)
        dat = _dat(body.get("dat"), dat_root)
        base = data_root.resolve() / "arcade-rebuilds"
        if base.is_symlink() or base.is_relative_to(source) or source.is_relative_to(base):
            raise RebuildError("The rebuild folder must be separate from the source library and not a symlink.")
        _literal(base)
        binary = _binary()
        signature = _signature(source, dat, platform, layout, binary)
        if build and not _confirmed(body.get("preview_token"), signature):
            raise RebuildError("The preview expired or its inputs changed. Preview this rebuild again.")
        _mame_relationships(dat)
        with tempfile.TemporaryDirectory(prefix="romarr-arcade-") as temp:
            scratch = Path(temp)
            if not build:
                report = _run(binary, source, dat, layout, scratch / "unused-output",
                              scratch, build=False)
                result = {"ok": True, "phase": "preview", "platform": platform, "layout": layout,
                          "output_parent": str(base), **report}
                if report["counts"].get("FOUND") and signature == _signature(source, dat, platform, layout, binary):
                    result["preview_token"] = _token(signature, int(time.time()) + PREVIEW_SECONDS)
                return result
            base.mkdir(parents=True, exist_ok=True)
            if base.is_symlink() or base.resolve() != base:
                raise RebuildError("The managed rebuild folder changed.")
            target = Path(tempfile.mkdtemp(prefix=f"{platform}-{layout}-", dir=base))
            try:
                result = _run(binary, source, dat, layout, target, scratch, build=True)
                if not result["counts"].get("FOUND") or not any(p.is_file() for p in target.rglob("*")):
                    raise RebuildError("Igir produced no complete arcade sets.")
            except BaseException:
                shutil.rmtree(target, ignore_errors=True)
                raise
            return {"ok": True, "phase": "built", "platform": platform, "layout": layout,
                    "output": str(target), **result}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Igir did not finish within its time limit."}
    except RebuildError as err:
        return {"ok": False, "error": str(err.args[0]),
                **({"detail": str(err.args[1])} if len(err.args) > 1 else {})}
    except (OSError, RuntimeError, ValueError):
        return {"ok": False, "error": "ROMarr could not read the arcade input or write the rebuild folder."}
    finally:
        SLOT.release()
