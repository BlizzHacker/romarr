# Rocket.Chat connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a Rocket.Chat room through an incoming webhook.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a room through an incoming webhook.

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

1. In ROMarr open **Settings > Connections**, find **Rocket.Chat** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Rocket.Chat** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Rocket.Chat connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Webhook URL: In Rocket.Chat open Manage > Workspace > Integrations (older versions: Administration > Workspace > Integrations) > New > Incoming, switch Enabled on, choose Post to Channel and Post as (a bot user), save, then copy the Webhook URL under Instructions. |
| `channel` | text | no | Channel: Optional. Post somewhere else: #room or @username. Works only when the integration's 'Allow to overwrite destination channel in the body parameters' is on. |
| `alias` | text | no | Alias: Optional. The name shown on the messages instead of the bot's. |
| `avatar` | text | no | Avatar URL: Optional. An http(s) link to a picture shown on the messages. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

An incoming webhook integration (`https://your-server/hooks/<id>/<token>`) takes the body of Rocket.Chat's chat.postMessage call: `text` in Rocket.Chat Markdown, and optionally `alias` (the name shown), `avatar` (a picture URL) and `channel`. A `channel` is honoured only when the integration has "Allow to overwrite destination channel in the body parameters" switched on.

`@all`, `@here` and `@username` in the text notify people. ROMarr's text gets an invisible zero-width space after every `@` and `<`, and between `]` and `(`, so a release name can neither ping a room nor become a disguised link.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Rocket.Chat.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_rocketchat.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Rocket.Chat:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Rocket.Chat is an open-source chat platform by Rocket.Chat Technologies Corp. This connector is written for ROMarr against the service's public API ([reference](https://docs.rocket.chat/docs/integrations)); no third-party code is included.
