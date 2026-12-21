# Supply chain: what is checked, what is signed, how to verify

This page says what ROMarr's build pipeline does about the security of what it
ships, and where it stops. It describes what is in the repository's workflows
today; nothing here is a promise about tools that are not wired up.

For how to report a vulnerability and what ROMarr protects at run time, see
[`SECURITY.md`](../SECURITY.md).

## Checks on the repository

| Check | Runs | Blocks a merge? | Results |
|---|---|---|---|
| CodeQL (Python, Actions, C#, JavaScript, Java/Kotlin, Ruby) | every push and pull request to `main`, weekly | No (not a required check) | Security tab → Code scanning |
| [OpenSSF Scorecard](../.github/workflows/scorecard.yml) | push to `main`, weekly, branch-protection changes | No | Security tab; published at scorecard.dev |
| [OSV-Scanner](../.github/workflows/osv-scanner.yml) | pull requests that change a dependency manifest | No | Fails only on vulnerabilities the change introduces |
| [Trivy image scan](../.github/workflows/trivy.yml) | weekly, every release, after each nightly publish (per image that published), pull requests that change a Dockerfile, docker/, a lock file or requirements | Only a fixable CRITICAL on a Dockerfile pull request, and it is not a required check | Job summary; fixable HIGH and CRITICAL in Code scanning |
| Dependabot security updates | continuous | No | Pull requests |
| [Dependabot version updates](../.github/dependabot.yml) | weekly, grouped, capped | No | Pull requests |
| GitHub secret scanning with push protection | every push | Blocks the push | Security tab → Secret scanning |
| CodeRabbit review ([`.coderabbit.yaml`](../.coderabbit.yaml)) | every pull request | Review threads must be resolved | Pull request comments |
| [ClusterFuzzLite](../.github/workflows/clusterfuzzlite.yml) (Atheris targets in [`fuzz/`](../fuzz)) | pull requests that change `romarr/` or `fuzz/` (90 s), weekly (10 min) | No | Findings in Code scanning |
| [Gradle wrapper validation](../.github/workflows/gradle-wrapper-validation.yml) | changes to the checked-in `gradle-wrapper.jar` | No | Fails if the jar is not an official Gradle release |
| [SonarCloud](../.github/workflows/sonarcloud.yml) and [Snyk](../.github/workflows/snyk.yml) | only once the maintainer adds `SONAR_TOKEN` / `SNYK_TOKEN` | No | Skipped, and says so, until then |

The six required checks on `main` (`test`, `image`, `image-browser`, the native
desktop proof and the two `source-smoke` jobs) are unchanged by this tooling.

## What a release carries

| Artifact | Integrity | Provenance | SBOM |
|---|---|---|---|
| Container images `ghcr.io/blizzhacker/romarr` (standard and `-browser`) | cosign keyless signature | GitHub build-provenance attestation | SPDX, attached to the release and attested against the image digest |
| Windows ZIP and unsigned MSIX | `SHA256SUMS.txt`, cosign signature bundle (`<file>.sigstore.json`) | GitHub build-provenance attestation | Source SBOM covers them |
| NAS packages (Synology `.spk`, QNAP `.qpkg`, Asustor `.apk`) | cosign signature bundle (`<file>.sigstore.json`) | GitHub build-provenance attestation | Source SBOM covers them |
| Source tree | git tag | n/a | `ROMarr-<version>-source.spdx.json` on the release |
| Android APK | cosign signature bundle added after upload (see below) | **none** | none |

Signing and attestation start with the first release cut from a commit that
contains these workflows, and with the `nightly` image published after they
merged. **Releases and images from before that (1.18.0 and earlier) are not
signed or attested.** The release workflow checks signature and provenance for
each release image and fails visibly if either is missing.

The Android APK is built outside CI (see [`docs/ANDROID.md`](ANDROID.md)), so
GitHub cannot attest its provenance. The signing workflow signs the file as it is
attached at signing time, so a later change to it is detected; it does not show the
file was unchanged between upload and signing, and says nothing about how it was built. Download it
only from the official release page, and prefer the Google Play build where you
can. The Microsoft Store, winget, Homebrew, Unraid and other store listings are
submitted from these same releases but are separate distribution channels with
their own controls.

## Verifying a release image

Replace `1.20.0` with the version you pulled.

**Signature (cosign).** The signing identity is the `docker.yml` workflow of this
repository, run from a release tag (or from `main` for `nightly`):

```bash
cosign verify ghcr.io/blizzhacker/romarr:1.20.0 \
  --certificate-identity-regexp '^https://github\.com/BlizzHacker/romarr/\.github/workflows/docker\.yml@refs/(tags/v[0-9].*|heads/main)$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

**Build provenance (GitHub CLI):**

```bash
gh attestation verify oci://ghcr.io/blizzhacker/romarr:1.20.0 --repo BlizzHacker/romarr
```

**SBOM.** Download `ROMarr-1.20.0-image.spdx.json` (or `-image-browser`) from the
release page, or verify the attestation stored with the image:

```bash
gh attestation verify oci://ghcr.io/blizzhacker/romarr:1.20.0 --repo BlizzHacker/romarr \
  --predicate-type https://spdx.dev/Document/v2.3
```

**Any release file (cosign signature bundle).** Files attached to a release are
signed by the [`sign-release-assets`](../.github/workflows/sign-release-assets.yml)
workflow, which attaches `<file>.sigstore.json` next to each. It waits until the
list of attached files has stopped changing for 10 minutes before signing, so a file
attached later than that (or uploaded by hand afterwards) has no bundle until the
workflow is run again for that tag. The signature says this repository's workflow
saw exactly these bytes attached to the release; it is not a build-provenance claim.

**Status:** the workflow ran on 2026-11-30 for v1.16.0, v1.16.1, v1.17.0, v1.18.0 and
v1.19.0, which predate it, so those signatures carry a later signing time than the
publish time. A v1.18.0 download verified against its bundle with cosign outside CI,
and a copy with one byte appended failed verification. It has not yet run for a release
published after it existed; the first such release is its next real test.

```bash
cosign verify-blob ROMarr-1.20.0-win-x64.zip \
  --bundle ROMarr-1.20.0-win-x64.zip.sigstore.json \
  --certificate-identity-regexp '^https://github\.com/BlizzHacker/romarr/\.github/workflows/sign-release-assets\.yml@refs/(tags/v[0-9].*|heads/main)$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

**Windows and NAS packages:**

```bash
gh attestation verify ROMarr-1.20.0-win-x64.zip --repo BlizzHacker/romarr
sha256sum -c SHA256SUMS.txt --ignore-missing
```

A passing check proves the file came from this repository's workflow on the
stated commit and was not altered afterwards. It does not prove the code is free
of vulnerabilities; that is what the scans above are for.

## Known limits

- **Scan results are reported, not gated.** A scanner finding does not stop a
  release, because the published image already exists when the scan runs and
  most Debian advisories have no fix available. Findings are tracked as work.
- **CI installs are hash-pinned; the shipped images' are not yet.** The test and Snyk jobs
  install from `locks/ci.txt` with `pip install --require-hashes` (regenerate with
  `scripts/lock-requirements.sh`). The Dockerfiles still install from the ranges in
  `requirements.txt`, because the Proxmox installer and the updater read the `rom-hub`
  line out of the Dockerfile; hashing those installs needs that change coordinated
  with them and is tracked as follow-up work. Dependabot does not update `locks/`;
  regenerate it when a dependency alert names a package in it.
- **`requirements.txt` holds ranges** (`requests>=2.31`), not a lock file, so a
  source scan resolves them to versions the shipped image may not contain. The
  image scan is the reliable one, which is why OSV-Scanner has no scheduled
  full-source run.
- **Image SBOMs describe the `linux/amd64` variant.** The generator runs on an
  amd64 runner and reads that platform from the multi-architecture image; the
  arm64 and armv7 builds use the same Dockerfile and requirements, but they
  have no SBOM of their own.
- **No coverage figure is published.** SonarCloud, once enabled, shows static
  analysis only.
- **Fork pull requests** do not receive repository secrets, so SonarCloud and
  Snyk skip on them by design.

## Maintainer setup (only the project owner can do these)

1. **SonarCloud:** sign in with GitHub, import the repository, turn off
   Automatic Analysis, add the `SONAR_TOKEN` secret. See the header of
   `.github/workflows/sonarcloud.yml`.
2. **Snyk:** create the account, add the `SNYK_TOKEN` secret; set the variable
   `SNYK_CODE_ENABLED=true` for Snyk Code.
3. **OpenSSF Best Practices badge:** register the project and paste the prepared
   answers from [`OPENSSF-BEST-PRACTICES.md`](OPENSSF-BEST-PRACTICES.md).
4. **Optional:** in repository settings → Code security, enable *secret scanning
   non-provider patterns* and *validity checks*.

Add a README badge for a service only after that service has produced a real
result for this repository.
