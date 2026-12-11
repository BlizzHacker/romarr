"""Which RomM builds to test, and record the ones that passed.

RomM tags its releases ``X.Y.Z-alpha.N`` -> ``X.Y.Z-beta.N`` (sometimes
``-rc.N``) -> ``X.Y.Z``, publishes each as a GitHub release (pre-releases
flagged as such) and pushes a Docker image per tag, plus a rolling ``nightly``
image of its default branch. Tags are read with ``git ls-remote``, which needs
no token and is not rate limited the way the REST API is.

    romm_releases.py matrix   # JSON matrix for the workflow, plus what is new
    romm_releases.py record --report a.json --report b.json   # update romm_compat.json

``matrix`` always includes the newest stable release, the newest pre-release
when it is newer than that stable, the floor (``minimum`` in romm_compat.json)
and RomM's nightly image. ``new`` lists the release tags the record has not
seen yet, which is what decides whether a run opens a PR or an issue.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from romarr.version import compare_key  # noqa: E402

ROMM_REPO = "https://github.com/rommapp/romm.git"
COMPAT = ROOT / "romarr" / "romm_compat.json"
TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?$")


def list_tags(repo: str = ROMM_REPO) -> list[str]:
    run = subprocess.run(["git", "ls-remote", "--tags", "--refs", repo],
                         capture_output=True, text=True, timeout=120, check=True)
    return [line.split("refs/tags/", 1)[1] for line in run.stdout.splitlines()
            if "refs/tags/" in line]


def releases(tags: list[str]) -> list[str]:
    """RomM release tags, oldest first. Old `v1.x` and odd spellings drop out."""
    found = {t.lstrip("v") for t in tags if TAG_RE.match(t)}
    # RomM's own tags never carry a v from 3.0 on; anything below that is history.
    found = {t for t in found if compare_key(t) >= compare_key("3.0.0")}
    return sorted(found, key=compare_key)


def is_prerelease(tag: str) -> bool:
    return "-" in tag


def load_record(path: Path = COMPAT) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def plan(tags: list[str], record: dict) -> dict:
    ordered = releases(tags)
    stable = [t for t in ordered if not is_prerelease(t)]
    latest_stable = stable[-1] if stable else ""
    pre = [t for t in ordered if is_prerelease(t)
           and (not latest_stable or compare_key(t) > compare_key(latest_stable))]
    latest_pre = pre[-1] if pre else ""
    floor = record.get("minimum") or ""
    tested = record.get("tested") or {}
    seen = {tested.get("stable") or "", tested.get("prerelease") or ""} | set(record.get("known_broken") or [])
    seen.discard("")

    include = []
    if latest_stable:
        include.append({"label": "stable", "romm": latest_stable, "blocking": True})
    if latest_pre:
        include.append({"label": "prerelease", "romm": latest_pre, "blocking": True})
    if floor and floor != latest_stable and floor in ordered:
        include.append({"label": "floor", "romm": floor, "blocking": True})
    # Nightly moves every day; a failure there is an early warning, not a break.
    include.append({"label": "nightly", "romm": "nightly", "blocking": False})

    newest_seen = max((compare_key(t) for t in seen if TAG_RE.match(t)), default=None)
    new = [row["romm"] for row in include
           if row["label"] in ("stable", "prerelease") and row["romm"] not in seen
           and (newest_seen is None or compare_key(row["romm"]) > newest_seen)]
    return {"include": include, "new": new, "latest_stable": latest_stable,
            "latest_prerelease": latest_pre}


def record_results(record: dict, reports: list[dict]) -> tuple[dict, list[str]]:
    """Fold passing contract reports into the record. Returns it and what changed."""
    tested = dict(record.get("tested") or {})
    broken = list(record.get("known_broken") or [])
    changes = []
    for report in reports:
        label, version, ok = report.get("label"), str(report.get("requested") or ""), bool(report.get("ok"))
        if label == "nightly":
            if ok:
                tested["nightly_checked_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            continue
        if label not in ("stable", "prerelease") or not TAG_RE.match(version):
            continue
        if ok:
            if version in broken:
                broken.remove(version)
                changes.append(f"{version} works again")
            key = "prerelease" if is_prerelease(version) else "stable"
            current = tested.get(key) or ""
            if not current or compare_key(version) > compare_key(current):
                tested[key] = version
                changes.append(f"tested {key} -> {version}")
            # A stable release supersedes the pre-releases that led up to it.
            if key == "stable" and tested.get("prerelease") and \
                    compare_key(tested["prerelease"]) < compare_key(version):
                tested["prerelease"] = ""
                changes.append("cleared the superseded pre-release")
        elif version not in broken:
            broken.append(version)
            changes.append(f"{version} breaks ROMarr")
    out = dict(record)
    out["tested"] = tested
    out["known_broken"] = sorted(broken, key=compare_key)
    return out, changes


def _emit(name: str, value: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("matrix")
    m.add_argument("--only", default="", help="test one RomM tag instead of the usual set")
    r = sub.add_parser("record")
    r.add_argument("--report", action="append", type=Path, default=[])
    args = parser.parse_args(argv)

    if args.command == "matrix":
        record = load_record()
        if args.only:
            if not (TAG_RE.match(args.only) or args.only == "nightly"):
                parser.error(f"not a RomM tag: {args.only}")
            label = "nightly" if args.only == "nightly" else (
                "prerelease" if is_prerelease(args.only) else "stable")
            result = {"include": [{"label": label, "romm": args.only, "blocking": True}],
                      "new": [], "latest_stable": "", "latest_prerelease": ""}
        else:
            result = plan(list_tags(), record)
        print(json.dumps(result, indent=2))
        _emit("matrix", json.dumps({"include": result["include"]}))
        _emit("new", " ".join(result["new"]))
        return 0

    reports = [json.loads(p.read_text(encoding="utf-8")) for p in args.report if p.is_file()]
    updated, changes = record_results(load_record(), reports)
    if changes:
        COMPAT.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    print("\n".join(changes) or "nothing to record")
    _emit("changes", "; ".join(changes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
