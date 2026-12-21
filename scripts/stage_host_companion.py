"""Stage the fixed companion descriptor for a separately reviewed package build.

Verify the published ROM Hub wheel's attestation before running this tool.
This command does not modify ROMarr runtime trust or install a dependency.
"""
from argparse import ArgumentParser
from hashlib import file_digest, sha256
from pathlib import Path
import re
from zipfile import ZipFile

RESOURCE = "rom_hub/host_companions/romm-on-demand.host-companion.json"
BASENAME = RESOURCE.rsplit("/", 1)[1]


def stage(wheel: Path, package_dir: Path, *, wheel_sha: str, descriptor_sha: str) -> Path:
    if any(not re.fullmatch(r"[0-9a-f]{64}", digest) for digest in (wheel_sha, descriptor_sha)):
        raise ValueError("Expected lowercase SHA-256 digests")
    with wheel.open("rb") as supplied:
        if file_digest(supplied, "sha256").hexdigest() != wheel_sha:
            raise ValueError("Wheel digest mismatch")
        supplied.seek(0)
        with ZipFile(supplied) as archive:
            entries = [item for item in archive.infolist() if item.filename == RESOURCE]
            if len(entries) != 1 or not 0 < entries[0].file_size <= 1024:
                raise ValueError("Missing, duplicate, or oversized descriptor")
            with archive.open(entries[0]) as member:
                payload = member.read(1025)
    if not 0 < len(payload) <= 1024 or sha256(payload).hexdigest() != descriptor_sha:
        raise ValueError("Descriptor digest mismatch")
    if not package_dir.is_dir() or not (package_dir / "host_companion.py").is_file():
        raise ValueError("Expected an existing ROMarr package staging directory")
    destination = package_dir / BASENAME
    with destination.open("xb") as output:
        output.write(payload)
    return destination


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("wheel", type=Path)
    p.add_argument("package_dir", type=Path)
    p.add_argument("--wheel-sha", required=True)
    p.add_argument("--descriptor-sha", required=True)
    args = p.parse_args()
    print(stage(args.wheel, args.package_dir,
                wheel_sha=args.wheel_sha, descriptor_sha=args.descriptor_sha))
