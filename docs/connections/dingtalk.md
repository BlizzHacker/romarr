# DingTalk connection for ROMarr

<table><tr><td>

**Part of [Cartridge](https://github.com/BlizzHacker/rom-hub/blob/master/BRAND.md) by MoveWeight**, a self-hosted retro-gaming ecosystem. This is a built-in ROMarr plugin: it ships with ROMarr, needs no ROM Hub install, and stays off until you turn it on.

</td></tr></table>

Posts grabs, imports and failures into a DingTalk group through a custom robot.

**[Turn it on](#turn-it-on)** · **[Settings](#settings)** · **[How it works](#how-it-works)** · **[Troubleshooting](#troubleshooting)** · **[All connections](README.md)** · **[ROMarr](https://github.com/BlizzHacker/romarr)** · **[GitHub Discussions](https://github.com/BlizzHacker/romarr/discussions)**

## What it does

Post each event into a group through a custom robot.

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

1. In ROMarr open **Settings > Connections**, find **DingTalk** under **More connection types > Chat apps** and select **Turn on**.
2. Select **Add Connection > DingTalk** and fill in the settings below.
3. Select **Test**. ROMarr sends a test message.
4. Select **Save**.

Turning the plugin off hides the type and pauses saved DingTalk connections without deleting them.

## Settings

| Key | Type | Required | Meaning |
|---|---|---|---|
| `url` | secret | yes | Webhook URL: In the DingTalk group open Group Settings > Bots > Add Robot > Custom, name it ROMarr, pick a security setting and copy the Webhook address (https://oapi.dingtalk.com/robot/send?access_token=…). If you pick Custom Keywords, use the keyword ROMarr. |
| `secret` | secret | no | Signing Secret: Only if you picked Additional Signature as the robot's security setting: the secret starting with SEC that DingTalk shows there. Leave it empty otherwise. |
| `events` | list | no | Which events to act on. Empty sends all of them. |

Secret settings (`url`, `secret`) are masked in the API and the settings page, and only the host of a URL is ever written to ROMarr's log.

## How it works

The robot's webhook, `https://oapi.dingtalk.com/robot/send?access_token=…`, takes a `markdown` message as JSON. When the robot's security setting is Additional Signature, each request adds `timestamp` (Unix milliseconds, within an hour of DingTalk's clock) and `sign` to the query: the Base64 HMAC-SHA256 of `timestamp + "\n" + secret` keyed with the secret, then URL-encoded, as DingTalk's own sample computes it.

DingTalk answers HTTP 200 even when it refuses a message and says why in `errcode`/`errmsg`, so the body is read before calling it sent.

An `@` notifies only the people listed in the `at` object, which ROMarr leaves empty with `isAtAll` false. `<` and `](` get a zero-width space, so ROMarr's text cannot carry HTML, links or remote images.

## Platforms

Standard-library Python only, so it works wherever ROMarr runs: Windows, macOS, Linux, Docker, NAS packages and the Android app. ROMarr needs network access to DingTalk.

| Platform | Tested |
|---|---|
| Linux (Python 3.13) | Unit tests against a local test server (`tests/test_connectors_dingtalk.py`) |
| Windows, macOS | Same tests in ROMarr's connector CI (`.github/workflows/connectors.yml`) |
| Docker, Android | Same code path; no extra packages needed |

## Troubleshooting

- **Test says to enter a setting first:** fill in every setting marked *yes* above.
- **The test fails with a reason from DingTalk:** ROMarr shows the service's own answer. A refused login almost always means the token or key was copied with a space, was revoked, or belongs to an account without the right permission.
- **Cannot connect:** the address must be reachable from ROMarr itself. In Docker, `localhost` is the ROMarr container, not your host; use the host's LAN address or the service's container name on a shared network.
- **Nothing arrives for some events:** check the connection's event list, and that the plugin is still on in **More connection types**.

## Credits

DingTalk is an Alibaba Group product. This connector is written for ROMarr against the service's public API ([reference](https://open.dingtalk.com/document/orgapp/custom-robots-send-group-messages)); no third-party code is included.
