# openHAB connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Sends the title of everything ROMarr does (grabs, imports with their DAT verdict, failures, updates) as a command to an openHAB String item, so openHAB rules can announce it, push it to the openHAB app or show it on a sitemap. An optional second item receives the event's name, for rules that treat imports and failures differently.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[What gets sent](#what-gets-sent)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

| Event | What the title item receives | What the event item receives |
|---|---|---|
| `grab` | **Grabbed Chrono Trigger (USA)** | `grab` |
| `import`, `upgrade`, `bad-dump` | **Imported Chrono Trigger (USA)** | `import`, `upgrade` or `bad-dump` |
| `failure` | **Failed Chrono Trigger (USA)** | `failure` |
| `update` | **ROMarr 2.1 is available** | `update` |

Both arrive as commands, so a rule triggered by "received command" on the title item runs once per event, and with openHAB's autoupdate on (the default) the item's state becomes the text. The event item is sent first, so a rule woken by the title can already read which event it was. The **Test** button sends **ROMarr test notification** to the title item and `test` to the event item.

## Turn it on

1. In openHAB create a String item for the title, e.g. `ROMarr_Last` (**Settings > Items > +**, type **String**), and optionally a second one such as `ROMarr_Event`.
2. In ROMarr open **Settings > Connections**, find **openHAB** under **More connection types > Home automation** and select **Turn on**.
3. Select **Add Connection > openHAB** and fill in the settings below.
4. Select **Test**. ROMarr checks each item exists and is a String item, then sends a test command.
5. Select **Save**.

Turning the plugin off hides the type and pauses saved openHAB connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | The address you open openHAB at, e.g. `http://openhab:8080`. An address ending in `/rest` works too. |
| `token` | secret | no | An openHAB API token. Not needed while **Settings > API Security > Implicit User Role** is on (the default). Otherwise open your openHAB profile page (bottom left), select **Create new API token** and paste the whole token. |
| `item` | text | yes | The Name (not the label) of the String item that receives each event's title, e.g. `ROMarr_Last`. |
| `event_item` | text | no | The Name of a second String item that receives the event name: `grab`, `import`, `upgrade`, `failure`, `bad-dump` or `update`. |
| `events` | list | no | Which events to send. Empty sends all of them. |

## What gets sent

`POST {url}/rest/items/{event_item}` with the event name, then `POST {url}/rest/items/{item}` with the title, each with `Content-Type: text/plain; charset=utf-8` and, when a token is set, `Authorization: Bearer {token}`. The Test button first reads `GET {url}/rest/items/{item}` (and the event item) to check the item type. Nothing else leaves ROMarr.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. It needs network access from ROMarr to openHAB.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local HTTP server (`tests/test_connectors_openhab.py`) |
| Windows, macOS | Same tests run in ROMarr's cross-platform CI |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **HTTP 401:** openHAB wants authentication because **Implicit User Role** is off (or ROMarr is outside the trusted networks). Create an API token on your openHAB profile page and paste it into **API Token**.
- **HTTP 404 "no item named ...":** item names are case-sensitive and are the item's Name, not its label. Check the Name under **Settings > Items**.
- **"is not an openHAB item name":** you entered a label such as `ROMarr Last`. Names use only letters, digits and underscores and do not start with a digit.
- **"is a Number item" or HTTP 400:** the item cannot hold text. Make it a String item.
- **The state does not change:** the item has autoupdate turned off, so commands do not set its state. Turn autoupdate on for the item, or let your rule react to "received command" instead of "changed".

## Credits

openHAB is an open-source project of the openHAB Foundation ([REST API](https://www.openhab.org/docs/configuration/restdocs.html)). This connector is written for ROMarr against that public API; no third-party code is included.
