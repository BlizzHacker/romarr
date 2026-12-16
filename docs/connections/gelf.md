# Graylog (GELF) connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Sends each event to Graylog as a GELF 1.1 message over HTTP, UDP or TCP, with the event and platform as searchable fields.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Send each event as a GELF 1.1 message over HTTP, UDP or TCP.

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

1. In ROMarr open **Settings > Connections**, find **Graylog (GELF)** under **More connection types > Monitoring and logs** and select **Turn on**.
2. Select **Add Connection > Graylog (GELF)** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Graylog (GELF) connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | GELF Input Address: The address of a GELF input in Graylog (System > Inputs): http://graylog:12201/gelf for GELF HTTP, udp://graylog:12201 for GELF UDP or tcp://graylog:12201 for GELF TCP. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

The address picks the transport, matching the three GELF inputs Graylog has:

- `http(s)://host:12201/gelf`: one JSON POST per event (GELF HTTP input).
- `udp://host:12201`: the JSON, zlib-compressed, in one datagram; a message over 8192 bytes after compression is split into GELF chunks (magic bytes `0x1e 0x0f`, an 8-byte message id, sequence number and count, at most 128 chunks), each datagram at most 8192 bytes.
- `tcp://host:12201`: the uncompressed JSON ending in a null byte, GELF TCP's frame. JSON escapes every control character, so the payload itself never contains one.

Each message carries `short_message` (the title), `full_message` (title, body, reasons, link), a syslog `level` (3 error for a failure, 4 warning for a bad dump, 6 informational otherwise) and the additional fields `_event` and `_platform`.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Graylog (GELF).

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_gelf.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Graylog (GELF):** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

GELF, the Graylog Extended Log Format, and Graylog are by Graylog, Inc. This connector is written for ROMarr against the service's public API ([reference](https://go2docs.graylog.org/current/getting_in_log_data/gelf_format.html)); no third-party code is included.
