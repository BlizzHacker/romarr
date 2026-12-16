# Matrix connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts what ROMarr does (grabs with the reasons a release was picked, imports with their DAT verdict, failures, updates) into a Matrix room, with formatting, from any homeserver: Synapse, Dendrite, Conduit or matrix.org.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[What gets sent](#what-gets-sent)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

| Event | What arrives in the room |
|---|---|
| `grab` | **Grabbed Chrono Trigger (USA)**, the platform and indexer, and the scorer's reasons as a list |
| `import`, `upgrade`, `bad-dump` | The import and whether the bytes verified against a DAT |
| `failure` | What failed and why |
| `update` | A newer ROMarr is out |

Each message has a plain-text body for clients without HTML and a formatted body for the rest. When ROMarr knows its public address (**Settings > General > Public URL**), the message ends with a link to the page it is about.

## Turn it on

1. In ROMarr open **Settings > Connections**, find **Matrix** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Matrix** and fill in the settings below.
3. Select **Test**. ROMarr checks the token with the homeserver, then posts a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Matrix connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Your homeserver address, e.g. `https://matrix.example.org`. |
| `token` | secret | yes | An access token for the account ROMarr posts as. Element: **Settings > Help & About > Access Token**. A dedicated bot account is best. |
| `room` | text | yes | The room's internal id, like `!abc123:example.org` (Element: **Room settings > Advanced**). The account must already be in the room. |
| `msgtype` | text | no | `notice` sends a bot-style notice that clients do not ping for; empty sends a normal message. |
| `events` | list | no | Which events to send. Empty sends all of them. |

## What gets sent

`PUT {url}/_matrix/client/v3/rooms/{room}/send/m.room.message/{txn}` with `Authorization: Bearer {token}` and a body of `msgtype`, `body`, `format: org.matrix.custom.html` and `formatted_body`. Every value is HTML-escaped. The transaction id is new for every message, as the Matrix spec asks. Nothing else leaves ROMarr.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. It needs network access from ROMarr to the homeserver.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local HTTP server (`tests/test_connectors_matrix.py`) |
| Windows, macOS | Same tests run in ROMarr's cross-platform CI |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **"the room must be its internal id":** you entered an alias like `#games:example.org`. Use the `!…` id from the room's advanced settings.
- **"The homeserver refused the token":** the token was revoked (logging out the session revokes it) or copied with a space. Make a new one.
- **HTTP 403 "not in room":** invite the bot account to the room and accept the invite from that account once.
- **Encrypted rooms:** ROMarr posts unencrypted events. Use a room without end-to-end encryption for notifications.

## Credits

Matrix is an open standard by the Matrix.org Foundation ([client-server API](https://spec.matrix.org/latest/client-server-api/)). This connector is written for ROMarr against that public API; no third-party code is included.
