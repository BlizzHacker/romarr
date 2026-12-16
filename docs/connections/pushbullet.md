# Pushbullet connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pushes grabs, imports and failures to every device signed in to your Pushbullet account, or to one device or channel.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Push each event to your phones, tablets and browsers.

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

1. In ROMarr open **Settings > Connections**, find **Pushbullet** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > Pushbullet** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Pushbullet connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `token` | secret | yes | Access Token: From the Pushbullet website: Settings > Account > Create Access Token. It can send pushes as you, so keep it private. |
| `device` | text | no | Device Iden: Optional. The iden of one device to push to; empty pushes to all your devices. Open the device on pushbullet.com and copy the last part of the page address. |
| `channel` | text | no | Channel Tag: Optional. The tag of a Pushbullet channel you own, to push to its subscribers instead. Fill in a device or a channel, not both. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`token`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses Pushbullet's `POST /v2/pushes` with the account's access token in the `Access-Token` header. A message that links to a ROMarr page goes out as a `link` push, so tapping it opens the page; everything else is a `note`. Every push carries a fresh `guid`: Pushbullet treats pushes with the same guid as one, so a request that is retried cannot arrive twice.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Pushbullet.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_pushbullet.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Pushbullet:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Pushbullet is a service of Pushbullet, Inc. This connector is written for ROMarr against the service's public API ([reference](https://docs.pushbullet.com/)); no third-party code is included.
