# LINE connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pushes grabs, imports and failures from your LINE Official Account to you or a group, through the Messaging API.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Push each event from your LINE Official Account to a user or group.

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

1. In ROMarr open **Settings > Connections**, find **LINE** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > LINE** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved LINE connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `token` | secret | yes | Channel Access Token: LINE Developers Console > your Messaging API channel > Messaging API tab > Channel access token (long-lived) > Issue. |
| `to` | text | yes | Send To: The user, group or room id to push to: U, C or R and 32 letters and digits. Your own user id is on the channel's Basic settings tab (Your user ID). It is not the LINE ID you search for in the app; a group's id arrives in the webhook when the account joins the group. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`token`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses the Messaging API's `POST /v2/bot/message/push` with a channel access token. Each request carries a fresh `X-Line-Retry-Key`, so LINE refuses a duplicate (HTTP 409) instead of delivering a retried message twice.

LINE Notify, which many tools used for this, shut down on 31 March 2025; LINE points to the Messaging API instead, which is what this uses.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to LINE.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_line.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from LINE:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

LINE and the Messaging API are by LY Corporation. This connector is written for ROMarr against the service's public API ([reference](https://developers.line.biz/en/reference/messaging-api/#send-push-message)); no third-party code is included.
