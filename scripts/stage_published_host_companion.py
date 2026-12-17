"""Verify the published first-party ROM Hub RC and stage its inert descriptor.

This build-only entry point does not install a dependency, configure a native
engine, or add any production runtime trust.
"""
from argparse import ArgumentParser
from hashlib import file_digest
from pathlib import Path
from subprocess import run

from stage_host_companion import stage


REPOSITORY = "BlizzHacker/rom-hub"
TAG = "v0.1.0-rc.1"
SOURCE = "79501763808673e852e5a174b92241ff824d4935"
WHEEL = "rom_hub-0.1.0rc1-py3-none-any.whl"
SDIST = "rom_hub-0.1.0rc1.tar.gz"
MANIFEST = "SHA256SUMS.txt"
WHEEL_SHA = "3cef0155cd702555689fcd3460e2af4c7a27370df5823564394202a42706eb14"
SDIST_SHA = "6cbc0ae660aef25523cb9375517c3f82671decee46c429030e9d463de561c7d7"
MANIFEST_SHA = "023f250e9713b2a08162aa877821942f3640388ddaa4cdb4e50129abad7abfd3"
DESCRIPTOR_SHA = "08104389ac8e4d231831d4b1d7c0a078058565f796d47db8f602c30f0bf72a5c"


def verify_and_stage(assets: Path, package_dir: Path) -> Path:
    for name, expected in ((WHEEL, WHEEL_SHA), (SDIST, SDIST_SHA), (MANIFEST, MANIFEST_SHA)):
        asset = assets / name
        with asset.open("rb") as supplied:
            if file_digest(supplied, "sha256").hexdigest() != expected:
                raise ValueError(f"Published asset digest mismatch: {name}")
        run(
            ["gh", "attestation", "verify", str(asset.resolve()), "--repo", REPOSITORY,
             "--signer-workflow", f"{REPOSITORY}/.github/workflows/release-pipeline.yml",
             "--source-digest", SOURCE, "--source-ref", f"refs/tags/{TAG}",
             "--deny-self-hosted-runners"],
            check=True,
        )
    rows = (assets / MANIFEST).read_text(encoding="ascii").splitlines()
    if rows != [f"{WHEEL_SHA}  {WHEEL}", f"{SDIST_SHA}  {SDIST}"]:
        raise ValueError("Published asset manifest does not match the reviewed files")
    return stage(assets / WHEEL, package_dir, wheel_sha=WHEEL_SHA, descriptor_sha=DESCRIPTOR_SHA)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path, help="Downloaded and unmodified GitHub release assets")
    parser.add_argument("package_dir", type=Path, help="Scratch ROMarr Python package staging directory")
    args = parser.parse_args()
    print(verify_and_stage(args.assets, args.package_dir))
