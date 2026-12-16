# Uptime Kuma connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pushes every event to an Uptime Kuma Push monitor: failures and bad dumps mark it down, everything else marks it up.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Turn each event into a heartbeat on a Push monitor.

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

1. In ROMarr open **Settings > Connections**, find **Uptime Kuma** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Uptime Kuma** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Uptime Kuma connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Push URL: The Push URL of a monitor of type Push in Uptime Kuma, e.g. https://kuma.example.org/api/push/AbC123xyz. Copy it from the monitor's settings; any ?status=up&msg=OK&ping= on the end is fine, ROMarr sets those. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

A Push monitor in Uptime Kuma does not probe anything itself; it waits for requests to `/api/push/<token>`. ROMarr sends one per event: `status=down` when a download failed or a bad dump was imported, `status=up` for everything else, with a one-line summary as `msg`. The monitor's history becomes a timeline of what ROMarr did, and a failure turns it red until the next good event.

The push URL is the credential (anyone holding it can push), so it lives in the `url` field and only its host is ever logged.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Uptime Kuma.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_uptimekuma.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Uptime Kuma:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Uptime Kuma is an open-source monitoring tool by Louis Lam and contributors. This connector is written for ROMarr against the service's public API ([reference](https://github.com/louislam/uptime-kuma/wiki/Internal-API)); no third-party code is included.
