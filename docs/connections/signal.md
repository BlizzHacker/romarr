# Signal connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Sends grabs, imports and failures as Signal messages to people or groups, through your own signal-cli-rest-api.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Signal, through a self-hosted signal-cli-rest-api.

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

1. In ROMarr open **Settings > Connections**, find **Signal** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > Signal** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Signal connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | signal-cli-rest-api URL: Where your signal-cli-rest-api (bbernhard/signal-cli-rest-api) listens, e.g. http://192.168.1.10:8080. |
| `number` | text | yes | Sender Number: The Signal number registered or linked in signal-cli-rest-api, with + and the country code, e.g. +4915112345678. |
| `recipients` | text | yes | Recipients: Who gets the messages, comma separated: phone numbers with + and the country code, and/or group ids like group.ckRzaEd4V... (GET /v1/groups/{number} on your signal-cli-rest-api lists the groups). |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Signal has no bot API, so ROMarr talks to bbernhard/signal-cli-rest-api: a small server you run next to ROMarr that holds a Signal account (registered to its own number, or linked to your phone like Signal Desktop). Each event becomes one `POST /v2/send` from that account to the recipients you list: phone numbers, Signal group ids (`group.…`) or both.

The message is sent with `text_mode: normal` so nothing in a release title is read as Signal formatting.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Signal.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_signal_cli.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Signal:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

signal-cli-rest-api is by Bernhard B. (bbernhard), built on AsamK's signal-cli. Signal is a product of the Signal Technology Foundation. This connector is written for ROMarr against the service's public API ([reference](https://bbernhard.github.io/signal-cli-rest-api/)); no third-party code is included.
