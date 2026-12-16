# ioBroker connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Writes each grab, import and failure as text into an ioBroker state through the simple-api adapter, for scripts, Blockly and dashboards.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Write each event as text into an ioBroker state.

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

1. In ROMarr open **Settings > Connections**, find **ioBroker** under **More connection types > Home automation** and select **Turn on**.
2. Select **Add Connection > ioBroker** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved ioBroker connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | simple-api URL: The simple-api adapter's address, e.g. http://iobroker:8087. |
| `state` | text | yes | State ID: The full ID of a string state, e.g. 0_userdata.0.romarr. Create it in the Objects tab first; ROMarr writes the latest event's text into it. |
| `user` | text | no | User Name: Optional. Needed only when the simple-api adapter has authentication on: an ioBroker user that may write the state. |
| `password` | secret | no | Password: The password of that user. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `password`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses the simple-api adapter's REST interface (port 8087 by default): `GET /set/<state id>?value=<text>&type=string` stores the event's title and body, on one line, in that state. `type=string` keeps a title such as "1942" from being stored as a number. The value is written without the ack flag, as a command, so a state that another adapter acts on (a messenger's send state, a speaker's text-to-speech state) does its job, and scripts and Blockly triggers on the state run as usual.

A login, when the adapter has authentication on, goes in a Basic `Authorization` header rather than in the URL, where it would end up in logs.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to ioBroker.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_iobroker.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from ioBroker:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

ioBroker and its simple-api adapter are open-source projects of the ioBroker community. This connector is written for ROMarr against the service's public API ([reference](https://github.com/ioBroker/ioBroker.simple-api)); no third-party code is included.
