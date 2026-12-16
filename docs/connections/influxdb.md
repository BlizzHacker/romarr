# InfluxDB connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Writes one point per event into an InfluxDB bucket, tagged by event and platform, so Grafana can graph grabs, imports and failures over time.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Write one point per event, ready for a Grafana panel.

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

1. In ROMarr open **Settings > Connections**, find **InfluxDB** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > InfluxDB** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved InfluxDB connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | InfluxDB URL: Your InfluxDB address, e.g. http://influxdb.local:8086. InfluxDB Cloud: your region's URL, e.g. https://us-east-1-1.aws.cloud2.influxdata.com. |
| `token` | secret | yes | API Token: A token that may write to the bucket. InfluxDB UI: Load Data > API Tokens > Generate > Read/Write Token, with the bucket ticked under Write. |
| `org` | text | no | Organization: Your organization's name or ID. InfluxDB UI: the Account menu on the left > Switch Organizations lists it. Needed for InfluxDB 2 and Cloud; InfluxDB 3 ignores it. |
| `bucket` | text | yes | Bucket: The bucket to write into (Load Data > Buckets). For InfluxDB 3, the database name. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `token`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses the v2 write API, `POST /api/v2/write?org=&bucket=&precision=s` with `Authorization: Token`, which InfluxDB 2.x, InfluxDB Cloud and InfluxDB 3 (through its v2 compatibility endpoint) all accept. Each event is one line of line protocol:

```
romarr_event,event=grab,platform=Super\ Nintendo title="Grabbed Chrono Trigger (USA)",count=1i 1765530000
```

`count` is always 1, so `sum(count)` grouped by `event` or `platform` is the number of grabs, imports or failures over any window. Tag values are escaped as line protocol asks (comma, equals sign, space, and backslash so a trailing one cannot swallow the next delimiter); a tag with no value is left out, because line protocol does not allow empty tags; newlines become spaces, because line protocol has no way to carry them.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to InfluxDB.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_influxdb.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from InfluxDB:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

InfluxDB is a time series database by InfluxData. This connector is written for ROMarr against the service's public API ([reference](https://docs.influxdata.com/influxdb/v2/api/write/)); no third-party code is included.
