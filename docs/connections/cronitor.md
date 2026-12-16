# Cronitor connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Reports each event to a Cronitor monitor: complete for grabs and imports, fail for failures and bad dumps, with the event as the message.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Report each event to a monitor through the Telemetry API.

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

1. In ROMarr open **Settings > Connections**, find **Cronitor** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Cronitor** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Cronitor connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `key` | secret | yes | Telemetry API Key: An API key with the monitor:telemetry permission, from Cronitor's API settings page, or the part after /p/ in a monitor's telemetry URL. |
| `monitor` | text | yes | Monitor Key: The monitor's key, the last part of its telemetry URL. Enter it exactly: Cronitor creates a new monitor for a key it does not know. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Sends `GET https://cronitor.link/p/<api key>/<monitor key>` with `state=complete` for a grab, import, upgrade or update and `state=fail` for a failure or a bad dump, plus the event as `message` (Cronitor keeps 2,000 characters of it). Cronitor answers every telemetry request alike and creates a monitor for a key it does not know, so the Test button sends a `tick`, which records activity without completing or failing a run.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Cronitor.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_cronitor.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Cronitor:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Cronitor is a cron job, heartbeat and uptime monitoring service by Cronitor.io. This connector is written for ROMarr against the service's public API ([reference](https://cronitor.io/docs/telemetry-api)); no third-party code is included.
