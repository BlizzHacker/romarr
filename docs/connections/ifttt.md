# IFTTT connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Triggers an IFTTT Webhooks applet for each grab, import and failure, with the title, details and link as its three values.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Trigger an IFTTT Webhooks applet for each ROMarr event.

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

1. In ROMarr open **Settings > Connections**, find **IFTTT** under **More connection types > Automation** and select **Turn on**.
2. Select **Add Connection > IFTTT** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved IFTTT connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `key` | secret | yes | Webhooks Key: On IFTTT open the Webhooks service > Documentation (or its settings page) and copy the key; the whole https://maker.ifttt.com/use/... URL works too. |
| `event` | text | yes | Event Name: The Event Name typed into the applet's "Receive a web request" trigger, e.g. romarr. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

`POST https://maker.ifttt.com/trigger/{event}/with/key/{key}` with a JSON body of IFTTT's three ingredients:

- `value1`: the title, e.g. "Imported Chrono Trigger (USA)";
- `value2`: the body and the scorer's reasons, one per line;
- `value3`: the link to the ROMarr page, when ROMarr knows its address.

The applet's "Receive a web request" trigger names the event; every ROMarr event fires that one event name, and the connection's event list chooses which ROMarr events do. Several connections with different event names give different applets.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to IFTTT.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_ifttt.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from IFTTT:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

IFTTT and its Webhooks service are run by IFTTT Inc. This connector is written for ROMarr against the service's public API ([reference](https://help.ifttt.com/hc/en-us/articles/115010230347)); no third-party code is included.
