# Navidrome / Subsonic connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Rescans Navidrome, Airsonic-Advanced, gonic or Subsonic after ROMarr imports game soundtracks.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[Discord](https://discord.gg/ywNFceuAd)**

## What it does

Rescan after ROMarr imports something.

| Event | What it is about |
|---|---|
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |

By default this connection acts on `import`, `upgrade` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Navidrome / Subsonic** under **More connection types > Media servers** and select **Turn on**.
2. Select **Add Connection > Navidrome / Subsonic** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Navidrome / Subsonic connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Server URL: The address you open the music server at, e.g. http://192.168.1.20:4533 for Navidrome or http://192.168.1.20:4040 for Airsonic-Advanced. |
| `user` | text | no | Username: A user that may start library scans (on Navidrome, an admin). |
| `password` | secret | no | Password: That user's password. ROMarr sends only a salted hash of it, never the password itself. |
| `key` | secret | no | API Key: Optional, instead of username and password: an OpenSubsonic API key, on servers that issue them (Navidrome 0.65 and later). When set, only the key is sent. |
| `events` | list | no | Which events to act on. Empty means `import`, `upgrade`. |

Secret settings (`url`, `password`, `key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

ROMarr also fetches game soundtracks, and people stream those from Navidrome, Airsonic-Advanced, gonic or Subsonic itself. They all speak the Subsonic REST API, so after an import or an upgrade this calls `startScan` (API 1.15.0) and the server looks for new music in the background.

Login is Subsonic's token scheme, never the password itself: `t = md5(password + salt)` with a fresh random salt `s` on every request, plus `u` (user), `v` (API version), `c=ROMarr` and `f=json`. A server that offers OpenSubsonic API keys (Navidrome 0.65 and later) can be given a key instead, sent alone as `apiKey` as that extension requires.

Subsonic servers answer HTTP 200 even when they refuse something and put `"status": "failed"` with an error code in the body, so the body is checked, not only the HTTP status.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Navidrome / Subsonic.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_subsonic.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Navidrome / Subsonic:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

The Subsonic API is by Sindre Mehus (Subsonic); OpenSubsonic extends it. This connector is written for ROMarr against the service's public API ([reference](https://www.subsonic.org/pages/api.jsp)); no third-party code is included.
