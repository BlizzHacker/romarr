# Mattermost connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a Mattermost channel through an incoming webhook.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a channel through an incoming webhook.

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

1. In ROMarr open **Settings > Connections**, find **Mattermost** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Mattermost** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Mattermost connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Webhook URL: In Mattermost open Product menu > Integrations > Incoming Webhooks > Add Incoming Webhook, pick the channel, save, and copy the URL. If Integrations is missing, a System Admin can enable incoming webhooks in System Console > Integrations > Integration Management. |
| `channel` | text | no | Channel: Optional. Post into this channel instead of the webhook's own: its name from the channel URL (town-square, not Town Square), or @username for a direct message. Leave it empty if the webhook is locked to its channel. |
| `username` | text | no | Username: Optional. The name posts appear under. Works only when the System Console allows integrations to override usernames. |
| `icon_url` | text | no | Icon URL: Optional. An http(s) link to a picture for the posts. Works only when the System Console allows integrations to override profile picture icons. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

An incoming webhook (`https://your-server/hooks/<key>`) takes a JSON post with Markdown `text` and, optionally, a `channel` to post into instead of its own, a `username` and an `icon_url`. Those last two only take effect when the System Console allows integrations to override them.

Mattermost turns `@channel`, `@here`, `@all` and `@username` in a webhook's text into notifications, and translates Slack-style `<!channel>` too. ROMarr's text gets an invisible zero-width space after every `@` and `<`, and between `]` and `(`, so a release name can neither ping a channel nor become a disguised link.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Mattermost.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_mattermost.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Mattermost:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Mattermost is an open-source chat platform by Mattermost, Inc. This connector is written for ROMarr against the service's public API ([reference](https://developers.mattermost.com/integrate/webhooks/incoming/)); no third-party code is included.
