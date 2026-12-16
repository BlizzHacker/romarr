# Google Chat connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a Google Chat space through an incoming webhook.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a space through an incoming webhook.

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

1. In ROMarr open **Settings > Connections**, find **Google Chat** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Google Chat** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Google Chat connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Webhook URL: In Chat on the web, open the space, click the arrow next to its name > Apps & integrations > Add webhooks, name it ROMarr and save, then choose More > Copy link. Your Workspace admin must allow incoming webhooks; the mobile app cannot make them. |
| `thread` | text | no | Thread Key: Optional. Any word, such as romarr. Every message then goes into one thread with that key instead of starting a new one. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

A space's webhook URL (Apps & integrations > Add webhooks, in Chat on the web) takes `POST {"text": ...}`. Incoming webhooks read text in Chat's own syntax: `*bold*`, `<https://url|label>` links and `<users/all>` mentions, which has no escape character. So every `<` in ROMarr's text is followed by an invisible zero-width space: a release name can neither mention the whole space nor turn into a disguised link.

With a thread key, every message goes into one thread (`thread.threadKey` plus `messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD`), which keeps a busy space readable.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Google Chat.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_googlechat.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Google Chat:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Google Chat is a Google Workspace product by Google. This connector is written for ROMarr against the service's public API ([reference](https://developers.google.com/workspace/chat/quickstart/webhooks)); no third-party code is included.
