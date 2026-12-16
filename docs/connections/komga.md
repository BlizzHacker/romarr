# Komga connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Scans Komga libraries after ROMarr imports game manuals kept as PDFs or comic archives.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Scan libraries after ROMarr imports something.

| Event | What it is about |
|---|---|
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |

By default this connection acts on `import`, `upgrade` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Komga** under **More connection types > Media servers** and select **Turn on**.
2. Select **Add Connection > Komga** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Komga connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Server URL: Your Komga address, e.g. http://192.168.1.20:25600. |
| `key` | secret | no | API Key: An API key from an admin account (Komga 1.20 or later): in Komga open My Account and generate one. Or leave empty and use the email and password below. |
| `user` | text | no | Email: Instead of an API key: the email address of a Komga admin account. |
| `password` | secret | no | Password: That account's password. |
| `library` | text | no | Libraries: Optional. The libraries to scan, by name, comma separated (e.g. Game Manuals). Empty scans every library. |
| `events` | list | no | Which events to act on. Empty means `import`, `upgrade`. |

Secret settings (`url`, `key`, `password`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

ROMarr also fetches game manuals, and Komga is a common home for manuals kept as PDF or comic archives. After an import or an upgrade this asks Komga to scan its libraries for new files with `POST /api/v1/libraries/{libraryId}/scan`; Komga answers 202 Accepted and scans in the background.

Libraries are listed first (`GET /api/v1/libraries`), so they can be chosen by name as well as id, and an empty choice scans every library the account can see.

Komga takes an API key in the `X-API-Key` header (Komga 1.20.0 and later) or HTTP basic auth with the account's email and password. Komga only lets an ADMIN start a scan, so the key or login must belong to an admin.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Komga.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_komga.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Komga:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Komga is free software by Gauthier Roebroeck. This connector is written for ROMarr against the service's public API ([reference](https://komga.org/docs/openapi/komga-api)); no third-party code is included.
