# Zulip connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a Zulip channel topic, or as direct messages, through a bot.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a channel topic, or as a direct message.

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

1. In ROMarr open **Settings > Connections**, find **Zulip** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Zulip** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Zulip connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Server URL: Your Zulip organization's address, e.g. https://example.zulipchat.com. |
| `user` | text | yes | Bot Email: The bot's email address, like romarr-bot@example.zulipchat.com. Make a bot in Zulip: gear icon > Personal settings > Bots > Add a new bot, with the bot type Incoming webhook. |
| `key` | secret | yes | API Key: The bot's API key, shown with the bot on the same Bots page. |
| `stream` | text | no | Channel: The channel (stream) to post into, by name, like games. The bot must be allowed to post there. |
| `topic` | text | no | Topic: Optional. The topic inside the channel. Empty uses ROMarr. |
| `to` | text | no | Direct Message To: Optional. Send direct messages instead: email addresses or user ids, separated by commas. Needs Zulip 7.0 or later. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses the REST API's `POST /api/v1/messages` with HTTP basic auth, the username being a bot's email address and the password its API key, so it works with Zulip Cloud and any self-hosted server. Channel messages are sent as `type=stream` (accepted by every Zulip version); direct messages as `type=direct` (Zulip 7.0 and later) with a JSON list of recipients.

Zulip mentions are `@**Name**`, `@*group*` and the wildcards `@**all**`, `@**everyone**`, `@**channel**` and `@**topic**`. ROMarr's text gets an invisible zero-width space after every `@`, and between `]` and `(`, so a release name can neither notify a channel nor become a disguised link.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Zulip.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_zulip.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Zulip:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Zulip is an open-source team chat by Kandra Labs. This connector is written for ROMarr against the service's public API ([reference](https://zulip.com/api/send-message)); no third-party code is included.
