# Kavita connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Scans Kavita libraries after ROMarr imports game manuals kept as PDFs or comic archives.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Scan libraries after ROMarr imports something.

| Event | What it is about |
|---|---|
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |

By default this connection acts on `import`, `upgrade` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Kavita** under **More connection types > Media servers** and select **Turn on**.
2. Select **Add Connection > Kavita** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Kavita connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Server URL: Your Kavita address, e.g. http://192.168.1.20:5000. |
| `key` | secret | yes | Auth Key: An Auth Key of an admin account: in Kavita open User Settings > 3rd Party Clients and copy the Auth key (or paste the OPDS URL; ROMarr takes the key from its end). |
| `library` | text | no | Libraries: Optional. The libraries to scan, by name, comma separated (e.g. Game Manuals). Empty scans every library. |
| `events` | list | no | Which events to act on. Empty means `import`, `upgrade`. |

Secret settings (`url`, `key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

ROMarr also fetches game manuals, and Kavita is a common home for manuals kept as PDF or comic archives. After an import or an upgrade this asks Kavita to look for new files: `POST /api/Library/scan-all` when no library is chosen, or `POST /api/Library/scan?libraryId=…` for each chosen one (looked up by name or id in `GET /api/Library/libraries`). Kavita queues the scan and answers at once.

Login is a Kavita Auth Key, sent in the `x-api-key` header as Kavita's API guide recommends. Older Kavita releases do not read that header; they take the key at `POST /api/Plugin/authenticate?apiKey=…&pluginName=ROMarr` and hand back a JWT. So when a request with the header is refused with 401, ROMarr signs in that way once and repeats the request with `Authorization: Bearer`. Kavita only lets admins scan, so the key must belong to an admin account.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Kavita.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_kavita.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Kavita:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Kavita is free software by Joseph Milazzo and the Kavita contributors. This connector is written for ROMarr against the service's public API ([reference](https://wiki.kavitareader.com/guides/api/)); no third-party code is included.
