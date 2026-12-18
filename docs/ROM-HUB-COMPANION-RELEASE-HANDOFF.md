# On-Demand release handoff

The prerelease validation below does not authorize a production companion pin.

- ROM Hub build-only preflight run 49918348583, source
  `cbf6b1208252cd9a2006e87d847a552f393aaa6c`, emitted
  `rom_hub-0.1.0rc1-py3-none-any.whl`.
- Wheel SHA-256:
  `3cef0155cd702555689fcd3460e2af4c7a27370df5823564394202a42706eb14`.
- Inside that wheel, the exact bytes of
  `rom_hub/host_companions/romm-on-demand.host-companion.json`
  hash to `08104389ac8e4d231831d4b1d7c0a078058565f796d47db8f602c30f0bf72a5c`.
- ROMarr 4d63f721 passed 14 Windows tests using the attested preflight wheel,
  including authenticated loopback HTTPS in Edge through Install, Enable, and
  Download & Play with a mock emulator launch. That is not proof of signed
  mobile playback or of streaming before a complete file is staged.

For a coordinated release, first verify the **published** ROM Hub wheel
against the trusted release workflow, exact source revision, and content
digest. Do not treat the preflight wheel or these digests as authorizing a
public release. A new artifact must be checked independently.

Then add the approved descriptor at `romarr/romm-on-demand.host-companion.json`
and review its digest in ROMarr source. Ensure each supported distribution
includes both the fixed descriptor and the trusted ROM Hub validator; the
older Hub revisions pinned by Docker and Android are not proof of this.
Validate clean installs from built packages, not from a checkout or
`PYTHONPATH`. An absent, invalid, or unexpected descriptor must keep the
card and launch path unavailable. Verify supported native launch separately
before changing the platform matrix.

## Verify and stage the published RC

ROM Hub's [0.1.0 RC 1 release](https://github.com/BlizzHacker/rom-hub/releases/tag/v0.1.0-rc.1)
comes from commit `79501763808673e852e5a174b92241ff824d4935`.
With authenticated GitHub CLI, download its wheel, source archive and manifest
into an empty local directory. Then run the build-only verification:

```sh
gh release download v0.1.0-rc.1 -R BlizzHacker/rom-hub -D /tmp/hub-release \
  -p 'rom_hub-0.1.0rc1-py3-none-any.whl' -p 'rom_hub-0.1.0rc1.tar.gz' -p 'SHA256SUMS.txt'
python3 scripts/stage_published_host_companion.py /tmp/hub-release /path/to/scratch/app/romarr
```

This checks all three hashes and attestations against the exact publishing
workflow, source revision, and tag; it writes only the fixed inert descriptor.

For each clean package smoke, verify the installed SDK bytes before importing
ROM Hub. In a disposable venv, install the verified wheel with
`pip install --no-index --no-deps --no-compile /tmp/hub-release/rom_hub-0.1.0rc1-py3-none-any.whl`
and run:

```sh
/path/to/venv/bin/python -I scripts/check_installed_host_companion_sdk.py \
  /tmp/hub-release/rom_hub-0.1.0rc1-py3-none-any.whl
```

This fails on a source-shadowed SDK, altered or extra package files, or a
different wheel. It checks the clean installed SDK, not the native adapter.

It does not turn on registration in a public ROMarr build. The compatible
trusted native library and its emulator launch adapter still need validation
through the packaged host path before enabling the companion.


A separately reviewed, isolated Linux preview can install and enable the fixed
companion before configuring native playback. With explicit direct-local
opt-in, only a local password sign-in over loopback HTTPS can perform those
steps; the packaged descriptor must pass its compiled trust check. Use
`scripts/check_packaged_host_companion.py` against that scratch package and its
trusted ROM Hub wheel to confirm the real sign-in and registration API, and
confirm playback is still refused without native host settings. This smoke
check does not execute the native library or emulator. Credit to
[joonboi’s MIT-licensed RomM-On-Demand](https://github.com/joonboi/RomM-On-Demand)
for the separate engine.


## Private opt-in Linux bundle

For review on Linux x86_64, the local-only assembler
`scripts/assemble_on_demand_linux_preview.py` accepts the downloaded native CI
artifact directory from `50117923186`, the downloaded ROM Hub RC asset
directory, and a new scratch output directory. It checks both workflow
identities, exact source revisions, branch/tag refs and file checksums; then
copies the native MIT notice, license and build receipt. It extracts app files
from the exact reviewed Git commit and inserts only the fixed companion
descriptor digest into that scratch copy, never into the regular source or
package. The output carries the ROMarr license and reviewed ROM Hub wheel.
Do not run it as an installer or overwrite an existing ROMarr deployment.

The isolated Ubuntu test used the assembled app, exact bundled Hub wheel,
attested native library, and the distribution-signed mGBA fixture and MIT
test cartridge listed in the proof. The live loopback HTTPS flow rejected
launch after Install, accepted only after Enable, reached mGBA through the
real RomM byte-range read, rendered all 240 frames and cleaned the staged file.
A modified native input was refused before output creation. This is private
Linux Download & Play: the complete file stages before launching. It is not
a signed installer, published package, streaming path, or cross-platform
runtime proof.

### Private Linux lifecycle proof

The separate Ubuntu 24.04 x86_64 proof used an unprivileged disposable prefix,
Python 3.12.3 in a clean venv (no system packages), glibc 2.39, and a network
namespace containing only loopback. It used the release wheel's exact hash and
six binary wheels verified against the reviewed ROMarr CI lock: requests 2.34.2,
urllib3 2.8.0, certifi 2026.11.20, idna 3.20, charset-normalizer 3.5.3 and
pyseccomp 0.1.2. ROM Hub was 0.1.0rc1. No system packages were installed.

The native library resolved against glibc, libcurl (OpenSSL backend), SQLite,
libcrypto/OpenSSL, libstdc++ and libgcc; the test also had libseccomp2. These
are observed Ubuntu 24.04 runtime prerequisites, not a promise that another
Linux release or architecture works. The official Ubuntu mGBA libretro core
was unpacked into the scratch prefix only. No emulator or game is shipped.

A separate copy of 093115ddcd3e7bbe06ad9a4c59e419f54ebc29d5 was staged with
the same attested descriptor, clean-installed, enabled and used to Download &
Play the MIT Mooneye fixture. Replacing only the app code with the assembled
c7473abf8f600f0926641ca736da42af589963c2 copy retained the owner credential
and enabled companion status without reinstalling or reenabling the
companion. Both runs delivered 240 Game Boy-size frames (233 non-uniform)
and removed the temporary staged game. The marked, realpath-checked scratch
prefix was removed; the original fixture remained intact. No production settings
or package pins were touched.

This establishes an isolated source-bundle lifecycle, not a signed installer,
normal-launcher setup, another platform, or play-before-download streaming.
An ordinary user-facing launcher/configuration smoke and distribution approval
are still needed before offering this as a downloadable tester package.


## Windows native host: prerequisites for a playback claim

The native Windows ABI jobs prove offline load and lifecycle on x64/ARM64.
They do not produce an attested native distribution or prove ROMarr playback.
Keep the Linux-only runtime guards intact until these stages pass:

1. Produce a build-only Windows ABI receipt from the pinned upstream revision:
   PE machine, toolchain and locked inputs, exported ABI, digests for the DLL
   and every bundled dependency, then publisher attestation on the whole set.
   Do not rely on a name search or an unsigned binary from a workstation.
2. Implement a Windows-specific file-trust module in isolation. The first
   testable code should open a read-only file handle (no write/delete sharing),
   reject reparse points and network/special paths, use handle-based final
   identity and owner/DACL checks, and compute the digest on that handle.
   Retain the handle through the loader handoff. Test with inert harmless
   files: known hash, changed hash, another owner's or broadly writable ACL,
   junction/symlink, locked file, and attempted replacement while the handle
   is held. No DLL should be executed in these tests.
3. Only then restrict DLL loading to the verified absolute library and Windows
   system dependencies or additional individually verified package DLLs.
   Do not use ordinary PATH/current-directory resolution. Validate credential
   ACLs separately and keep interactive owner authentication, direct loopback
   TLS, exact Origin/Host, and per-game grants. Keep the production pin empty
   while reviewing each package and runtime separately.
4. Exercise the existing authenticated local HTTPS Install -> Enable -> Launch
   sequence against a synthetic RomM server with authorized open homebrew.
   Use a publisher-verified mGBA build. Compare baseline and routed frame
   hashes, show a real native range request and staged-file cleanup. Run on
   actual Windows x64 first, then ARM64; do not substitute Wine/WSL results.
