# Splunk connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Sends each event to Splunk's HTTP Event Collector as a JSON event with the title, reasons and platform.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Send each event to the HTTP Event Collector (HEC).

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

1. In ROMarr open **Settings > Connections**, find **Splunk** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Splunk** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Splunk connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | HEC URL: Your HTTP Event Collector address with its port, e.g. https://splunk.example.org:8088. Splunk Cloud: https://http-inputs-<stack>.splunkcloud.com. |
| `token` | secret | yes | HEC Token: The token's value from Settings > Data Inputs > HTTP Event Collector. HEC itself must be on: Global Settings > All Tokens > Enabled. |
| `index` | text | no | Index: Optional. The index to write to; the token must allow it. Empty uses the token's default index. |
| `sourcetype` | text | no | Source Type: Optional. Empty uses the token's default; _json makes Splunk extract the JSON fields. |
| `source` | text | no | Source: Optional. The source field on each event. Empty means romarr. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `token`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

POSTs to `/services/collector/event` with `Authorization: Splunk <token>` and Splunk's JSON event envelope: `time` (Unix seconds with milliseconds), `host`, `source` (`romarr` unless set), the optional `sourcetype` and `index`, and `event`, a JSON object with the event name, title, body, reasons, platform and link.

HEC confirms an indexed request with `{"text": "Success", "code": 0}`. Anything else, including a 200 from a page that is not HEC at all (Splunk Web on port 8000, a proxy's login page), is reported as not delivered.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Splunk.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_splunk.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Splunk:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Splunk and its HTTP Event Collector are by Splunk, a Cisco company. This connector is written for ROMarr against the service's public API ([reference](https://help.splunk.com/en/splunk-enterprise/get-started/get-data-in/9.2/get-data-with-http-event-collector/format-events-for-http-event-collector)); no third-party code is included.
