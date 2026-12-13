"""Assemble an Android wheel for a PyO3 extension that cargo already built.

scripts/build-android-wheels.sh cross-compiles pydantic-core's Rust core for
each Android ABI the app ships; this packs the result as the wheel Chaquopy's
pip installs: the package's own Python files from the sdist, the compiled
module under the name Android's Python looks for, and a dist-info whose
RECORD hashes every file.

    python -I scripts/android_wheel.py SDIST_DIR LIBRARY ABI API OUT_DIR

SDIST_DIR is the unpacked sdist, LIBRARY the cdylib cargo wrote, ABI
arm64-v8a or x86_64, API the app's minSdk. Prints the wheel's path.
"""

from __future__ import annotations

import base64
import hashlib
import sys
import tempfile
import zipfile
from pathlib import Path

#: Android ABI -> the target triple CPython uses in extension file names.
TRIPLES = {"arm64-v8a": "aarch64-linux-android", "x86_64": "x86_64-linux-android"}

#: Every entry gets this timestamp, so the same inputs give the same wheel.
STAMP = (1980, 1, 1, 0, 0, 0)


def metadata(sdist: Path) -> tuple[str, str, str]:
    """(name, version, METADATA text) from the sdist's PKG-INFO."""
    text = (sdist / "PKG-INFO").read_text(encoding="utf-8")
    fields = dict(line.split(": ", 1) for line in text.splitlines()
                  if ": " in line and not line.startswith(" "))
    return fields["Name"], fields["Version"], text


def build(sdist: Path, library: Path, abi: str, api: int, out: Path) -> Path:
    name, version, meta = metadata(sdist)
    dist = name.replace("-", "_")
    triple = TRIPLES[abi]
    tag = f"cp313-cp313-android_{api}_{abi.replace('-', '_')}"
    package = sdist / "python" / dist
    files: list[tuple[str, bytes]] = []
    for path in sorted(package.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            files.append((f"{dist}/{path.relative_to(package).as_posix()}", path.read_bytes()))
    files.append((f"{dist}/_{dist}.cpython-313-{triple}.so", library.read_bytes()))
    info = f"{dist}-{version}.dist-info"
    files.append((f"{info}/METADATA", meta.encode("utf-8")))
    files.append((f"{info}/WHEEL", (
        "Wheel-Version: 1.0\n"
        "Generator: romarr scripts/android_wheel.py\n"
        "Root-Is-Purelib: false\n"
        f"Tag: {tag}\n").encode("utf-8")))
    licence = sdist / "LICENSE"
    if licence.is_file():
        files.append((f"{info}/licenses/LICENSE", licence.read_bytes()))
    record = []
    for arcname, data in files:
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        record.append(f"{arcname},sha256={digest},{len(data)}")
    record.append(f"{info}/RECORD,,")
    files.append((f"{info}/RECORD", ("\n".join(record) + "\n").encode("utf-8")))

    out.mkdir(parents=True, exist_ok=True)
    wheel = out / f"{dist}-{version}-{tag}.whl"
    with tempfile.TemporaryDirectory(dir=out) as staging:
        temporary = Path(staging) / wheel.name
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for arcname, data in files:
                entry = zipfile.ZipInfo(arcname, STAMP)
                entry.external_attr = (0o755 if arcname.endswith(".so") else 0o644) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, data)
        temporary.replace(wheel)
    return wheel


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[2] not in TRIPLES:
        print(__doc__, file=sys.stderr)
        return 2
    sdist, library, abi, api, out = argv
    print(build(Path(sdist), Path(library), abi, int(api), Path(out)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
