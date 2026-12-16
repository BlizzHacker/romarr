# Webex connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a Webex space as a bot, formatted with Markdown.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a space as a bot, formatted with Markdown.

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

1. In ROMarr open **Settings > Connections**, find **Webex** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Webex** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Webex connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `token` | secret | yes | Bot Access Token: Create a bot at developer.webex.com (sign in, then My Webex Apps > Create a New App > Create a Bot) and copy its Bot Access Token. It is shown once; regenerating it replaces the old one. |
| `room` | text | yes | Space ID: The space's ID. Add the bot to the space first, then find the ID with the List Rooms call on developer.webex.com (Run it with the bot's token). An email address here sends 1:1 messages to that person instead. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`token`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses `POST https://webexapis.com/v1/messages` with a bot's access token (`Authorization: Bearer`) and a `markdown` body, into a space by its `roomId`, or straight to one person when an email address is entered instead (`toPersonEmail`). The bot must be a member of the space.

Webex mentions are `<@personEmail:…>`, `<@personId:…>` and `<@all>`. ROMarr's text gets an invisible zero-width space after every `<`, and between `]` and `(`, so a release name can neither notify the space nor become a disguised link.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Webex.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_webex.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Webex:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Webex is a Cisco product. This connector is written for ROMarr against the service's public API ([reference](https://developer.webex.com/docs/api/v1/messages/create-a-message)); no third-party code is included.
