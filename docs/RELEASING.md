# Releasing ROMarr

Publishing a stable GitHub release starts the package and store workflows.
Configured channels submit through the `release` environment. Store review,
certification, and public rollout follow each store's process.

## What you do

1. Open the **release PR**: raise `versionCode` and `versionName` in
   `desktop/android/app/build.gradle` and `<Version>` in
   `desktop/windows/ROMarr.Desktop.csproj`. Update the README when an install
   path, a supported platform, or a feature it describes changes. Merge the PR.
2. Publish the release on the merge commit (use its full SHA, a short one is rejected):

   ```bash
   gh release create vX.Y.Z --target <full-sha> --title "ROMarr X.Y.Z" --notes-file notes.md --generate-notes
   ```

   Start with `## New in ROMarr X.Y.Z` and bullets covering user-visible changes
   and platform availability. Those bullets also supply the store and package
   changelogs. GitHub appends the merged PRs, and the README's latest-release
   link follows each stable release automatically.
3. Merge the **packaging PR** that the pipeline opens (below). `nas-packages` waits
   up to 60 minutes after the release for it.
4. Check the `release-pipeline` run for store and package submission results.
   If the repository uses a reviewer gate, approve the `release` deployment.

### Android release rehearsal in a fork

A public fork in the official ROMarr fork network can open a same-repository
`chore/prepare-romarr-X.Y.Z` pull request against its default branch or an
isolated `validation/` branch. The Android release preflight verifies the
repository and exact PR head and base, checks version metadata against the
official release tags, and builds the unsigned AAB and universal APK. The
short-lived fork rehearsal artifacts are clearly named separately from the
official preflight artifacts. No signing keys, store secrets, or publishing
permissions are available to the rehearsal.

## What runs, and when

Jobs using the release environment wait for a reviewer only when that environment has reviewers configured.

| Job | Starts | Needs |
|---|---|---|
| `validate` | at once | Tag is `vX.Y.Z`; the desktop project and the Android build name the same version; `versionCode` is higher than the previous release's; `docker.yml` passed on the tag; the release has the ZIP, the MSIX and `SHA256SUMS.txt` (it waits for `windows.yml` to attach them). |
| `packaging-pr` | at once | Rewrites all store and NAS packages for the tag and opens the PR. Every repeated checksum is checked against the release before the PR exists: source tarball (Flatpak, Homebrew, Synology), image digest (Umbrel, TrueNAS), `SHA256SUMS.txt` (winget). |
| `render-packaging` | at once | Waits up to 60 minutes for that PR to merge, then verifies the merged files, including that the ZIP really contains `ROMarr-X.Y.Z-win-x64/ROMarr.exe`. |
| `android-build` | at once | Builds the App Bundle from the tag with no signing key present, and checks its package, `versionName` and `versionCode`. |
| `play` | after validation | Signs with the upload key, uploads to the closed track with `fastlane supply`. |
| `msstore` | after validation | Downloads the MSIX, checks it against `SHA256SUMS.txt`, submits it with Microsoft's `msstore` CLI. |
| `winget` | after packaging | Opens the new-version PR on `microsoft/winget-pkgs` with `komac`. |
| `homebrew` | after approval | Pushes the merged `packaging/homebrew` formula to `BlizzHacker/homebrew-romarr`. |
| `apple.yml` → `app-store` | after approval | Its own workflow, on every published non-prerelease release. Archives the iPhone/iPad and Mac apps on GitHub's `macos-26` runner (Xcode 26), signs them with Xcode's cloud-managed certificates and uploads both to App Store Connect. They land in TestFlight. |

A prerelease tag (`-alpha.N`, `-beta.N`, `-rc.N`) validates and then stops.
Nothing in the pipeline uploads to, replaces or deletes a GitHub release asset.

## Alpha, beta and rc builds (RomM-style)

ROMarr's stages follow RomM's: one release moves through `vX.Y.Z-alpha.N`,
then `vX.Y.Z-beta.N`, then (when needed) `vX.Y.Z-rc.N`, then `vX.Y.Z`.

| Stage | Who it is for | Docker tags | GitHub release | Stores, winget, Homebrew, Helm, NAS |
|---|---|---|---|---|
| alpha | early testers | `alpha`, `X.Y.Z-alpha.N` | pre-release | no |
| beta | wider testing | `beta`, `X.Y.Z-beta.N` | pre-release | no |
| rc | last check | `rc`, `X.Y.Z-rc.N` | pre-release | no |
| stable | everyone | `latest`, `stable`, `X.Y.Z`, `X.Y`, `X` | latest | yes |
| nightly | developers | `nightly` (every push to `main`) | none | no |

Each Docker tag also has a `-browser` variant. ROMarr's in-app update
channels (Stable, RC, Beta, Alpha, Nightly) read the same tags; see
[UPDATE-CHANNELS.md](UPDATE-CHANNELS.md).

To cut one: once the release PR has raised the version on `main`, open
**Actions → prerelease → Run workflow** and pick alpha, beta or rc. It works
out the next tag (`python3 scripts/release/release_cli.py next --stage beta`
shows it locally), refuses to go backwards (no alpha after a beta of the same
version, nothing for a version already released), checks that every check on
the commit passed, and publishes the GitHub pre-release with `RELEASE_PAT` so
the Docker, Windows and signing workflows start. A pre-release tag only needs
its numeric core to match the desktop project and Android build, so the same
`main` commit can carry alpha, beta and the final release.

Stable releases are cut by hand exactly as above. To give Play testers betas
as well, that would need a separate Play track and a change to `PLAY_TRACK`
handling; today every store gets stable releases only.

ROMarr also tracks RomM's own releases; see [ROMM-COMPATIBILITY.md](ROMM-COMPATIBILITY.md).

## One-time setup (the owner does this)

Grant access in the relevant store, then add secrets under
**Settings > Environments > release > Environment secrets**
unless a row says repository secret.

### 1. The `release` environment

Settings > Environments > **release**:

- **Required reviewers**: leave empty for unattended publishing. Add reviewers if you want to approve each release.
- **Deployment branches and tags**: *Selected*, then add the branch `main` and the tag pattern `v*`.

### 2. Secrets and variables

| Name | Kind | What it is |
|---|---|---|
| `RELEASE_PAT` | repository secret | Fine-grained token on `BlizzHacker/romarr`: Contents and Pull requests, read and write. Opens the packaging PR. A PR opened by the workflow's own token never starts the required checks, so it cannot merge. |
| `PLAY_SERVICE_ACCOUNT_JSON` | environment secret | The whole service-account key file (step 3). |
| `ANDROID_UPLOAD_KEYSTORE_BASE64` | environment secret | The Play **upload** key store, base64 on one line. |
| `ANDROID_UPLOAD_KEYSTORE_PASSWORD` | environment secret | Its store password. |
| `ANDROID_UPLOAD_KEY_ALIAS` | environment secret | The key alias in it. |
| `ANDROID_UPLOAD_KEY_PASSWORD` | environment secret | The key password. |
| `AZURE_AD_TENANT_ID` | environment secret | Microsoft Entra tenant ID (step 4). |
| `AZURE_AD_APPLICATION_CLIENT_ID` | environment secret | The Entra app's client ID. |
| `AZURE_AD_APPLICATION_SECRET` | environment secret | The Entra app's client secret value. |
| `SELLER_ID` | environment secret | Partner Center seller ID. |
| `WINGET_PAT` | environment secret | **Classic** token, scope `public_repo`, from the account that owns the `winget-pkgs` fork. Fine-grained tokens cannot open a PR on someone else's repository. |
| `HOMEBREW_TAP_TOKEN` | environment secret | Fine-grained token on `BlizzHacker/homebrew-romarr` only: Contents, read and write. |
| `APP_STORE_CONNECT_KEY_ID` | environment secret | Key ID of an App Store Connect API key with the **Admin** role (step 7). |
| `APP_STORE_CONNECT_ISSUER_ID` | environment secret | The issuer ID shown above the key list. |
| `APP_STORE_CONNECT_KEY_P8` | environment secret | The whole downloaded `AuthKey_<KEY_ID>.p8` file (its text, or base64 on one line). Apple lets you download it once. |
| `APPLE_TEAM_ID` | environment secret | The 10-character team ID under Membership details at developer.apple.com/account. |
| `PLAY_TRACK` | variable | Track to publish to. Default `alpha`, the closed test track. |
| `PLAY_RELEASE_STATUS` | variable | `completed` (default), `draft`, `halted` or `inProgress`. |
| `PLAY_ROLLOUT` | variable | Optional staged rollout fraction such as `0.1`. Google Play allows it on `production` only; the job refuses it anywhere else. |
| `PLAY_CHANGES_NOT_SENT_FOR_REVIEW` | variable | Set `true` if Play Console has managed publishing on, then press **Send for review** under Publishing overview yourself. |
| `ANDROID_UPLOAD_KEY_SHA256` | variable | Optional. The upload-key certificate SHA-256 Play Console shows; signing refuses any other key. |
| `MS_STORE_PRODUCT_ID` | variable | Defaults to `9PN1VX549NSW`. |
| `MS_STORE_ROLLOUT_PERCENT` | variable | Optional gradual package rollout, 1 to 99. |
| `RELEASE_PACKAGING_AUTOMERGE` | variable | Optional. `true` asks GitHub to merge the packaging PR when its checks pass. Off by default; the repository must allow auto-merge. |

Set `STORE_SECRETS_REQUIRED=true` so missing Google Play or Microsoft Store credentials
fail the job. The scheduled store health workflow checks access and reports failures.

### 3. Google Play

1. Google Cloud Console: create a service account, enable the **Google Play Android
   Developer API** for its project, and create a JSON key for it.
2. Play Console > **Users and permissions** > Invite new users: the service
   account's email address. Grant it access to ROMarr (`org.romarr.android`) with
   **Release to testing tracks**. Add **Release to production** only when you
   promote to production through CI.
3. **The upload key is your decision.** Play only accepts bundles signed with the
   upload key it has registered. The signing key kept on the build server is the
   one in use today (certificate `76ade6d9...868c`) and it stays there: it is not
   used by this pipeline. Choose one:
   - *Recommended, a new upload key.* Create it, register it, and keep the old key off GitHub:

     ```bash
     keytool -genkeypair -v -keystore upload.keystore -alias upload -keyalg RSA -keysize 4096 -validity 9125
     keytool -export -rfc -keystore upload.keystore -alias upload -file upload_certificate.pem
     ```

     Play Console > Test and release > **App integrity** > App signing > **Request upload key reset**
     and give it `upload_certificate.pem`. Wait for Google's confirmation before the first run.
   - *Reuse the existing key.* Only if you decide that key may live in GitHub as an
     environment secret. It cannot be moved back out of GitHub's trust boundary.

   Then store the keystore: `base64 -w0 upload.keystore` (PowerShell:
   `[Convert]::ToBase64String([IO.File]::ReadAllBytes("upload.keystore"))`) into
   `ANDROID_UPLOAD_KEYSTORE_BASE64`, and set `ANDROID_UPLOAD_KEY_SHA256` to the
   fingerprint Play Console lists for the upload key.
4. Production and open testing stay locked until 12 testers have been opted in for
   14 days. The pipeline publishes to the closed track until you set `PLAY_TRACK=production`.
5. The first release of an app that has not finished Play's setup can only be a
   draft. If a run fails with a message about draft apps, finish setup in Play
   Console or set `PLAY_RELEASE_STATUS=draft`.

### 4. Microsoft Store

1. Partner Center > **Account settings** > Tenant: associate your Microsoft Entra tenant
   if none is linked.
2. Partner Center > Account settings > **User management** > Microsoft Entra applications >
   **Add Entra application**: create or pick an app and give it the **Manager** role.
3. In that app, create a **client secret**. Copy its value at once (it is shown once).
   Secrets expire, at most after 24 months: put the expiry in your calendar.
4. Note the **Tenant ID**, the **Client ID**, and your **Seller ID** (Account settings >
   Identifiers, shown as Seller ID or Publisher ID). Add the four `AZURE_AD_*` / `SELLER_ID` secrets.
5. The Store rejects a new submission while another is in certification. If `msstore`
   reports that, wait for certification or delete the pending submission in Partner Center, then re-run.

### 5. winget and Homebrew

`WINGET_PAT` and `HOMEBREW_TAP_TOKEN` are the only setup. The `BlizzHacker/winget-pkgs`
fork already exists. Microsoft's bot validates and installs the winget PR, and a moderator merges it.

### 6. Helm chart on GHCR

`.github/workflows/helm-chart.yml` pushes the chart to
`oci://ghcr.io/blizzhacker/charts/romarr` on every release. GitHub creates a new
package as **private**, and there is no API to change that. So after the first push,
open https://github.com/users/BlizzHacker/packages/container/package/charts%2Fromarr,
go to **Package settings → Danger zone → Change visibility** and choose **Public**.
Until then, anonymous `helm install oci://...` fails. Later pushes keep the visibility.
These two statements come from GitHub's documentation ("Configuring a package's access
control and visibility", checked 2026-12-08). They are not yet verified on this
package; the first release that runs this workflow will confirm them.
Artifact Hub lists the chart once the repository is added there as kind **Helm charts**
with that OCI URL.

### 7. Apple App Store and Mac App Store

The apps live in `desktop/apple/` ([BUILDING.md](../desktop/apple/BUILDING.md)). No Mac
is needed: GitHub's `macos-26` runners build them, free for this public repository.
App Store Connect has accepted only Xcode 26 builds since 28 April 2026.

1. Join the [Apple Developer Program](https://developer.apple.com/programs/enroll/)
   (99 USD a year). Enrolling as an individual shows your legal name as the seller;
   an organization needs a D-U-N-S number. Approval can take up to 48 hours.
2. At [App Store Connect](https://appstoreconnect.apple.com) > **Apps** > **+** >
   **New App**: platforms **iOS** and **macOS**, name **ROMarr**, bundle ID
   **org.romarr.app** (register it first under Certificates, Identifiers & Profiles >
   Identifiers if the list is empty), SKU `romarr`.
3. **Users and Access** > **Integrations** > **App Store Connect API** > **Team Keys** > **+**:
   name it `ROMarr CI`, access **Admin** (Admin lets Xcode create the distribution
   certificates and profiles itself, so there is nothing else to export). Download the
   `.p8` and note the key ID and issuer ID. Add the four secrets above.
4. Run **Apple apps (iOS and macOS)** from the Actions tab with a version such as
   `1.24.2`, or publish a release. Approve `release`. Both builds appear under
   **TestFlight** after Apple's processing (usually under an hour).
5. Before the first App Review: fill in the listing, screenshots, privacy answers
   (the app collects no data) and, under **App Review Information**, a ROMarr server
   address with a demo login. Reviewers cannot test a self-hosted client without one.

## Rehearsing (dry runs)

```bash
gh workflow run release-pipeline.yml -f tag=vX.Y.Z -f dry_run=true
```

A dry run checks the release without publishing packages or updating release
alert issues. Store checks still use their configured credentials in the `release`
environment. The Homebrew job reads the public tap and compares the rendered formula:

| Job | A dry run proves |
|---|---|
| `packaging-pr` | The bump for that tag renders and passes every checksum check; the patch is attached as `packaging-patch`. No branch or PR. |
| `render-packaging` | Packaging is rendered if needed and checked against the release using the same checkout as the rehearsal scripts. |
| `android-build` | The tag builds, and the bundle names the right package and version. |
| `play` | Play accepts the signed bundle for the track (`fastlane supply --validate_only`). |
| `msstore` | The Entra app can read the product. The MSIX matches `SHA256SUMS.txt`. Nothing is submitted. |
| `winget` | `komac submit --dry-run` accepts the manifests. |
| `homebrew` | The formula names the release, passes Ruby syntax validation when Ruby is available, and is compared with the public tap. This check requires no token. |

A change to the pipeline itself also runs the jobs that need no secrets, against
the latest release, on its pull request. Rehearsals use the tested commit's
packaging files, including any new channel manifests added in the PR. Only a
real release waits for packaging to merge into the default branch.

## Rehearsal record

Dry runs on `main` for `v1.18.0`, with no publishing secrets set:

| Run | Result |
|---|---|
| [46332390795](https://github.com/BlizzHacker/romarr/actions/runs/46332390795) | `validate`, `android-build`, `packaging-pr` and `render-packaging` passed; Google Play, winget and Homebrew printed their "secret(s) not set" skip. `msstore` failed: a folded multi-line `run:` broke its secret check. Fixed in #348. |
| [46334341199](https://github.com/BlizzHacker/romarr/actions/runs/46334341199) | Every job green: the four unprivileged jobs passed and all four publishing jobs, Microsoft Store included, skipped cleanly. |

These historical runs exercised the credential-free jobs and the skip paths. A live Homebrew update requires a tap token with write access.

## Re-running

Every publishing step is safe to run again for the same tag.

| Channel | A second run |
|---|---|
| Packaging PR | Does nothing if packaging already names the version, or if a branch or PR for it exists (open, merged or closed). |
| Google Play | A `versionCode` already uploaded is reported and left alone. |
| Microsoft Store | A submission already naming the version is left alone. |
| winget | A version already in `winget-pkgs`, or an open PR for it, is left alone. |
| Homebrew tap | Identical content is left alone; a tap that is already newer is never overwritten. |

To re-run one tag after a fix, use **Re-run failed jobs**, or dispatch the
workflow with `dry_run=false`.

## Store safeguards

Every stable release reaches Google Play and the Microsoft Store from this pipeline. These keep it that way:

- **versionCode.** The required `test` check runs `release_cli.py check-bump`. A pull request that changes the version without raising the Android `versionCode` above the latest release's, or that moves the version backwards, cannot merge. Play refuses a versionCode it has seen.
- **Missing secrets fail.** With the `release` environment variable `STORE_SECRETS_REQUIRED=true`, a store whose secret disappears fails the run instead of skipping quietly.
- **Website-made Store drafts.** The Store API can only commit or delete submissions the API created. Never start a submission in the Partner Center website. If one exists, the Store job stops and says exactly what to click.
- **Alerts.** Any failed publishing job opens a `Release pipeline failed` issue, and the next successful run closes it.
- **Weekly health check.** `store-health.yml` runs every Monday. It proves both stores' credentials, checks for a stray Store draft, and warns 30 days before the Partner Center key expires (`MS_STORE_KEY_EXPIRES`, YYYY-MM-DD). Failures open a `Store publishing health check failed` issue. It uses the `release` environment's secrets, so adding required reviewers to that environment would also hold the weekly check (and every store update) until someone approves.

## If something fails

- `validate` reports a version mismatch: fix the release PR's files. A tag cannot be moved
  (the "Immutable release tags" ruleset), so publish the next patch version.
- The packaging PR is not merged within 60 minutes: merge it, then re-run
  `render-packaging` and the jobs after it. `nas-packages` can be re-run the same way.
- A store rejects the upload: nothing was changed on the GitHub release. Fix the cause
  and re-run that job.
- Wrong build published to Play: halt the release in Play Console. The pipeline never promotes
  past the track set in `PLAY_TRACK`.

## What stays manual

- Store listings, screenshots and Play's content and data-safety forms.
- App Store Connect: the app record, listing, screenshots, privacy answers, the reviewer demo server, and pressing **Submit for Review**.
- Moving Play from closed testing to production (Play's 12 testers for 14 days rule applies).
- Merging the packaging PR (CodeRabbit and the required checks still apply), unless you opt into `RELEASE_PACKAGING_AUTOMERGE`.
- The Android preview APK attached to the GitHub release, and updating your own servers.
