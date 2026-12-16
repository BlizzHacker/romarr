# Healthchecks.io connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pings a Healthchecks.io check on every event and signals a failure the moment a download fails or a bad dump is imported.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Ping a check on every event, and signal failures at once.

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

1. In ROMarr open **Settings > Connections**, find **Healthchecks.io** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Healthchecks.io** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Healthchecks.io connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Ping URL: The check's ping URL, from its page in Healthchecks.io or your own instance, e.g. https://hc-ping.com/<uuid> or https://hc-ping.com/<ping-key>/<slug>. Leave off /start or /fail; ROMarr adds /fail itself. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Works with the hosted service (`hc-ping.com`) and with a self-hosted Healthchecks, by UUID or by ping key and slug. A grab, import, upgrade or update pings the check's URL; a failure or a bad dump pings `<url>/fail`, so the check goes down immediately instead of waiting out its grace time.

The event's text travels as the request body, which Healthchecks stores with the ping, so the check's event log reads like ROMarr's history. The body is cut to 10,000 bytes, the self-hosted default `PING_BODY_LIMIT` (the hosted service keeps 100 kB), on a whole UTF-8 character.

The Test button uses the documented `/log` endpoint, which records an entry without changing the check's status, and answers 404 for a check that does not exist.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Healthchecks.io.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_healthchecks.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Healthchecks.io:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Healthchecks.io is an open-source cron and heartbeat monitor by Pēteris Caune. This connector is written for ROMarr against the service's public API ([reference](https://healthchecks.io/docs/http_api/)); no third-party code is included.
