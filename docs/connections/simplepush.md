# Simplepush connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pushes grabs, imports and failures to the Simplepush app, with the current API token or a previous-app key.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Push each event to the Simplepush app on iOS or Android.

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

1. In ROMarr open **Settings > Connections**, find **Simplepush** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > Simplepush** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Simplepush connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `token` | secret | no | API Token: Current Simplepush app (September 2026 and later): Settings > API Token. Leave it empty only for the previous app, which used a key. |
| `key` | secret | no | Key or Topic: With an API token: optional topic to send to (the update turned your old key into a topic); empty sends to all your devices. Without a token: the previous app's key. |
| `event` | text | no | Event: Previous app only. Optional event id, which picks the ringtone and vibration you set for that event in the app. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`token`, `key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Simplepush rebuilt its app and API on 9 September 2026. The app update turned each old key into a "topic", and sends now go to `POST https://api.simplepu.sh/v1/notifications` with a personal API token in the `API-Token` header. This connector speaks both generations:

- with an **API token** (current app): `POST /v1/notifications/json` with `title` and `content`, to one topic or, without one, to all your devices;
- with only a **key** (previous app): the legacy `POST https://api.simplepush.io/send` form with `key`, `title`, `msg` and the optional `event`, which still reaches the previous app.

End-to-end encryption is left out: both generations need AES, which the Python standard library does not have.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Simplepush.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_simplepush.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Simplepush:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Simplepush is by Timm Schäuble. This connector is written for ROMarr against the service's public API ([reference](https://developer.simplepu.sh/guide/sending-notifications)); no third-party code is included.
