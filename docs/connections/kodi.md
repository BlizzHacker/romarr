# Kodi connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Shows ROMarr's events on your TV through Kodi and can rescan Kodi's video or music library after an import.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Show ROMarr's events on the TV and rescan Kodi's library.

| Event | What it is about |
|---|---|
| `import` | the import and whether the bytes verified against a DAT |
| `upgrade` | a better copy replaced the one you had |

By default this connection acts on `import`, `upgrade` only; add other events to its event list if you want them too. When ROMarr knows its public address (**Settings > General > Public URL**), messages carry a link to the page they are about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Kodi** under **More connection types > Media servers** and select **Turn on**.
2. Select **Add Connection > Kodi** and fill in the settings below.
3. Select **Test**. ROMarr checks the settings with the service first (see [How it works](#how-it-works)), without sending a real event.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Kodi connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Web Server URL: Kodi's web server address, e.g. http://192.168.1.20:8080. In Kodi turn on Settings > Services > Control > Allow remote control via HTTP; the port is shown there. |
| `user` | text | no | Username: The web server username from the same Kodi page (kodi by default). Leave empty if Kodi asks for none. |
| `password` | secret | no | Password: The web server password from the same Kodi page. |
| `scan` | text | no | Library Scan: Optional. video, audio or both: after an import or upgrade also scan Kodi's video and/or music library. Empty or none only shows the notification. |
| `events` | list | no | Which events to act on. Empty means `import`, `upgrade`. |

Secret settings (`url`, `password`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

Talks to Kodi's JSON-RPC API over HTTP: `POST /jsonrpc` with `Content-Type: application/json`, plus HTTP basic auth when Kodi's web server has a username and password. Kodi only answers once **Settings > Services > Control > Allow remote control via HTTP** is on.

Every event the connection subscribes to becomes an on-screen notification (`GUI.ShowNotification`): the title, then the body and the scorer's reasons on one line, with Kodi's info, warning or error icon. Import and upgrade can also start `VideoLibrary.Scan` and/or `AudioLibrary.Scan` (the `scan` setting), for people who keep ROMarr's game trailers or soundtracks in Kodi's library. Other events never scan: a grab or a failure has put nothing new on disk.

Kodi reads `[B]`, `[COLOR red]`, `[CR]` and similar as formatting codes in notification text, so those are shown in round brackets instead and a release title cannot restyle the popup.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Kodi.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_kodi.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Kodi:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Kodi is free software made by Team Kodi and the XBMC Foundation. This connector is written for ROMarr against the service's public API ([reference](https://kodi.wiki/view/JSON-RPC_API)); no third-party code is included.
