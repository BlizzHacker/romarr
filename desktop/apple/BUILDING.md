# ROMarr for iPhone, iPad and Mac

A native SwiftUI shell that shows a ROMarr server you run yourself, like the
Android app's remote-server mode. It saves server names and HTTPS origins only;
you sign in on the server's own page, and the session lives in the web view's
cookie store.

- **HTTPS only**, with a trusted certificate. The address must be an origin
  (`https://host[:port]`), the same rule as the Android app.
- Pages from another site that want the whole window (a sign-in provider such
  as Authentik) ask first: allow it inside ROMarr, open it in the browser, or
  cancel. An approval lasts until you switch servers.
- A link you tap that is plain HTTP, `mailto:` or another scheme opens outside the app.
  The same kinds of navigation started by a page script, and `data:` pages, are blocked.
- Downloads (backups, exports) are saved as files: a save panel on the Mac, the share
  sheet ("Save to Files") on iPhone and iPad. `alert()`, `confirm()` and `prompt()`
  show native dialogs, and file inputs open a picker on the Mac.
- One bundle ID, `org.romarr.app`, for both apps, so iOS and macOS share one
  App Store listing (universal purchase).

The on-device bundled server that the Android app has is not part of this
first version: iOS has no Chaquopy, so it needs its own Python-on-iOS port.

## Building

No Mac is needed: `.github/workflows/apple.yml` builds everything on GitHub's
`macos-26` runners, which carry Xcode 26. App Store Connect has refused uploads
built with anything older since 28 April 2026.

On a Mac with Xcode 26:

```bash
scripts/apple/generate.sh          # pinned XcodeGen writes desktop/apple/ROMarr.xcodeproj
scripts/apple/build.sh test        # unit tests
scripts/apple/build.sh unsigned    # Release builds for iPhone/iPad and Mac, no Apple account
open desktop/apple/ROMarr.xcodeproj
```

The Xcode project is generated from `project.yml`; edit that, not the project.

## Releasing

A published GitHub release that is not a prerelease (or a manual run with a
version) archives both apps,
signs them with Xcode's cloud-managed certificates through an App Store Connect
API key, and uploads them. They appear in TestFlight once Apple has processed
them. One-time setup is in [docs/RELEASING.md](../../docs/RELEASING.md#7-apple-app-store-and-mac-app-store).
