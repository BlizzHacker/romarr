# ROMarr #711 native companion developer verification

An opt-in local verification, not a release job. Recorded run: exact ROMarr 727cffc49af0078c287ef2b2c367cd07a4496037; reviewed ROM Hub 63f094259df6f6540d24610930ff3a4d2e83ae7e; joonboi RomM-On-Demand d2967c60596eba4451b16b88ba9c0f2bf56d0b78 (MIT). Use a disposable Debian 13 amd64 environment as an unprivileged user. Do not attach personal libraries, copy credentials or update global CA stores. No repository must embed the input executables or ROM.

## Authoritative inputs

- [Debian mGBA package](https://packages.debian.org/trixie/libretro-mgba), MPL-2.0 plus file-specific Debian notices. Authenticate trixie InRelease with Debian’s archive keyring and verify Packages.xz against its SHA-256 entry. Verify mGBA 0.10.5+dfsg-1 amd64 (DEB SHA 1d9453b2ca123f1ff56ab5a5ab0c3b41a402df83f37578c90843fe40042e720c), nlohmann-json3-dev 3.11.3-2.1 (SHA 741a6a32f61a14eaf9560ba1814b27da8e78fa3b9bed9e8867ab46316ddf3793) and libsqlite3-dev 3.46.1-7+deb13u2 (SHA 56e1945d52292b506c1f0bcb77543fea289ccee857c478dcddded40226e1594d) against the signed index. Extract with dpkg-deb -x in scratch; do not install the DEBs on the host. Extracted mGBA core SHA 1ebfd9fe60ead75a5f949b617775a38febffd0cc13ac4f0eef14ab9cc1b6602f. Read distributed license notices before use.
- [mGBA libretro interface header](https://github.com/mgba-emu/mgba/blob/26b7884bc25a5933960f3cdcd98bac1ae14d42e2/src/platform/libretro/libretro.h) SHA 7e61792e17843954a71bf52b2e88c571baa07436519fa708ed487785a109ceb8.
- [Original Mooneye release archive](https://gekkio.fi/files/mooneye-test-suite/mts-20260714-0944-31510e1/mts-20260714-0944-31510e1.tar.xz), MIT, copyright Joonas Javanainen. Archive SHA 6d4fdda2f1d8d2f5f51b0ff3f6f3cc2fbae047aa395a39c82bda3a0e7cbd2641. Extract only acceptance/timer/div_write.gb (SHA 2be1e4da6fa24b9123d2a8bae47dd0d6f5e97e1855186c0c0f49e6d213eebfff) and the MIT license. No retail ROM or BIOS.
- Build the reviewed ROM Hub wheel with setuptools 82.0.1 and SOURCE_DATE_EPOCH=1780000000. Exact fixture wheel SHA 3354716e56658717967a0c96f768e2bfe36ff0eb11c273206b5f0624258396ae; resource SHA 08104389ac8e4d231831d4b1d7c0a078058565f796d47db8f602c30f0bf72a5c. Test digest only, not verified publisher signature or a production pin. Keep the private reviewed sources/wheel private.

## Build/run

Create a new scratch directory. Prepare a disposable Python 3.13 venv using ROMarr's hash-locked CI requirements before removing external egress. Build the already reviewed native checkout in scratch with its release CMake flags (Release, shared ABI, tests disabled, use the distro libcurl shared library). Locate its libromm.so.1.1.0 and set the exact freshly built SHA as the fixture's existing host hash; the reference direct-compiler build using the same source/headers produced bc0b559f50077210cf354a0de8e6f2fbf9d2335453c3024d81423c520e1c0715. Build the C frame harness against the pinned core and interface header. The emulator entrypoint checks the cartridge SHA then runs the frame harness for 240 callbacks. Never load a BIOS. Use an unprivileged private mount namespace and mount a new one-day certificate issued only for 127.0.0.1 on its process CA file, with environment cleared (no inherited proxy/auth variables). Two fixture listeners bind 127.0.0.1 only. Where supported, remove all non-loopback egress before launch; the reference worker did not support bringing up a nested network namespace or socket tracing, so there is no packet-capture claim.

Use fresh random synthetic fixture secrets. Use only process-local overrides for the pinned fixture descriptor; assert the compiled production pins are empty before those overrides. The protocol fixture responds to Basic auth probe with HTTP 401 and Content-Length: 0, then serves one synthetic RomM result (selected ROM 123/file 456), including a strong ETag and correct Content-Range and length on the 206 bytes. Set up the real ROMarr runtime with only the local mGBA wrapper. Over the actual HTTPS API, require: local password login → no-pin launch 404 → verified install → install-only launch 404 → explicit enable → eligible selected game → launch 202 → same-owner job reaches finished. Verify the recorded native range request, the staged cartridge's SHA, and that the staged file no longer exists. Do not turn any failure into a skipped test. If a required dependency or trust gate fails, stop rather than using an unverified substitute.

## Exact proof receipt

Two Linux repeats passed via actual API, real native ABI and real mGBA. 240 frames at 160×144; 233 nonuniform. Expected frame SHA 225d840117b1bec5148138824298f330967c5b73dd77f743298824dbd604a95c. Receipt SHA 53f4d68eb4cee4f748e941c251020bb430d60101023e0dea1022fa6f40adb844. Separate Windows Edge proof used actual buttons with a synthetic controller. This proves staged Download & Play for a licensed test cartridge, not streaming before full transfer, public availability, other platforms, personal libraries or commercial game support.


## Ubuntu packaged Download & Play proof (Linux x86_64 only)

Verified twice in an unprivileged Ubuntu 24.04 x86_64 scratch environment.
Nothing was installed into the operating system. The test used a scratch copy
of ROMarr `329e5c8`, the published and attested ROM Hub `0.1.0rc1` wheel,
and the compiled descriptor digest in that copy only. There was no runtime
override of the reader or pin; the repository default remains empty.

- [joonboi’s MIT-licensed engine](https://github.com/joonboi/RomM-On-Demand/tree/d2967c60596eba4451b16b88ba9c0f2bf56d0b78):
  exact source revision `d2967c60596eba4451b16b88ba9c0f2bf56d0b78`,
  archive SHA-256
  `b572f7e25e4dce4e8b655a88ad386a446886097d4c5428ef81753a918c411efd`.
  Locally compiled ABI 1 library SHA-256:
  `cd76ce574a7a6bb18c973cc3bc777a60f9ee824a3e42b05207f8c38c40702629`.
  This is not a hash for an upstream prebuilt.
- Ubuntu archive-signed packages: GCC `13.3.0-6ubuntu2~24.04.1`,
  libretro mGBA `0.10.2+dfsg-1.1build3`, SQLite, libcurl, OpenSSL and
  nlohmann-json. Packages were downloaded without installing, checked against
  Ubuntu's apt SHA-256 records, and extracted to scratch. The package receipt
  SHA-256 is `ac769d8a75284bb114030a2c87b16eb242e0bc33a58856a6ae6f14ea7c4cfa3e`.
- The MIT Mooneye test cartridge and mGBA interface header are the exact
  authorized inputs listed above. No retail ROM, BIOS, or credentials.

Use the same frame harness and HTTPS fixture above. Build the engine as a
release C++17 shared library using its checked-in `src/exports.map` and
ABI 1 SONAME, linking Ubuntu SQLite, OpenSSL and libcurl. Stage the verified
public wheel and fixed descriptor using the
[release handoff](../../docs/ROM-HUB-COMPANION-RELEASE-HANDOFF.md). In the
scratch package, compile only that reviewed descriptor digest; leave public
source unchanged. The fixture reads the descriptor from the fixed package
path and does not substitute the reader. Baseline the frame harness directly
against the test cartridge, then invoke the emulator through the local HTTPS
launch endpoint; require the same frame checksum and deleted staged cartridge.

Use an unprivileged private user, mount and network namespace with only
loopback enabled. Bind the test CA and owner-controlled scratch path inside
the namespace only. The ROMarr process uses the default native loader; its
custom loader-override rejection was verified rather than disabled. Only
the independent emulator fixture process receives the path for its
distribution-extracted core.

Observed sequence: TLS password login, Install, pre-enable launch refusal,
Enable, launch accepted, real authenticated RomM byte-range transfer, real
mGBA emulator, staged-file cleanup. All 240 frames were 160×144; 233 were
nonuniform. Baseline and routed frame SHA-256:
`225d840117b1bec5148138824298f330967c5b73dd77f743298824dbd604a95c`.
Playback receipt SHA-256:
`b5ebe7ddcf3be10591750d2d89214c184a14770deac77a560e2a2420164bcf6f`.

This is staged Download & Play, not pre-completion streaming. It does not
establish a distributed native installer, signed mobile package, production
companion pin, support for other operating systems, or retail-game behavior.


## Build-only Linux x86_64 distribution receipt

The local recipe below builds a reviewable native output; it is not run by
ordinary ROMarr builds, doesn't install packages, and doesn't publish. Prepare
the exact upstream source archive and the Ubuntu 24.04 packages from signed
Ubuntu archive records, as above. The script validates the supplied files
against the reviewed source digest and checked-in package lock before use.

```sh
bash scripts/romm-on-demand-abi/build-linux-amd64-receipt.sh \
  /path/to/pinned-source.tar.gz /path/to/downloaded-debs /path/to/new-scratch-output
(cd /path/to/new-scratch-output && sha256sum --check SHA256SUMS)
```

Output includes only the native library, upstream copyright/license, notice,
build-input lock, and build receipt. Ubuntu and emulator dependencies aren't
distributed. The receipt captures source, compiler, recipe, dependency lock,
ELF dependencies and output digests. It is not a signed publisher attestation.
A future release job should sign the complete output set from a reviewed
workflow before it can be independently approved for packaging.

Two independent scratch builds matched byte-for-byte at native SHA-256
`a5224a21973122e40e912a5df89413d2b6c9595b15100a603a6fe91df62be73e`.
A mismatched source was refused without output. The new library also passed
the same no-egress HTTPS -> mGBA Download & Play fixture, not streaming.


### Build-only GitHub proof

`romm-on-demand-linux-build-proof.yml` may run from an ordinary, existing
owner-preview-branch push only when that workflow file itself changes, in
the canonical repository and by its exact owner account. Forks, pull requests,
branch creation, tag and force pushes do not activate this route. The owner
can also manually dispatch it on the project main or preview branch once the
workflow is on the default branch. It builds the same locked Linux x86_64 ABI
using the Ubuntu archive-signed snapshot from 2026-12-10 UTC. The APT config
and historical snapshot exception are confined to scratch; exact checked-in
package hashes and the upstream archive hash are still mandatory.

The build job has read-only source access and no signing or publishing
permissions. A separate hosted job validates the exact six regular output
files and their manifest, then requests GitHub provenance attestations without
checking out source or executing the native library. The workflow uploads only
a seven-day CI artifact; it neither creates a tag nor release, and ordinary
ROMarr packages don't consume it.

Verify any artifact under review with GitHub CLI: check each file against
`SHA256SUMS` (and attest the manifest itself), using repository
`BlizzHacker/romarr`, exact source ref and SHA, signer workflow
`BlizzHacker/romarr/.github/workflows/romm-on-demand-linux-build-proof.yml`,
and `--deny-self-hosted-runners`. The local receipt is not a GitHub
attestation. Runtime playback and CI build provenance are separate checks.
