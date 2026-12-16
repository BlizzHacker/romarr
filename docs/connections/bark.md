# Bark connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pushes grabs, imports and failures to an iPhone or iPad with the Bark app, through the public server or your own bark-server.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Push each event to an iPhone or iPad through the Bark app.

| Event | What it is about |
|---|---|
| `grab` | **Grabbed Chrono Trigger (USA)**, the platform and indexer, and the scorer's reasons |
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |
| `failure` | what failed and why |
| `bad-dump` | an import that did not match any DAT entry |
| `update` | a newer ROMarr is out |

Every event is sent unless you narrow the connection's event list. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Bark** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > Bark** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Bark connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | no | Server URL: Optional. Your own bark-server, e.g. https://bark.example.com; empty uses the public server https://api.day.app. |
| `key` | secret | yes | Device Key: The key the Bark app shows on its home screen: in the example address https://api.day.app/AbCdEf123/..., the key is AbCdEf123. |
| `group` | text | no | Group: Optional. Groups ROMarr's notifications in Notification Center and in Bark's history; empty uses ROMarr. |
| `sound` | text | no | Sound: Optional. A sound name from the Bark app's Sounds list, e.g. minuet; empty uses the default sound. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses bark-server's JSON API, `POST /push` with the device key in the body, against the public server (https://api.day.app) or your own bark-server. A message that links to a ROMarr page opens that page when tapped.

Bark's encrypted pushes need AES, which the Python standard library does not have, so this connector sends ordinary pushes only.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Bark.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_bark.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Bark:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Bark and bark-server are open source by Fin (Finb). This connector is written for ROMarr against the service's public API ([reference](https://github.com/Finb/bark-server/blob/master/docs/API_V2.md)); no third-party code is included.
