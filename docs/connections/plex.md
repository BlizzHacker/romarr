# Plex Media Server connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Refreshes Plex libraries after ROMarr imports soundtracks, trailers or manuals.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Refresh library sections after ROMarr imports something.

| Event | What it is about |
|---|---|
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |

By default this connection acts on `import`, `upgrade` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Plex Media Server** under **More connection types > Media servers** and select **Turn on**.
2. Select **Add Connection > Plex Media Server** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Plex Media Server connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Server URL: Your Plex server address, e.g. http://192.168.1.20:32400. |
| `token` | secret | yes | X-Plex-Token: Your X-Plex-Token. In Plex Web open any library item, view its XML (Get Info > View XML) and copy the value after X-Plex-Token= in the address bar. |
| `section` | text | no | Libraries: Optional. The libraries to refresh, by name or number, comma separated (e.g. Game Soundtracks, Trailers). Empty refreshes every library. |
| `events` | list | no | Which events to act on. Empty means `import`, `upgrade`. |

Secret settings (`url`, `token`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

ROMarr also fetches game soundtracks, trailers and manuals, and plenty of people keep those in Plex. After an import or an upgrade this asks Plex to scan the chosen library sections for new files, which is what **Scan Library Files** does in Plex Web: `GET /library/sections/{id}/refresh` with the `X-Plex-Token` header. Plex answers at once and scans in the background.

The sections are listed first (`GET /library/sections`) so a section can be named by its title as well as its id, and so a typo fails with the list of real sections instead of a bare 404. Empty means every section.

Plex has answered the refresh to GET since its URL commands were first documented; its newer API reference lists POST for the same path and keeps GET for older clients, so a server that refuses GET (404 or 405) is asked once more with POST.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Plex Media Server.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_plex.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Plex Media Server:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Plex Media Server is made by Plex, Inc. This connector is written for ROMarr against the service's public API ([reference](https://developer.plex.tv/pms/)); no third-party code is included.
