# Android preview build proof

## System Health support ZIP (2026-12-17)

- Pull request #722 source head: `71dbaa9eec4b3f78fbc47cc42b17aa7bfce58d6c`.
- [GitHub build](https://github.com/BlizzHacker/romarr/actions/runs/50047378439):
  Temurin JDK 17, Python 3.13, Gradle 9.9.3, Android Gradle Plugin 9.5.3,
  Chaquopy 17.2.0, Android SDK API 36 and Build Tools 36.0.0. Build the
  debug app and instrumentation APK using:

  ```sh
  ROMARR_BUILD_PYTHON="$(command -v python)" ./scripts/build-android.sh assembleDebug assembleDebugAndroidTest
  ```

- [Debug artifact](https://github.com/BlizzHacker/romarr/actions/runs/50047378439/artifacts/17111503449)
  (short retention): the app contains `arm64-v8a` and `x86_64` native code.

  | File | SHA-256 |
  | --- | --- |
  | Artifact ZIP | `7a182492c375266e0f912393e5faacf98802aca8935c17271df7aec0f04e0480` |
  | `app-debug.apk` | `29c9dbd3ed0a776824446a9a9bb84803be5036fb8b99a0daea36c57d51b33aa5` |
  | `app-debug-androidTest.apk` | `7af03a2a7da1772de5b82163dd29892a0440f59d7937da5f45cc609a482c408b` |

- **Physical Google Pixel 10, Android 16 (API 36), ARM64:** 19 instrumentation
  tests passed and 2 opt-in live tests were skipped. Both
  `StandaloneTest.healthSupportDownloadRequiresExactOriginAndDistinctPicker`
  and `StandaloneTest.healthPageAndSupportZipWorkOnDevice` passed. The latter
  exercises the real native WebView, authenticated ZIP transfer, and writing
  to the selected URI; instrumentation supplies the URI instead of interacting
  with the external picker UI.
- The hosted API 36 ARM64 Redroid job failed at guest startup before APK
  installation. The physical test is separate and does not make that job green.
  No signed release package, Play submission, or other physical model is verified.

## 1.30.1 prerelease candidate (2026-12-15)

- Candidate source: `7db7363e18e75b398e02d8193d813390e1b7ed48`
  (PR #704, Android version name **1.30.1**, version code **41**).
- [Starter-plugin CI on x86_64 / API 34](https://github.com/BlizzHacker/romarr/actions/runs/49673446995/job/153003416368)
  passed, including starter-plugin installation/start and address-only pairing.
- [Android 16 ARM64 / Redroid job](https://github.com/BlizzHacker/romarr/actions/runs/49673446995/job/153007662429)
  timed out waiting for the guest to boot, before APK installation. No ARM64
  runtime or physical-device pass is claimed.
- [CI debug APK artifact](https://github.com/BlizzHacker/romarr/actions/runs/49673446995/artifacts/16943475508):
  GitHub artifact archive SHA-256
  `c56c7233ad68a2f8d410418005e6747d892a1fef37c3007bdf1c5cba9314ca6c`.
  This is not an individual APK checksum or a signed release receipt.
- Pending: the signed 1.30.1 release APK/AAB, signing certificate and individual
  release checksums, and any Play submission. Verify these against the actual
  release tag and assets before claiming distribution.

## 1.10.1 preview (historical)

Verified on 2026-11-15 using the server volume. No Android assets, browser profiles,
toolchains or build outputs were written to Windows C:.

- Version: **1.10.1-preview**, Android versionCode **2**.
- Toolchain: JDK 17.0.21, Gradle 8.13, AGP 8.13.0, Chaquopy 17.2.0,
  bundled Python 3.13.16, target/compile API 36, ARM64 + x86_64.
- API 36 / Android 16 KVM x86_64 emulator: **12 tests, 0 failures,
  0 errors, 0 skipped**, including the opt-in live SSO check.
- Coverage includes actual bundled server health/UI/OpenSSL, anonymous API/setup
  rejection and native session access, HttpOnly secrecy in the actual WebView,
  FileProvider state denial, Unicode import names and byte preservation,
  collision preservation, deterministic stale-callback isolation, package/core
  version equality, quarantine/internal file handoff denial, private report
  scan/quarantine/restore, and a live process-local scheduler.
- Sign-in checks cover HTTPS authority consent, ordinary external links, stale
  redirect isolation, an actual auto-submitting cross-authority POST, and the
  active Authentik login form without credentials entered. The known public privacy
  URL is opened through an external ACTION_VIEW intent without switching servers.
- The native toolbar and actual WebView/IME bounds check also passed at **360 ×
  640 dp**, font scales **1.0 and 1.3**, and actual **640 × 360 dp landscape** at
  font scale **1.3**. It verifies the 48 dp menu target, a long server label,
  non-overlapping toolbar/WebView bounds, and resize above the real keyboard.
  Emulator rotation was checked against actual display frames and screenshot
  dimensions. Native local/remote/keyboard screenshots are kept with the receipts.
- The earlier private library fixture persisted unchanged across force-stop and
  relaunch; that synthetic fixture was removed afterward.
- Debug lint passed. Final packaging runs release lint, checks the release APK is
  non-debuggable, verifies APK/AAB signatures and APK ZIP alignment, and audits
  all ELF PT_LOAD alignments recursively, including nested Chaquopy archives.
- Final packaging records a clean Git revision and hashes all build inputs before
  and after building. Every packaged core Python/JSON source is compared with
  that checkout; compiled core modules and the native Python backend are also
  compared with recompilation of the exact source. Artifact SHA-256 values and
  reconciled device-test counts are recorded outside Git without signing secrets.

A first-raster issue also reproduces in unchanged 1.10.0 on this software-rendered
emulator: ordinary SPA content can stay blank until a normal scroll repaints it.
No production rendering workaround was added. Product screenshots labeled
`normal-scroll` show real pages after that ordinary gesture; layout/keyboard
screenshots and the [native layout receipt](layout-proof.json) record the measured checks.

The emulator uses **4096-byte pages**. No 16 KB runtime, ARM64 physical device,
oldest-supported-Android run, production authenticated management, real gameplay,
or Play submission is claimed. A signed AAB is not Play approval. Lint warnings
include pinned dependencies, required SPA JavaScript and untranslated English
strings; predictive back uses AndroidX dispatch.

Preview signer certificate SHA-256:
`76ade6d94d71536eeacc5d87c4db4d05a877d7c0410d3a94b8c307d9fe69868c`.
Private signing material stays outside Git; see the [Android guide](../../docs/ANDROID.md)
for custody and Play preparation. Earlier 1.10.0 candidates are superseded.

Private logs, SDK/JDK/Gradle caches and emulator data remain under
`/opt/repos/ai-state/wadei/romarr-android/`. The 1.10.1 signed package and exact-source
receipt directory is `final-1.10.1-preview-20261115/`; layout evidence is under
`toolbar-proof/`. Source-local Gradle output is in `desktop/android/app/build/`.
Re-run `scripts/build-android-audit.py APK_OR_AAB` to inspect packaged ELF alignment.
