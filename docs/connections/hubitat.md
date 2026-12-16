# Hubitat connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Hands each grab, import and failure to a Hubitat hub through Maker API: sets a hub variable, or sends it to a device such as the Hubitat mobile app.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Hand each event to a Hubitat hub through its Maker API app.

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

1. In ROMarr open **Settings > Connections**, find **Hubitat** under **More connection types > Home automation** and select **Turn on**.
2. Select **Add Connection > Hubitat** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Hubitat connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Maker API URL: Any URL from the Maker API app page, with its access_token, e.g. http://192.168.1.20/apps/api/12/devices?access_token=... |
| `variable` | text | no | Hub Variable: Optional. The name of a String hub variable (Settings > Hub Variables). Allow it in the Maker API app too. |
| `device` | text | no | Device ID: Optional. The id of a device selected in the Maker API app, e.g. the Hubitat mobile app device, to send each event to. |
| `command` | text | no | Device Command: Optional, default deviceNotification (a push notification). Any command that takes one text argument works, e.g. speak. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

The Maker API app's page lists ready-made URLs such as `http://192.168.1.20/apps/api/12/devices?access_token=...`. ROMarr takes the app's base (`/apps/api/<app id>`, or `/api/<hub id>/apps/<app id>` for a cloud URL) and the access token from whichever of them is pasted, then:

- with a hub variable name: `GET <base>/hubvariables/<name>/<text>` sets that String hub variable, which must be allowed in Maker API's settings;
- with a device id: `GET <base>/devices/<id>/<command>/<text>` runs a device command with the text as its argument. The default command, `deviceNotification`, is the one notification devices (the Hubitat mobile app, Pushover and the like) take.

The text is the event's title and body on one line. Maker API reads a comma in that last path segment as the start of another argument, and a slash would split the segment, so each becomes " - ". It is cut to 255 characters; a String hub variable holds 256.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Hubitat.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_hubitat.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Hubitat:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Hubitat Elevation and its Maker API app are made by Hubitat, Inc. This connector is written for ROMarr against the service's public API ([reference](https://docs2.hubitat.com/en/apps/maker-api)); no third-party code is included.
