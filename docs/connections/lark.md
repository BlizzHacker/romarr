# Feishu / Lark connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a Feishu or Lark group through a custom bot.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a group through a custom bot.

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

1. In ROMarr open **Settings > Connections**, find **Feishu / Lark** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > Feishu / Lark** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved Feishu / Lark connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Webhook URL: In the Feishu or Lark group open Settings > Bots > Add Bot > Custom Bot, name it ROMarr and copy its webhook address (https://open.feishu.cn/open-apis/bot/v2/hook/… or https://open.larksuite.com/open-apis/bot/v2/hook/…). If you turn on custom keywords, use the keyword ROMarr. |
| `secret` | secret | no | Signing Secret: Only if you turned on signature verification (Set signature verification) for the bot: the secret shown there. Leave it empty otherwise. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `secret`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

A custom bot's webhook (`https://open.feishu.cn/open-apis/bot/v2/hook/…` in Feishu, `https://open.larksuite.com/open-apis/bot/v2/hook/…` in Lark) takes a rich-text `post` message as JSON. When the bot has signature verification turned on, the body also carries `timestamp` (Unix seconds, within an hour of Feishu's clock) and `sign`: the Base64 HMAC-SHA256 whose key is `timestamp + "\n" + secret`, computed over an empty message, as Feishu's own sample does it.

Feishu answers HTTP 200 even when it refuses a message and says why in the body (`{"code": 19021, "msg": "sign match fail…"}`; older deployments use `StatusCode`/`StatusMessage`), so the body is read before calling it sent.

Rich-text `text` elements are shown as written; a mention needs its own `at` element, which ROMarr never sends. A `<` still gets a zero-width space, so no version of the client can read `<at …>` in a release name as a mention.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to Feishu / Lark.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_lark.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from Feishu / Lark:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

Feishu and Lark are ByteDance's workplace apps. This connector is written for ROMarr against the service's public API ([reference](https://open.larksuite.com/document/client-docs/bot-v3/add-custom-bot)); no third-party code is included.
