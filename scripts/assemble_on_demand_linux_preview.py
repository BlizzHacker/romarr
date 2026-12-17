"""Assemble the private Linux x86_64 Download & Play opt-in proof bundle.

Does not ship a production ROMarr build or run the native engine.
"""
from argparse import ArgumentParser
from hashlib import file_digest
from pathlib import Path
from shutil import copyfile, copytree
from subprocess import run
from tarfile import open as tar_open
from tempfile import TemporaryDirectory

from stage_published_host_companion import DESCRIPTOR_SHA, WHEEL, verify_and_stage


ROMARR = "BlizzHacker/romarr"
ROMARR_REV = "c7473abf8f600f0926641ca736da42af589963c2"
ROMARR_REF = "refs/heads/feat/romm-on-demand-local-play"
NATIVE_WORKFLOW = f"{ROMARR}/.github/workflows/romm-on-demand-linux-build-proof.yml"
NATIVE_FILE = "libromm.so.1.1.0"
NATIVE_SHA = "a5224a21973122e40e912a5df89413d2b6c9595b15100a603a6fe91df62be73e"
NATIVE_PAYLOAD = (
    "BUILD-INPUTS.sha256", "BUILD-RECEIPT.txt", "LICENSE.RomM-On-Demand",
    "NOTICE.txt", NATIVE_FILE,
)
EMPTY = "_REVIEWED_PACKAGE_DIGESTS: frozenset[str] = frozenset()"
OWNER_ONLY = """PRIVATE LINUX x86_64 DOWNLOAD & PLAY BUNDLE
Downloaded games are staged in full before the emulator starts. Not streaming.
No game files, BIOS, emulator, passwords, or system runtime libraries included.
No installer is run here. Do not overwrite the regular ROMarr installation.
Only the fixed reviewed RomM-On-Demand descriptor is enabled for registration
in this isolated app copy, and the user must install and enable it over local
HTTPS. Native playback separately requires the exact native library hash,
owner-controlled paths, a configured trusted emulator and a supported RomM
library. The native library and ROM Hub wheel carry their own license notices.
Do not publish this private proof bundle as a production package.

Ubuntu 24.04 x86_64, Python 3.12, venv/pip, openssl, curl and SQLite runtime,
OpenSSL, libstdc++, libgcc, and libseccomp2 are expected. From the extracted
bundle directory, as a regular user, prepare this isolated preview:
  python3 -m venv .venv
  .venv/bin/python -m pip download --index-url https://pypi.org/simple --only-binary=:all: --require-hashes --no-deps --find-links wheelhouse --dest wheelhouse -r preview-requirements.txt
  .venv/bin/python -m pip install --no-index --find-links wheelhouse --only-binary=:all: --require-hashes --no-deps -r preview-requirements.txt
  umask 077
  openssl req -x509 -nodes -newkey rsa:2048 -days 7 -subj /CN=127.0.0.1 -addext subjectAltName=IP:127.0.0.1 -keyout preview-key.pem -out preview-cert.pem
  .venv/bin/python -I -B launch_on_demand_linux_preview.py --enable-companion-preview --initialize --state "$PWD/preview-state" --tls-cert preview-cert.pem --tls-key preview-key.pem
For restarts, omit --initialize. Use the displayed HTTPS loopback address
only. This local certificate is not trusted automatically: verify its SHA256
fingerprint before accepting an exception for this preview only, or use
curl --cacert preview-cert.pem. Do not change system trust or use -k.
This launcher starts the setup/UI preview; its separate RomM/emulator
configuration is not enabled by this package. To stop, use Ctrl-C.
"""


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def stage(native: Path, hub: Path, out: Path) -> None:
    if out.exists() or out.is_symlink():
        raise ValueError("Output must be a new private directory")
    with TemporaryDirectory(prefix="romarr-preview-assembly-") as tmp:
        scratch = Path(tmp)
        package = scratch / "package"
        native_copy = package / "native"
        native_copy.mkdir(parents=True)
        for name in (*NATIVE_PAYLOAD, "SHA256SUMS"):
            src = native / name
            if not src.is_file() or src.is_symlink():
                raise ValueError(f"Expected a regular native artifact: {name}")
            copied = native_copy / name
            copyfile(src, copied)
            run(["gh", "attestation", "verify", str(copied), "--repo", ROMARR,
                 "--signer-workflow", NATIVE_WORKFLOW, "--source-digest", ROMARR_REV,
                 "--source-ref", ROMARR_REF, "--deny-self-hosted-runners"], check=True)
        rows = (native_copy / "SHA256SUMS").read_text(encoding="ascii").splitlines()
        if rows != [f"{sha(native_copy / n)}  {n}" for n in NATIVE_PAYLOAD]:
            raise ValueError("Native output manifest mismatch")
        if sha(native_copy / NATIVE_FILE) != NATIVE_SHA:
            raise ValueError("Native library does not match the playback-proved build")

        repo = Path(__file__).resolve().parents[1]
        archive = scratch / "romarr-source.tar"
        with archive.open("wb") as target:
            run(["git", "-C", str(repo), "archive", ROMARR_REV, "romarr", "LICENSE",
                 "requirements.txt"], stdout=target, check=True)
        app = package / "app"
        app.mkdir()
        with tar_open(archive) as source:
            source.extractall(app, filter="data")

        wheelhouse = package / "wheelhouse"
        wheelhouse.mkdir()
        for name in (WHEEL, "rom_hub-0.1.0rc1.tar.gz", "SHA256SUMS.txt"):
            copyfile(hub / name, wheelhouse / name)
        verify_and_stage(wheelhouse, app / "romarr")
        # Drop transfer-only release inputs after verifying the exact public
        # wheel and its published provenance. The accepted wheel remains inert.
        for name in ("rom_hub-0.1.0rc1.tar.gz", "SHA256SUMS.txt"):
            (wheelhouse / name).unlink()

        f = app / "romarr" / "host_companion.py"
        source = f.read_text(encoding="utf-8")
        if source.count(EMPTY) != 1:
            raise ValueError("The reviewed regular ROMarr source pin is not empty")
        f.write_text(source.replace(EMPTY, f"{EMPTY[:-1]}{{{DESCRIPTOR_SHA!r}}})"),
                     encoding="utf-8", newline="\n")
        copyfile(repo / "scripts/launch_on_demand_linux_preview.py", package / "launch_on_demand_linux_preview.py")
        copyfile(repo / "scripts/on-demand-linux-preview-requirements.txt", package / "preview-requirements.txt")
        (package / "README-PREVIEW.txt").write_text(OWNER_ONLY, encoding="utf-8")
        (package / "ROMARR-SOURCE.txt").write_text(f"{ROMARR_REV}\n", encoding="ascii")
        out.mkdir(mode=0o700)
        copytree(package, out, dirs_exist_ok=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("native_artifacts", type=Path)
    parser.add_argument("hub_release_assets", type=Path)
    parser.add_argument("new_output_directory", type=Path)
    args = parser.parse_args()
    stage(args.native_artifacts, args.hub_release_assets, args.new_output_directory)
