# OpenSSF Best Practices: prepared answers for the passing level

This page holds the answers for the **passing** level of the
[OpenSSF Best Practices badge](https://www.bestpractices.dev/), so registering is
a matter of pasting. The badge is awarded by bestpractices.dev after the project
owner registers and submits the form; nothing here is a badge, and the README
shows none until the project has one.

The criteria and their wording are those published at
[bestpractices.dev/criteria/0](https://www.bestpractices.dev/en/criteria/0)
(`MUST` = required, `SHOULD` = required unless justified, `SUGGESTED` = optional).
Answers were checked against the repository on 2026-11-30. If the form's wording
has changed since, read the question and adapt the justification; the evidence
holds. `Met` and `N/A` items are ready to paste. Items marked **Owner to
confirm** state something only the maintainer can attest.

## How to register (project owner)

1. Sign in at <https://www.bestpractices.dev/> with GitHub.
2. *Get Your Badge Now* → pick `BlizzHacker/romarr` (repository URL
   `https://github.com/BlizzHacker/romarr`, homepage `https://romarr.app`).
3. Work through the form with the answers below; the form autofills several.
4. When the project shows *passing*, add the badge to the README using the
   project number the site assigns:
   `[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/<ID>/badge)](https://www.bestpractices.dev/projects/<ID>)`.

Base URL for evidence links: `https://github.com/BlizzHacker/romarr/blob/main/`
(written `…/` below).

## Basics

| Criterion | Answer | Justification and URL |
|---|---|---|
| `description_good` | Met | The README opens with what ROMarr does: "The *arr for games. Find games, verify ROMs, and import them into your library." <https://github.com/BlizzHacker/romarr#readme> |
| `interact` | Met | README links install steps, issue tracker, Discord, and contribution guidance. <https://github.com/BlizzHacker/romarr#readme> |
| `contribution` | Met | `CONTRIBUTING.md` explains the process (issue first for large changes, pull requests, required checks, review). …/CONTRIBUTING.md |
| `contribution_requirements` | Met | `CONTRIBUTING.md` lists requirements: tests, Conventional Commits, naming and security rules, required checks; `AGENTS.md` details the code invariants. …/CONTRIBUTING.md |
| `floss_license` | Met | MIT licence. …/LICENSE |
| `floss_license_osi` | Met | MIT is OSI-approved. |
| `license_location` | Met | `LICENSE` at the repository root. …/LICENSE |
| `documentation_basics` | Met | Install, first setup, features and per-topic guides under `docs/`. …/docs/INSTALL.md , …/docs/GETTING-STARTED.md |
| `documentation_interface` | Met | The REST API is described by an OpenAPI document served at `/api/v1/openapi.json`; a test (`tests/test_openapi.py`) keeps every route registered in it. …/docs/FEATURES.md |
| `sites_https` | Met | Repository (github.com), downloads (github.com releases, ghcr.io) and the project site (romarr.app) are all served over HTTPS. |
| `discussion` | Met | GitHub issues (searchable, addressable by URL, no proprietary client) and a Discord server. <https://github.com/BlizzHacker/romarr/issues> |
| `english` | Met | Documentation, issues and code comments are in English. |
| `maintained` | Met | Commits on nearly every day (121 in the week 2026-11-23 to 2026-11-29) and a release every few days (1.11.3 to 1.18.0 between 2026-11-18 and 2026-11-29). <https://github.com/BlizzHacker/romarr/releases> |

## Change control

| Criterion | Answer | Justification and URL |
|---|---|---|
| `repo_public` | Met | Public git repository. <https://github.com/BlizzHacker/romarr> |
| `repo_track` | Met | Git records what, who and when; changes land through pull requests. |
| `repo_interim` | Met | Work is developed on branches and merged to `main` through pull requests between releases, not only at release time. <https://github.com/BlizzHacker/romarr/pulls?q=is%3Apr+is%3Amerged> |
| `repo_distributed` | Met | git. |
| `version_unique` | Met | Each release has a unique version and tag (`v1.18.0`); the tag ruleset makes release tags immutable. <https://github.com/BlizzHacker/romarr/tags> |
| `version_semver` | Met | Semantic Versioning (`MAJOR.MINOR.PATCH`, pre-releases as `-alpha.N`, `-beta.N`, `-rc.N`). |
| `version_tags` | Met | Every release is a git tag. <https://github.com/BlizzHacker/romarr/tags> |
| `release_notes` | Met | Each GitHub release carries a human-written summary of what changed and who is affected, not a commit log. <https://github.com/BlizzHacker/romarr/releases> |
| `release_notes_vulns` | Met | Release notes name fixed vulnerabilities: v1.11.3 identifies GHSA-rqvw-wx7h-5xq2, who is affected and how to update, published about an hour after the advisory was opened. <https://github.com/BlizzHacker/romarr/releases/tag/v1.11.3> (No fixed vulnerability to date had a CVE; the GHSA id is the public identifier.) |

## Reporting

| Criterion | Answer | Justification and URL |
|---|---|---|
| `report_process` | Met | Issue forms and `SUPPORT.md` describe how to report bugs. <https://github.com/BlizzHacker/romarr/issues/new/choose> |
| `report_tracker` | Met | GitHub issues. |
| `report_responses` | Met | Of the 109 issues opened since 2026-01-01 (read 2026-11-30), every one has received a comment or been closed by a maintainer. **Owner to confirm** the figure still holds when you submit. <https://github.com/BlizzHacker/romarr/issues?q=is%3Aissue> |
| `enhancement_responses` | Met | Same tracker and same record; enhancement requests are answered or closed the same way. **Owner to confirm.** |
| `report_archive` | Met | Public issue tracker with full history. <https://github.com/BlizzHacker/romarr/issues?q=is%3Aissue> |
| `vulnerability_report_process` | Met | `SECURITY.md` publishes the process. …/SECURITY.md |
| `vulnerability_report_private` | Met | Private reports go through GitHub security advisories (private vulnerability reporting); `SECURITY.md` says so. <https://github.com/BlizzHacker/romarr/security/advisories/new> |
| `vulnerability_report_response` | Met | Three private reports in the last 6 months were handled as advisories (GHSA-rqvw-wx7h-5xq2 published and fixed in 1.11.3 the day it was opened; GHSA-chj4-57ch-q5p6 and GHSA-8x4v-r6j4-f3j6 closed). `SECURITY.md` commits to an acknowledgement within a week. **Owner to confirm** each was acknowledged within 14 days. |

## Quality

| Criterion | Answer | Justification and URL |
|---|---|---|
| `build` | Met | `Dockerfile` and `Dockerfile.browser` rebuild the images from source; the Windows package builds with `scripts/build-windows-desktop.ps1`; CI does both on every pull request. …/.github/workflows/docker.yml |
| `build_common_tools` | Met | Docker/buildx, pip, .NET SDK, Gradle. |
| `build_floss_tools` | Met | Buildable with FLOSS tools only (Python, Docker, .NET, Gradle). |
| `test` | Met | A pytest suite under `tests/`, released with the source under the same MIT licence; run with `python -m pytest tests/ -q` (documented in `CONTRIBUTING.md` and `AGENTS.md`). …/tests |
| `test_invocation` | Met | Standard `pytest` invocation. |
| `test_most` | Unmet (suggested) | Coverage is not measured today, so no claim is made. Leave unanswered or *Unmet*. |
| `test_continuous_integration` | Met | Every pull request runs the suite and builds on GitHub Actions. …/.github/workflows/docker.yml |
| `test_policy` | Met | `CONTRIBUTING.md` and the pull request template require tests for new behaviour and a regression test for every fix. …/CONTRIBUTING.md |
| `tests_are_added` | Met | Recent major changes carry tests; for example the TorBox support change (#337, 2 test files) and the Lite setup change (#339, 4 test files). <https://github.com/BlizzHacker/romarr/pulls?q=is%3Apr+is%3Amerged> |
| `tests_documented_added` | Met | Stated in `CONTRIBUTING.md` and the pull request template. …/.github/PULL_REQUEST_TEMPLATE.md |
| `warnings` | Met | CodeQL runs on every push and pull request; CodeRabbit runs `ruff`, `semgrep`, `hadolint`, `actionlint` and `zizmor` on every pull request ([`.coderabbit.yaml`](../.coderabbit.yaml)). **Owner to confirm** CodeRabbit remains installed on the repository. |
| `warnings_fixed` | Met | Findings are addressed in review before merge; code scanning has no open alerts. <https://github.com/BlizzHacker/romarr/security/code-scanning> |
| `warnings_strict` | Unmet (suggested) | Not claimed. |

## Security

| Criterion | Answer | Justification and URL |
|---|---|---|
| `know_secure_design` | **Owner to confirm** | Evidence: `SECURITY.md` documents the threat model and what is and is not protected; `tests/test_security_claims.py` asserts the claims against the code (open routes, scrypt parameters, cookie flags, secrets masking). The form needs the maintainer's own attestation. |
| `know_common_errors` | **Owner to confirm** | Evidence: `SECURITY.md` and `AGENTS.md` cover path traversal and zip-slip, authentication bypass, credential logging, SSRF boundaries, plugin confinement, and the fail-closed state-file rule, each with a test. The form needs the maintainer's own attestation. |
| `crypto_published` | Met | scrypt, HMAC-SHA256, TOTP (RFC 6238), OIDC with PKCE (RFC 7636) and TLS from the Python standard library; no custom algorithms. …/SECURITY.md |
| `crypto_call` | Met | Uses `hashlib`, `hmac`, `secrets` and `ssl` from the standard library; implements no primitive itself. |
| `crypto_floss` | Met | All of it is available in FLOSS. |
| `crypto_keylength` | Met | API keys are 128 bits from `secrets.token_hex(16)`; passwords use scrypt (N=2^14, r=8, p=1) with a 16-byte salt; sessions are HMAC-SHA256. TLS is provided by the operator's proxy or the standard library defaults (TLS 1.2 minimum for NNTP). |
| `crypto_working` | Met | No MD4, MD5, DES or RC4 in any security mechanism. MD5 and SHA-1 appear only for ROM dump identification (`romarr/dat.py`, marked `usedforsecurity=False`) and for a non-security cache key. TOTP uses HMAC-SHA1 because that is what RFC 6238 authenticator apps implement. |
| `crypto_weaknesses` | Met | The only SHA-1 in a security mechanism is TOTP's HMAC-SHA1, kept for authenticator-app interoperability and not weakened by SHA-1 collision attacks. Disclosed here rather than hidden. |
| `crypto_pfs` | N/A | ROMarr implements no key-agreement protocol; TLS is terminated by the operator's reverse proxy or the standard library. |
| `crypto_password_storage` | Met | Passwords are stored as per-call salted scrypt hashes (`romarr/auth.py`), never plaintext. …/SECURITY.md |
| `crypto_random` | Met | Keys, nonces, state and claim codes use `secrets`; `random` is not used in the authentication, OIDC, TOTP or federation modules. |
| `delivery_mitm` | Met | Source, releases, images and the Proxmox installer are fetched over HTTPS (github.com, ghcr.io); images are cosign-signed and releases carry attestations from the first release containing the supply-chain workflows. …/docs/SUPPLY-CHAIN.md |
| `delivery_unsigned` | Met | No hash is fetched over HTTP; `SHA256SUMS.txt` comes from the same HTTPS release page, and attestations can be verified with `gh attestation verify`. |
| `vulnerabilities_fixed_60_days` | Met | No open Dependabot, code-scanning or secret-scanning alerts and no unfixed published advisory as of 2026-11-30. The Trivy image scan lists fixable base-image findings in pip's vendored packages; they are tracked as work and are not reachable ROMarr code. <https://github.com/BlizzHacker/romarr/security> |
| `vulnerabilities_critical_fixed` | Met | The one high-severity advisory (GHSA-rqvw-wx7h-5xq2) was fixed and released within hours of the report. <https://github.com/BlizzHacker/romarr/security/advisories/GHSA-rqvw-wx7h-5xq2> |
| `no_leaked_credentials` | Met | Secret scanning with push protection is on. A gitleaks run over all 913 commits on 2026-11-30 found 7 matches, all test fixtures (the RFC 6238 test secret and dummy tokens in `tests/`); none is a working credential. |

## Analysis

| Criterion | Answer | Justification and URL |
|---|---|---|
| `static_analysis` | Met | CodeQL (Python, Actions and more) runs on every pull request and push to `main`. <https://github.com/BlizzHacker/romarr/security/code-scanning> |
| `static_analysis_common_vulnerabilities` | Met | CodeQL's default query suite and Semgrep (via CodeRabbit) include vulnerability rules. |
| `static_analysis_fixed` | Met | No open code-scanning alerts as of 2026-11-30. |
| `static_analysis_often` | Met | On every commit to a pull request and every push to `main`, and weekly. |
| `dynamic_analysis` | Unmet (suggested) | CI boots the built image and checks the sign-in gate and health endpoint, but that is a smoke test, not a dynamic analysis tool. Not claimed. |
| `dynamic_analysis_unsafe` | N/A | ROMarr is written in Python, C#, Kotlin and shell; none is memory-unsafe code. |
| `dynamic_analysis_enable_assertions` | Unmet (suggested) | Not claimed. |
| `dynamic_analysis_fixed` | N/A | No exploitable vulnerabilities have been found by dynamic analysis, because none is run. |

## What to do with *Unmet*

Every `SUGGESTED` item left *Unmet* still allows the badge. The `MUST` and
`SHOULD` items above are all answered *Met* or *N/A* with a justification, except
the ones marked **Owner to confirm**, which depend on the maintainer's own
knowledge or on the state of the tracker on the day the form is submitted.
