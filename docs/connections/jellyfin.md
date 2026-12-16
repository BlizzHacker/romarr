# Jellyfin connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Scans Jellyfin libraries after ROMarr imports soundtracks, trailers or manuals.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Scan the library after ROMarr imports something.

| Event | What it is about |
|---|---|
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |

By default this connection acts on `import`, `upgrade` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Jellyfin** under **More connection types > Media servers** and select **Turn on**.
2. Select **Add Connection > Jellyfin** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Jellyfin connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Server URL: Your Jellyfin server address, e.g. http://192.168.1.20:8096. |
| `key` | secret | yes | API Key: An API key. In Jellyfin open Dashboard > API Keys and add a key named ROMarr. |
| `library` | text | no | Libraries: Optional. The libraries to scan, by name, comma separated (e.g. Game Soundtracks, Trailers). Empty scans every library. |
| `events` | list | no | Which events to act on. Empty means `import`, `upgrade`. |

Secret settings (`url`, `key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

ROMarr also fetches game soundtracks, trailers and manuals, and people keep those in Emby or Jellyfin. After an import or an upgrade this starts a library scan with an API key:

- no libraries chosen: `POST /Library/Refresh`, the server-wide scan the dashboard's **Scan All Libraries** starts;
- libraries chosen by name or id: each one is looked up among the server's libraries and refreshed on its own with `POST /Items/{id}/Refresh` and the arguments the web UI's per-library **Scan library files** sends (recursive, default metadata and image modes, nothing replaced).

The two servers share this API (Jellyfin began as a fork of Emby) but not the way a key is sent or where the API lives, so each has its own connection type:

- **Emby** takes the key in `X-Emby-Token` and serves the API under `/emby` (`http://host:8096/emby/Library/Refresh`), as its REST API documentation describes. It lists libraries at `/Library/VirtualFolders/Query`; older Emby releases at `/Library/VirtualFolders`, which is tried when the first is missing.
- **Jellyfin** takes the key as `Authorization: MediaBrowser Token="…"`, the form its developers recommend. `X-Emby-Token`, `api_key` and the `/emby` prefix are deprecated and switched off by default since Jellyfin 12.0, so they are not used.

This is separate from ROMarr's JellyEmu library backend (`LIBRARY_KIND=jellyemu`), which stores the games themselves in Jellyfin.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Jellyfin.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_emby_jellyfin.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Jellyfin:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Jellyfin is free software by the Jellyfin project. This connector is written for ROMarr against the service's public API ([reference](https://api.jellyfin.org/)); no third-party code is included.
