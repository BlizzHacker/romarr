"""Which RomM releases ROMarr is known to work with.

RomM ships an alpha, a beta or a stable build most weeks. The RomM contract
workflow (`.github/workflows/romm-compat.yml`) starts each new one, runs the
client code in this package against it and, when it passes, records the
version in `romm_compat.json` through a pull request. This module reads that
record so the app can say plainly where a connected RomM stands:

* ``tested``       -- this exact release, or an older stable one, passed;
* ``newer``        -- newer than anything proved so far; probably fine, unproved;
* ``prerelease``   -- an alpha, beta or rc nobody proved yet;
* ``too_old``      -- below the floor the clients are written for;
* ``broken``       -- a release the contract caught breaking ROMarr;
* ``unknown``      -- no version to compare (a nightly or a custom build).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from .version import compare_key

_FILE = Path(__file__).with_name("romm_compat.json")
_RELEASE = re.compile(r"^v?\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?$", re.I)


@lru_cache(maxsize=1)
def record() -> dict:
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    tested = data.get("tested") if isinstance(data.get("tested"), dict) else {}
    return {
        "minimum": str(data.get("minimum") or ""),
        "stable": str(tested.get("stable") or ""),
        "prerelease": str(tested.get("prerelease") or ""),
        "known_broken": [str(v) for v in data.get("known_broken") or [] if v],
    }


def is_release(version: str) -> bool:
    """A RomM release tag, as opposed to a nightly (`5.6.0-abc1234`) or a fork."""
    return bool(_RELEASE.match(str(version or "").strip()))


def is_prerelease(version: str) -> bool:
    return is_release(version) and "-" in str(version)


def assess(version: str, data: dict | None = None) -> dict:
    """Where one RomM version stands against the recorded contract results."""
    data = data or record()
    version = str(version or "").strip().lstrip("vV")
    out = {"version": version, "tested_stable": data["stable"],
           "tested_prerelease": data["prerelease"], "minimum": data["minimum"]}
    if not is_release(version):
        return {**out, "status": "unknown"}
    key = compare_key(version)
    if version in data["known_broken"]:
        return {**out, "status": "broken"}
    if data["minimum"] and key < compare_key(data["minimum"]):
        return {**out, "status": "too_old"}
    proved = [v for v in (data["stable"], data["prerelease"]) if v]
    if version in proved:
        return {**out, "status": "tested"}
    if data["stable"] and key <= compare_key(data["stable"]) and not is_prerelease(version):
        return {**out, "status": "tested"}
    if is_prerelease(version):
        return {**out, "status": "prerelease"}
    return {**out, "status": "newer" if proved else "unknown"}
