# Microsoft Teams connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a Teams channel as a card, through a Workflows webhook.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a channel as an Adaptive Card.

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

1. In ROMarr open **Settings > Connections**, find **Microsoft Teams** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Microsoft Teams** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Microsoft Teams connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Workflows Webhook URL: In Teams, open the channel's ••• menu > Workflows and pick 'Send webhook alerts to a channel' (older Teams: 'Post to a channel when a webhook request is received'). Save it, then copy the webhook link it shows. The workflow's 'Who can trigger the flow' must be Anyone. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Teams takes webhook posts through its Workflows app (Power Automate). The "Send webhook alerts to a channel" template, or any workflow that starts with "When a Teams webhook request is received", gives a URL that accepts an Adaptive Card message envelope:

```
{"type": "message",
 "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                  "contentUrl": null, "content": {<the card>}}]}
```

The Office 365 connector incoming webhooks (`*.webhook.office.com`) took the same envelope, so one payload serves both. Microsoft retired those connectors in May 2026. A URL from one is still posted to, and its answer is read the way those webhooks answered (the body `1` for success, an error text in a 200 answer otherwise), so the Test button can say why it stopped working.

Every piece of text is a `TextRun`, which Adaptive Cards render without Markdown, so a release name cannot turn into a link or formatting. A webhook card can only mention someone through an `msteams` mention entity, and none is ever sent.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Microsoft Teams.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_msteams.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Microsoft Teams:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Microsoft Teams and Power Automate are Microsoft products. This connector is written for ROMarr against the service's public API ([reference](https://learn.microsoft.com/en-us/connectors/teams/#microsoft-teams-webhook)); no third-party code is included.
