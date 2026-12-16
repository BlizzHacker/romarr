# Syslog connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Sends each event as an RFC 5424 syslog message over UDP, TCP or TLS to rsyslog, syslog-ng, Graylog or any SIEM.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Send each event as an RFC 5424 message over UDP, TCP or TLS.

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

1. In ROMarr open **Settings > Connections**, find **Syslog** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Syslog** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Syslog connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Collector Address: The collector's address: udp://host:514, tcp://host:514 or tls://host:6514. The port may be left off; tls:// checks the collector's certificate. |
| `facility` | text | no | Facility: Optional. The syslog facility: local0 to local7, a standard name such as user or daemon, or a number from 0 to 23. Empty means local0. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Every log collector and SIEM takes syslog: rsyslog, syslog-ng, Graylog, Splunk, Wazuh, a NAS's log centre. ROMarr writes RFC 5424 itself rather than using Python's `syslog` module, which exists only on POSIX systems and only talks to the local daemon; this sends straight to the collector from any platform ROMarr runs on, the Android app included.

- `udp://host:514`: one message per datagram (RFC 5426).
- `tcp://host:514`: octet-counting frames, `<length> <message>` (RFC 6587).
- `tls://host:6514`: the same frames inside TLS, with the collector's certificate checked against the system's trust store (RFC 5425).

A message looks like:

```
<134>1 2026-12-12T10:00:00.000Z nas ROMarr 4242 grab [romarr@32473 event="grab" platform="Super Nintendo"] Grabbed Chrono Trigger (USA) | ...
```

The severity follows the event: error for a failure, warning for a bad dump, informational for the rest. A message is capped at 2048 octets, the size RFC 5424 says every receiver should accept, and a message with any non-ASCII text starts with the UTF-8 byte order mark, as RFC 5424 section 6.4 requires. ROMarr has no IANA private enterprise number, so its structured-data id uses 32473, the number RFC 5612 reserves for examples.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Syslog.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_syslog_rfc5424.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Syslog:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Syslog is the IETF's standard log protocol (RFC 5424, RFC 6587, RFC 5425). This connector is written for ROMarr against the service's public API ([reference](https://datatracker.ietf.org/doc/html/rfc5424)); no third-party code is included.
