#!/usr/bin/env python3
"""Validate the built Android ARM64 engine without loading the binaries."""
import re
import subprocess
import sys
from pathlib import Path

SYSTEM = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libandroid.so", "libz.so"}
REQUIRED = {"romm_abi_version", "romm_android_set_ca_bundle", "romm_engine_create",
            "romm_engine_configure_session", "romm_engine_connect", "romm_engine_list_files",
            "romm_engine_open_file", "romm_engine_read_at", "romm_engine_close_file"}


def inspect(readelf: str, *args: str) -> str:
    return subprocess.check_output([readelf, *args], text=True)



def _dynamic_names(dynamic: str, tag: str) -> list[str]:
    names = []
    for line in dynamic.splitlines():
        fields = line.split(None, 2)
        if len(fields) < 2 or fields[1] != tag:
            continue
        details = fields[2] if len(fields) == 3 else ""
        _, opening, rest = details.partition("[")
        name, closing, _ = rest.partition("]")
        if not opening or not closing or not name:
            raise ValueError(f"malformed {tag} entry")
        names.append(name)
    return names

def verify(stage: Path, expected_source: str, readelf: str) -> None:
    if (stage / "source-commit.txt").read_text().strip() != expected_source:
        raise ValueError("engine build source does not match the required commit")
    libs = {path.name: path for path in (stage / "lib").iterdir()}
    if not {"libromm.so"}.issubset(libs):
        raise ValueError("engine library is missing")
    if SYSTEM.intersection(libs):
        raise ValueError("unexpected bundled Android system library")
    for name, path in sorted(libs.items()):
        if not re.fullmatch(r"lib[A-Za-z0-9_.+-]+\.so", name) or path.is_symlink() or not path.is_file():
            raise ValueError(f"unexpected library entry: {name}")
        hdr = inspect(readelf, "-h", str(path))
        if "AArch64" not in hdr or not re.search(r"Type:\s+DYN\b", hdr):
            raise ValueError(f"{name} is not an Android ARM64 shared object")
        dynamic = inspect(readelf, "-d", str(path))
        sonames = _dynamic_names(dynamic, "(SONAME)")
        if sonames != [name]:
            raise ValueError(f"{name} does not have its unversioned package SONAME")
        needed = set(_dynamic_names(dynamic, "(NEEDED)"))
        if needed - SYSTEM - libs.keys():
            raise ValueError(f"{name} missing dependencies: {sorted(needed - SYSTEM - libs.keys())}")
        if "(RUNPATH)" in dynamic or "(RPATH)" in dynamic:
            raise ValueError(f"{name} has an embedded runtime search path")
        rows = [line.split() for line in inspect(readelf, "-lW", str(path)).splitlines()
                if line.lstrip().startswith("LOAD ")]
        if not rows or any(int(row[-1], 16) < 0x4000 for row in rows):
            raise ValueError(f"{name} LOAD segments do not support 16 KiB pages")

    symbols = inspect(readelf, "--dyn-syms", "--wide", str(libs["libromm.so"]))
    exports = {fields[-1] for line in symbols.splitlines()
               if len(fields := line.split()) >= 8 and fields[3] == "FUNC"
               and fields[4] in {"GLOBAL", "WEAK"} and fields[6] != "UND"}
    if REQUIRED - exports:
        raise ValueError(f"engine missing launcher ABI functions: {sorted(REQUIRED - exports)}")
    print(f"Verified pinned ARM64 ELF bundle, {len(libs)} shared object(s); not a runtime test")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
