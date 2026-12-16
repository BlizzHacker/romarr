# Navidrome / OpenSubsonic connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Rescans Navidrome or a compatible OpenSubsonic server after ROMarr imports game soundtracks.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Rescan after ROMarr imports something.

| Event | What it is about |
|---|---|
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |

By default this connection acts on `import`, `upgrade` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Navidrome / OpenSubsonic** under **More connection types > Media servers** and select **Turn on**.
2. Select **Add Connection > Navidrome / OpenSubsonic** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Navidrome / OpenSubsonic connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | HTTPS address of the music server. |
| `key` | secret | yes | OpenSubsonic API key for an account allowed to start scans. |
| `events` | list | no | Events that trigger a scan. Empty means `import` and `upgrade`. |

The settings API and editor mask the server address and key.

## How it works

The server must support OpenSubsonic API-key authentication and form POSTs.
Navidrome 0.65 and later support both. ROMarr puts the key in the request body
and keeps the request on the configured origin. For a same-host server, a
numeric loopback address is also accepted. The Test button calls `ping`.
An import or upgrade calls `startScan`. ROMarr checks both the HTTP status
and the status in the Subsonic response.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Navidrome / OpenSubsonic.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_subsonic.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Navidrome / OpenSubsonic:** ROMarr shows the service's own answer. A refused login almost always means the key was revoked, copied incorrectly, or belongs to an account without permission to start scans.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

The Subsonic API is by Sindre Mehus (Subsonic); OpenSubsonic extends it. This connector is written for ROMarr against the service's public API ([reference](https://www.subsonic.org/pages/api.jsp)); no third-party code is included.
