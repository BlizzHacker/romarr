# PagerDuty connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Opens a PagerDuty alert when a download fails or a bad dump is imported; repeats of the same title join the open alert.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Open an alert when a download fails or a bad dump is imported.

| Event | What it is about |
|---|---|
| `failure` | what failed and why |
| `bad-dump` | an import that did not match any DAT entry |

By default this connection acts on `failure`, `bad-dump` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **PagerDuty** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > PagerDuty** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved PagerDuty connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `key` | secret | yes | Integration Key: In PagerDuty: Services > your service > Integrations > Add an integration > Events API V2, then copy the 32-character Integration Key. |
| `region` | text | no | Service Region: Optional. eu for accounts at app.eu.pagerduty.com; empty for the US region (app.pagerduty.com). |
| `events` | list | no | Which events to act on. Empty means `failure`, `bad-dump`. |

Secret settings (`key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Sends a `trigger` to the Events API v2 (`POST /v2/enqueue`) for the two events worth waking somebody for, `failure` and `bad-dump`; every other event is accepted without a request, so subscribing this connection to grabs cannot page anyone. The `dedup_key` is a hash of the title, so the same title failing again adds to the open alert instead of opening a second one.

The Test button sends a change event (`POST /v2/change/enqueue`), which PagerDuty shows on the service's recent changes and which pages nobody. Ruleset and event orchestration keys (they start with `R`) cannot take change events, so for those the test only checks the key's shape.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to PagerDuty.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_pagerduty.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from PagerDuty:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

PagerDuty is an incident response platform by PagerDuty, Inc. This connector is written for ROMarr against the service's public API ([reference](https://docs.pagerduty.com/developer/send-alert-event)); no third-party code is included.
