# Prowl connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Pushes grabs, imports and failures to iPhone and iPad through Prowl, with a priority you choose.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Push each event to iOS through Prowl.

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

1. In ROMarr open **Settings > Connections**, find **Prowl** under **More connection types > Push and mail** and select **Turn on**.
2. Select **Add Connection > Prowl** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Prowl connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `key` | secret | yes | API Key: Your Prowl API key, 40 characters: log in at prowl.app and copy it from your API keys. Several keys, comma separated, reach several accounts. |
| `priority` | text | no | Priority: Optional. -2 (very low) to 2 (emergency); empty is 0 (normal). Emergency can break through quiet hours, depending on your Prowl settings. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`key`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Uses Prowl's long-standing public API, `POST /publicapi/add` as a form, the same call Sonarr and Radarr make. Prowl answers in XML, with the reason in an `<error code="...">` element when it refuses a push, so this module reads the answer itself instead of the shared JSON helper: the shared helper does not hand back the body of an error answer.

Limits are Prowl's: application 256 bytes, event 1,024 bytes, description 10,000 bytes, link 512 characters. Each API key may make 1,000 calls an hour.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Prowl.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_prowl.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Prowl:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Prowl is a service of Prowl Solutions LLC. This connector is written for ROMarr against the service's public API ([reference](https://www.prowl.app/api)); no third-party code is included.
