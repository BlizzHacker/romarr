# Pushcut connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Sends grabs, imports and failures as a Pushcut notification on iPhone, iPad or Mac, tappable to open the ROMarr page.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Send each event as one of your Pushcut notifications on iOS.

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

1. In ROMarr open **Settings > Connections**, find **Pushcut** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > Pushcut** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Pushcut connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `key` | secret | yes | API Key: A Pushcut API key: in the Pushcut app open Account and use Add API Key. You can revoke it there at any time. |
| `notification` | text | yes | Notification Name: The name of a notification you defined in the Pushcut app (Notifications tab), exactly as written there, e.g. ROMarr. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses Pushcut's Web API, `POST /v1/notifications/{name}` with an API key in the `API-Key` header. The notification must already exist in the Pushcut app; ROMarr fills in its title and text for each event, and a link to a ROMarr page becomes the notification's default action, so tapping it opens the page. Replacing the title and text is a Pushcut Pro feature: without Pro the notification shows the text you defined in the app.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Pushcut.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_pushcut.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Pushcut:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Pushcut is an app by Simon Peter Leeb. This connector is written for ROMarr against the service's public API ([reference](https://www.pushcut.io/webapi)); no third-party code is included.
