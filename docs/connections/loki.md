# Grafana Loki connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pushes each event to Grafana Loki as a JSON log line labelled app="romarr" and the event name, ready for Grafana.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Push each event as a log line.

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

1. In ROMarr open **Settings > Connections**, find **Grafana Loki** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Grafana Loki** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Grafana Loki connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Loki URL: Your Loki address, e.g. http://loki:3100, or the full push URL. Grafana Cloud: the URL on your stack's Loki details page. |
| `user` | text | no | User: Optional, for basic auth. Grafana Cloud: the numeric User on your stack's Loki details page. |
| `password` | secret | no | Password: Optional, for basic auth. Grafana Cloud: an access policy token with the logs:write scope. |
| `token` | secret | no | Bearer Token: Optional. A bearer token for a Loki behind a proxy that asks for one. Use either this or the user and password. |
| `tenant` | text | no | Tenant ID: Optional. The tenant id sent as X-Scope-OrgID, for a multi-tenant Loki. Leave empty for a single-tenant Loki and for Grafana Cloud. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `password`, `token`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

POSTs Loki's JSON push format to `/loki/api/v1/push`: one stream labelled `app="romarr"` and `event="<event>"`, one line per event, stamped with a nanosecond Unix time as a string. The line itself is a small JSON object (level, title, body, reasons, platform, url), so LogQL's `| json` turns it back into fields and Grafana colours it by level, while the label set stays small, as Loki asks.

Works with a plain Loki, a multi-tenant one (`X-Scope-OrgID`), one behind a proxy that wants a bearer token, and Grafana Cloud (basic auth with the stack's numeric user and an access-policy token as the password).

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Grafana Loki.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_loki.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Grafana Loki:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Grafana Loki is an open-source log aggregation system by Grafana Labs. This connector is written for ROMarr against the service's public API ([reference](https://grafana.com/docs/loki/latest/reference/loki-http-api/)); no third-party code is included.
