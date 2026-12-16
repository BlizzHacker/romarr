# Datadog connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts each event to Datadog's event stream, tagged romarr and by event and platform, with failures as error events.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event to Datadog's event stream.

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

1. In ROMarr open **Settings > Connections**, find **Datadog** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Datadog** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Datadog connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `key` | secret | yes | API Key: A Datadog API key: Organization Settings > API Keys. No application key is needed. |
| `site` | text | no | Site: Optional. Your Datadog site as shown at the top of the My Preferences page: datadoghq.com (the default), us3.datadoghq.com, us5.datadoghq.com, datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, uk1.datadoghq.com, ddog-gov.com or us2.ddog-gov.com. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses the v2 Events API, `POST https://event-management-intake.<site>/api/v2/events` with only a `DD-API-KEY` header. (The v1 `/api/v1/events` endpoint is deprecated and, per Datadog's reference, open only to organizations that used it before, so a new account could not use it.) Each event is an `alert` event whose status follows ROMarr's event: `error` for a failure, `warn` for a bad dump, `ok` for the rest. Tags are `romarr`, `event:<event>` and `platform:<platform>` in Datadog's tag form.

The text is sent as plain text with every `@` followed by a zero-width space, so a title such as `@team` can never notify anybody.

The Test button calls `GET https://api.<site>/api/v1/validate`, which checks the API key against the chosen site and posts nothing.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Datadog.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_datadog.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Datadog:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Datadog is a monitoring and analytics platform by Datadog, Inc. This connector is written for ROMarr against the service's public API ([reference](https://docs.datadoghq.com/api/latest/events/post-an-event/)); no third-party code is included.
